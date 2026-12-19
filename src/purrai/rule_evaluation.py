"""Pure rule work runs outside the writer; its policy snapshot is checked on return."""

import asyncio
import copy
from dataclasses import dataclass

from sqlalchemy import select

from purrai.advertising_patterns import source_titles
from purrai.models import Action, ArchivedMessage, Group, MessageRevision, Violation, Whitelist
from purrai.message_buttons import has_inline_buttons
from purrai.reason_policy import classifies
from purrai.rules import assess, content_digest, message_content, similarity_signature
from purrai.shared_policy import effective_rules
from purrai.sender_identity import sender_name
from purrai.message_identity import message_sender
from purrai.solicitation_rules import contact_should_block
from purrai.sender_profile import attach, personal_channel, profile_text
from purrai.points_trust import member_trust, sharing_rules, sharing_settings
from purrai.message_parts import has_document, message_entities, message_text
from purrai.telegram_sources import channel_sources, external_channel_reasons


@dataclass
class MessageAssessment:
    settings: dict
    rules: list
    profile: dict
    ordinary: dict
    newcomer: dict
    digest: str
    similarity: tuple
    sender_profile: dict
    newcomer_exempt: bool = False
    user_id: int = 0
    sharing_exemptions: tuple[str, ...] = ()
    activity_command: bool = False

    async def current(self, session, group):
        trust = await member_trust(session, group.id, self.user_id)
        return (self.settings == group.settings and self.rules == await effective_rules(session, group.id)
                and self.newcomer_exempt == trust.newcomer
                and self.sharing_exemptions == trust.sharing_exemptions)


def evaluate_message(message, settings, rules, *, emoji_packs=(), newcomer_exempt=False, sharing_exemptions=()):
    from purrai.message_emoji import metrics
    text, urls = message_content(message)
    sender = message_sender(message)
    message_metrics = {**metrics(message), "has_document": has_document(message)}
    titles = source_titles(message)
    # An individual (including a bot) can author a post in another group.
    # The containing group's title is then outside the origin object.
    host = (message.get("external_reply") or {}).get("chat") or {}
    if host.get("title") and host["title"] not in titles and any(
        source["kind"] == "reference" and source["id"] == host.get("id") for source in channel_sources(message)
    ):
        titles.append(host["title"])
    args = dict(sender_name=sender_name(sender, include_username=True),
                sender_bio=profile_text(message), sender_personal_chat=personal_channel(message),
                contact=contact_should_block(message, settings, rules), source_titles=titles,
                inline_buttons=has_inline_buttons(message), message_emoji_packs=emoji_packs, message_metrics=message_metrics)
    active_settings = sharing_settings(settings, sharing_exemptions)
    active_rules = sharing_rules(rules, sharing_exemptions)
    profile = assess(text, urls, active_rules, active_settings, **args)
    args.update(forwarded=bool(message.get("forward_origin") or message.get("forward_date")
                              or message.get("forward_from") or message.get("forward_from_chat")
                              or message.get("forward_sender_name")),
                mentioned_users=[entity.get("user", {}) for entity in
                                 message_entities(message)
                                 if entity.get("type") == "text_mention"])
    result = MessageAssessment(settings, rules, profile, assess(text, urls, active_rules, active_settings, **args),
                             assess(text, urls, active_rules, active_settings, newcomer=not newcomer_exempt, **args),
                             content_digest(text) if text else "", similarity_signature(text),
                             copy.deepcopy(message.get("_sender_profile") or {}), newcomer_exempt, sender.get("id", 0),
                             tuple(sharing_exemptions))
    return result


