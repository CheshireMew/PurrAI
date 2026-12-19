"""Convert recorded moderation facts into durable actions with explicit precedence."""

import secrets

from sqlalchemy import select

from purrai.action_queue import enqueue
from purrai.models import (
    Action,
    Fingerprint,
    Member,
    Verification,
    now,
)
from purrai.rules import CONTACT_REASON, message_content
from purrai.reason_policy import classifies, matches
from purrai.shared_policy import effective_rules
from purrai.advertising_constants import BUTTON_REASON
from purrai.verification_cleanup import cleanup
from purrai.verification_state import ACTIVE

SPAM_SETTINGS = ("repeat_enabled", "repeat_window", "repeat_count", "similar_enabled", "similar_window",
                 "similar_count", "similar_threshold", "similar_min_length", "burst_enabled", "burst_window", "burst_count", "spam_mute_seconds")
SLOW_REPEAT_SETTINGS = ("slow_repeat_enabled", "slow_repeat_window", "slow_repeat_count", "slow_repeat_min_interval",
                        "slow_repeat_min_percent", "spam_mute_seconds")


async def apply_penalty(session, group, violation, member, actor_id=None, reason="", *, evidence=None, slow_repeat_ids=()):
    from purrai.message_emoji import remember_packs
    await remember_packs(session, group, violation, evidence)
    from purrai.promotion_targets import remember_targets
    await remember_targets(session, group, violation, evidence)
    rules = await effective_rules(session, group.id)
    message = (evidence or {}).get("message")
    text, urls = message_content(message) if message else (violation.excerpt if violation.message_violation else "", [])
    from purrai.sender_profile import personal_channel, profile_text
    rule_evidence = {"text": text, "urls": urls, "sender_name": violation.sender_name,
                     "bio": profile_text(message or {}), "personal_chat": personal_channel(message or {})}
    message_evidence = {"message_evidence": evidence} if evidence and (
        BUTTON_REASON in violation.reasons or evidence.get("check_message_rules") or evidence.get("bio_dependent")) else {}
    if violation.sender_chat and evidence:
        message_evidence["channel_evidence"] = {"sender_chat_id": violation.user_id}
        if evidence.get("links"):
            message_evidence["message_evidence"] = evidence
    identifiers = []
    spam = any(matches(item, "spam", rules) for item in violation.reasons)
    guard = {}
    if spam:
        keys = SLOW_REPEAT_SETTINGS if slow_repeat_ids else SPAM_SETTINGS
        guard["spam_settings"] = {key: group.settings.get(key) for key in keys}
        if slow_repeat_ids:
            trigger = await session.get(Fingerprint, (group.id, violation.user_id, violation.message_id))
            guard["slow_repeat"] = {"ids": list(slow_repeat_ids), "digest": trigger.digest, "generation": trigger.generation}
    if violation.message_violation:
        action = await enqueue(
            session,
            "delete",
            f"delete:{violation.id}",
            group.id,
            violation.user_id,
            {"message_id": violation.message_id, "violation_id": violation.id,
             **message_evidence,
             **(guard if all(matches(item, "spam", rules) for item in violation.reasons) else {})},
            1,
            actor_id,
            reason,
        )
        identifiers.append(action.id)
    contact = any(classifies(item, "contact", rules, violation.reason_details) for item in violation.reasons)
    advertising = any(classifies(item, "ban", rules, violation.reason_details) for item in violation.reasons)
    if violation.sender_chat and evidence and (contact or advertising or violation.rule_mute or violation.profile_violation):
        from purrai.channel_moderation import queue_ban
        action = await queue_ban(session, group, violation.user_id, f"channel-ban:{violation.id}",
            {"message_id": violation.message_id, "violation_id": violation.id, "message_evidence": evidence})
        if action:
            identifiers.append(action.id)
    if (contact or advertising) and not violation.sender_chat:
        if member is None:
            member = Member(group_id=group.id, user_id=violation.user_id, joined_at=0)
            session.add(member)
            await session.flush()
        action = await enqueue(
            session,
            "contact_ban" if contact else "advertisement_ban",
            f"contact-kick:{violation.id}" if contact else f"advertisement-ban:{violation.id}",
            group.id,
            violation.user_id,
            {"violation_id": violation.id, "generation": member.generation,
             **message_evidence,
             **({"contact_evidence": evidence} if contact and evidence else {}),
             **({"ad_evidence": evidence} if advertising and evidence else {})},
            0,
            actor_id,
            reason or (CONTACT_REASON if contact else "；".join(violation.reasons)),
        )
        identifiers.append(action.id)
        if action.state == "pending" and action.payload.get("generation") == member.generation:
            for verification in await session.scalars(
                select(Verification).where(
                    Verification.group_id == group.id,
                    Verification.user_id == violation.user_id,
                    Verification.generation == member.generation,
                    Verification.state.in_(ACTIVE),
                )
            ):
                verification.state, verification.error, verification.updated_at = (
                    "cancelled",
                    CONTACT_REASON if contact else "广告引流违规，等待永久封禁",
                    now(),
                )
                verification.nonce = secrets.token_hex(4)
                await cleanup(session, verification)
    elif (violation.profile_violation or violation.rule_mute) and not violation.sender_chat:
        # Nickname violations retain precedence when both kinds of evidence match.
        profile = violation.profile_violation
        kind = "profile_mute" if profile else "rule_mute"
        if member is None:
            member = Member(group_id=group.id, user_id=violation.user_id, joined_at=0)
            session.add(member)
            await session.flush()
        action = await enqueue(
            session,
            kind,
            f"{'profile-mute' if profile else 'rule-mute'}:{violation.id}",
            group.id,
            violation.user_id,
            {"violation_id": violation.id, "generation": member.generation, "rule_evidence": rule_evidence, **message_evidence},
            1,
            actor_id,
            reason if profile else reason or "正文广告规则命中，删除消息并永久禁言",
        )
        identifiers.append(action.id)
    elif spam and not violation.sender_chat:
        if member is None:
            member = Member(group_id=group.id, user_id=violation.user_id, joined_at=0)
            session.add(member)
            await session.flush()
        fingerprint = await session.get(Fingerprint, (group.id, violation.user_id, violation.message_id))
        if fingerprint:
            action = await enqueue(session, "spam_mute", f"spam-mute:{violation.id}", group.id, violation.user_id,
                {"violation_id": violation.id, "message_id": violation.message_id, "generation": member.generation,
                 "fingerprint": fingerprint.digest, **guard},
                1, actor_id, "慢速重复刷屏，删除重复消息并临时禁言" if slow_repeat_ids else "刷屏命中，按当前设置删除消息并临时禁言")
            identifiers.append(action.id)
            if any(matches(item, "repeat", rules) for item in violation.reasons):
                copies = await session.scalars(select(Fingerprint).where(
                    Fingerprint.group_id == group.id, Fingerprint.user_id == violation.user_id,
                    Fingerprint.generation == fingerprint.generation, Fingerprint.digest == fingerprint.digest,
                    (Fingerprint.message_id.in_(slow_repeat_ids) if slow_repeat_ids else
                     Fingerprint.created_at >= fingerprint.created_at - group.settings["repeat_window"]),
                    Fingerprint.created_at <= fingerprint.created_at,
                    Fingerprint.message_id != violation.message_id,
                ))
                for copy in copies:
                    if await session.scalar(select(Action.id).where(
                        Action.group_id == group.id, Action.kind == "delete", Action.target_message_id == copy.message_id,
                        Action.state.in_(("pending", "succeeded")),
                    )):
                        continue
                    deletion = await enqueue(session, "delete", f"repeat-delete:{group.id}:{violation.user_id}:{copy.message_id}",
                        group.id, violation.user_id,
                        {"message_id": copy.message_id, "violation_id": violation.id, "spam_fingerprint": copy.digest,
                         **guard},
                        1, actor_id, "清理同一成员的重复刷屏消息")
                    identifiers.append(deletion.id)
    return identifiers