async def prepare_message(db, message, telegram=None):
    from purrai.message_activity import activity_command

    async with db.sessions() as session:
        group = await session.get(Group, message["chat"]["id"])
        if not group or not group.approved or not group.enabled:
            return None
        white = await session.get(Whitelist, (group.id, message_sender(message).get("id", 0)))
        if white and white.verification and white.moderation:
            return None
        settings = copy.deepcopy(group.settings)
        rules = copy.deepcopy(await effective_rules(session, group.id))
        trust = await member_trust(session, group.id, message_sender(message).get("id", 0))
        command = await activity_command(session, group, message, rules, getattr(telegram, "username", "") or "")
    from purrai.message_emoji import enabled, resolve
    await attach(db, telegram, message, settings)
    packs = await resolve(db, telegram, message) if enabled(rules) else ()
    result = await asyncio.to_thread(evaluate_message, message, settings, rules, emoji_packs=packs,
                                     newcomer_exempt=trust.newcomer, sharing_exemptions=trust.sharing_exemptions)
    result.activity_command = command
    return result


async def rule_penalty_applies(session, action, group):
    if any(action.payload.get("message_evidence", {}).get(key) for key in ("check_message_rules", "bio_dependent")):
        return await message_penalty_applies(session, action, group)
    evidence = action.payload.get("rule_evidence")
    if evidence is None:
        violation = await session.get(Violation, action.payload.get("violation_id"))
        if not violation:
            return False  # Unverifiable legacy work must not create a new permanent mute.
        evidence = {"text": violation.excerpt if violation.message_violation else "",
                    "sender_name": violation.sender_name, "urls": []}
    execution = session.info["action_execution"]
    for _ in range(3):
        settings = copy.deepcopy(group.settings)
        rules = copy.deepcopy(await effective_rules(session, group.id))
        result = await execution.external(lambda: asyncio.to_thread(
            assess, evidence.get("text", ""), evidence.get("urls", []), rules, settings,
            sender_name=evidence.get("sender_name", ""), sender_bio=evidence.get("bio", ""),
            sender_personal_chat=evidence.get("personal_chat")))
        if settings == group.settings and rules == await effective_rules(session, group.id):
            return bool(result["name_reasons"] if action.kind == "profile_mute" else result["mute_reasons"])
    raise ConnectionError("审核规则正在变化，稍后重新核实处罚")


async def message_penalty_applies(session, action, group):
    """Re-evaluate recorded message facts against current policy before effects."""
    original = (action.payload.get("message_evidence") or {}).get("message")
    if not original or not group or not group.enabled:
        return False
    if action.payload["message_evidence"].get("bio_dependent"):
        if original.get("message_id", 0) <= 0:
            return False
        from purrai.sender_profile import digest, evidence_current
        if not await evidence_current(session, action, group, digest(original.get("_sender_profile") or {})):
            return False

    async def latest():
        row = (await session.execute(select(MessageRevision.payload, MessageRevision.event_at,
                                           MessageRevision.is_edit, MessageRevision.update_id).join(
            ArchivedMessage, ArchivedMessage.id == MessageRevision.archive_id,
        ).where(ArchivedMessage.group_id == group.id, ArchivedMessage.message_id == original.get("message_id"))
          .order_by(MessageRevision.event_at.desc(), MessageRevision.is_edit.desc(),
                    MessageRevision.update_id.desc(), MessageRevision.id.desc()).limit(1))).first()
        evidence = action.payload["message_evidence"]
        current = evidence["message"]
        version = tuple(evidence.get("version", (current.get("edit_date", current["date"]), bool(current.get("edit_date")), 0)))
        # Archiving can be switched off between receipt and an edit. The stored
        # archive is then older than the pending action's refreshed evidence.
        # Archives intentionally trim quoted messages. For the same revision,
        # retain the full evidence captured by the moderation path.
        if row is not None and tuple(row[1:]) > version:
            return edited_evidence(current, row[0])
        return current

    execution = session.info["action_execution"]
    for _ in range(3):
        message = copy.deepcopy(await latest())
        if message.get("chat", {}).get("id") != group.id or message_sender(message).get("id") != action.user_id:
            return False
        settings, rules = copy.deepcopy(group.settings), copy.deepcopy(await effective_rules(session, group.id))
        from purrai.promotion_targets import blacklist_reasons, independent_target_rules
        independent = await independent_target_rules(session, rules, group.id, message.get("message_id"))
        from purrai.message_emoji import cached_packs
        packs, _ = await cached_packs(session, message)
        prior_trust = await member_trust(session, group.id, action.user_id)
        result = await execution.external(lambda: asyncio.to_thread(
            evaluate_message, message, settings, independent, emoji_packs=packs,
            newcomer_exempt=prior_trust.newcomer, sharing_exemptions=prior_trust.sharing_exemptions))
        if not group.enabled or not group.approved:
            return False
        if (settings != group.settings or rules != await effective_rules(session, group.id)
                or message != await latest()):
            continue
        from purrai.models import Member
        from purrai.newcomer_policy import under_observation
        member = await session.get(Member, (group.id, action.user_id))
        newcomer = await under_observation(session, group, member, message)
        # Recheck earned privileges after the external handoff, alongside rules.
        trust = await member_trust(session, group.id, action.user_id)
        if (trust.newcomer, trust.sharing_exemptions) != (prior_trust.newcomer, prior_trust.sharing_exemptions):
            continue
        active_settings = sharing_settings(settings, trust.sharing_exemptions)
        ordinary = result.newcomer if newcomer and not trust.newcomer else result.ordinary
        target_reasons = blacklist_reasons(message, independent, settings=settings)
        from purrai.group_link_identity import own_channel_id
        if active_settings.get("external_group_ban", True):
            target_reasons += external_channel_reasons(channel_sources(message), group.id, active_settings, independent,
                                                      linked_channel_id=await own_channel_id(session, group.id),
                                                      text=message_text(message))
        if action.user_id and (action.user_id < 0 or action.payload["message_evidence"].get("links")):
            from purrai.advertising_guard import link_reasons
            from purrai.group_link_identity import own_link_keys
            target_reasons += link_reasons(message, group, independent, await own_link_keys(session, group.id),
                                          action.payload["message_evidence"].get("links", []), settings=active_settings)
        ordinary["reasons"] += target_reasons
        ordinary["mute_reasons"] += [reason for reason in target_reasons if getattr(reason, "action", "") == "mute"]
        ordinary["ban_reasons"] += [reason for reason in target_reasons if classifies(reason, "ban", independent)]
        if action.kind == "delete":
            return bool(ordinary["reasons"] or ordinary["name_reasons"])
        if action.kind == "rule_mute":
            return bool(ordinary["mute_reasons"])
        if action.kind == "profile_mute":
            return bool(ordinary["name_reasons"])
        if action.kind == "channel_ad_ban":
            return bool(ordinary["ban_reasons"] or ordinary["mute_reasons"] or ordinary["name_reasons"]
                        or any(classifies(reason, "contact", independent) for reason in ordinary["reasons"]))
        return bool(ordinary["ban_reasons"] or any(classifies(reason, "contact", independent) for reason in ordinary["reasons"]))
    raise ConnectionError("消息或规则正在变化，稍后重新核实处罚")


def edited_evidence(previous, incoming):
    updated = copy.deepcopy(incoming)
    # Telegram edits contain message fields only. A biography is independently
    # revalidated before enforcement and belongs exclusively to its sender.
    if ("_sender_profile" in previous and "_sender_profile" not in updated
            and message_sender(previous).get("id") == message_sender(updated).get("id")):
        updated["_sender_profile"] = previous["_sender_profile"]
    return updated


async def refresh_message_evidence(session, message, update_id):
    """Keep pending message-based decisions current even when archive is off."""
    from purrai.message_events import remember_target_edit
    await remember_target_edit(session, message, update_id)
    version = (message.get("edit_date", message["date"]), True, update_id)
    actions = await session.scalars(select(Action).where(
        Action.group_id == message["chat"]["id"], Action.state == "pending",
        Action.payload["message_evidence"]["message"]["message_id"].as_integer() == message["message_id"],
    ))
    for action in actions:
        evidence = action.payload["message_evidence"]
        old = evidence["message"]
        previous = tuple(evidence.get("version", (old.get("edit_date", old["date"]), bool(old.get("edit_date")), 0)))
        if version >= previous:
            action.payload = {**action.payload, "message_evidence": {
                **evidence, "message": edited_evidence(old, message), "version": list(version),
            }}
