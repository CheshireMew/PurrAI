"""Bounded message fingerprints and repeat, similarity and burst statistics."""

from dataclasses import dataclass

from sqlalchemy import func, select

from purrai.models import (
    Fingerprint,
    now,
)
from purrai.rules import content_digest, is_similar, message_content, normalize, similarity_signature
from purrai.schemas import GroupSettings
from purrai.message_identity import message_sender
from purrai.state_retention import FINGERPRINT_LIMIT, trim_member_fingerprints


@dataclass(frozen=True)
class MessageActivity:
    newcomer: bool
    repeats: int
    similar: int
    burst: int
    slow_repeat_ids: tuple[int, ...] = ()


async def activity_command(session, group, message, rules, bot_username):
    """Recognize routed commands without executing them or bypassing moderation."""
    from purrai import chat_commands
    from purrai.bot_commands import group_command
    from purrai.chat_state import ignored_text
    from purrai.command_text import addressed_command
    from purrai.group_menu import matched_action
    from purrai.lottery_bot import lottery_command
    from purrai.message_buttons import has_inline_buttons
    from purrai.points_bot import command
    from purrai.points_policy import get_policy
    from purrai.policy_work import policy_work

    text = message.get("text") or ""
    if (not text.strip() or message.get("sender_chat") or message.get("via_bot")
            or (message.get("from") or {}).get("is_bot") or has_inline_buttons(message)
            or any(message.get(k) for k in ("forward_origin", "forward_date", "forward_from",
                                             "forward_from_chat", "forward_sender_name"))):
        return False
    if message_content(message) != (text, []):
        return False
    token = text.split(maxsplit=1)[0]
    if group_command(addressed_command(token, bot_username)):
        return True
    if any(e.get("type") == "bot_command" and e.get("offset") == 0 and e.get("length") == len(token)
           for e in message.get("entities") or []):
        return True
    if lottery_command(text, bot_username) or await matched_action(session, group.id, text):
        return True
    points = await get_policy(session, group.id)
    if points.enabled and command(text, points)[0]:
        return True
    cfg = GroupSettings.model_validate(group.settings)
    if await policy_work(session, ignored_text, text, cfg.chat_ignored_texts, bot_username, rules=rules):
        return True
    if not cfg.chat_command_learning:
        return False
    phrase = await policy_work(session, chat_commands.candidate, text, rules)
    if not phrase:
        return False
    _, commands = await chat_commands.load(session, group.id)
    return phrase in await policy_work(session, chat_commands.learned, commands, cfg, rules)


def slow_repeat_ids(recent, current, cfg):
    """Use the sender's own batches in this membership, newest first."""
    if not cfg.slow_repeat_enabled or not current.digest or not recent or recent[0].message_id != current.message_id:
        return ()
    batches = set()
    copies = {}
    for row in recent:
        if row.created_at < current.created_at - cfg.slow_repeat_window:
            break
        batches.add(row.batch_key)
        if row.digest == current.digest:
            copies.setdefault(row.batch_key, row)
    if len(copies) < cfg.slow_repeat_count or len(copies) * 100 < cfg.slow_repeat_min_percent * len(batches):
        return ()
    # Don't turn a quick double-send followed by one later copy into a slow run.
    run = list(copies.values())[:cfg.slow_repeat_count]
    if any(a.created_at - b.created_at < cfg.slow_repeat_min_interval for a, b in zip(run, run[1:])):
        return ()
    return tuple(row.message_id for row in run)


async def slow_repeat_unchanged(session, action, member):
    """A correction to any contributing message invalidates the whole queued run."""
    proof = action.payload.get("slow_repeat")
    if not proof:
        return True
    if proof["generation"] and (not member or member.generation != proof["generation"]):
        return False
    count = await session.scalar(select(func.count()).select_from(Fingerprint).where(
        Fingerprint.group_id == action.group_id, Fingerprint.user_id == action.user_id,
        Fingerprint.generation == proof["generation"], Fingerprint.message_id.in_(proof["ids"]),
        Fingerprint.digest == proof["digest"],
    ))
    return count == len(proof["ids"])


async def observe_activity(session, group, member, message, text, edited, assessment=None):
    from purrai.newcomer_policy import under_observation

    group_id = group.id
    user_id = message_sender(message)["id"]
    generation = member.generation if member else ""
    existing = await session.get(Fingerprint, (group_id, user_id, message["message_id"]))
    if assessment and assessment.activity_command:
        # Editing a previously counted post into a command withdraws the old evidence.
        if existing:
            await session.delete(existing)
            await session.flush()
        return MessageActivity(await under_observation(session, group, member, message), 0, 0, 0)
    batch_key = (
        "album:" + str(message["media_group_id"])
        if message.get("media_group_id")
        else f"m:{message['message_id']}"
    )
    if existing is None:
        album = await session.scalar(
            select(Fingerprint).where(
                Fingerprint.group_id == group_id,
                Fingerprint.user_id == user_id,
                Fingerprint.generation == generation,
                Fingerprint.batch_key == batch_key,
            )
        )
        if member and (member.passed_at or member.joined_at) and album is None and not edited:
            member.observed_messages += 1
        existing = Fingerprint(
            group_id=group_id,
            user_id=user_id,
            message_id=message["message_id"],
            generation=generation,
            sequence=album.sequence
            if album
            else (0 if edited else member.observed_messages)
            if member
            else 0,
            batch_key=batch_key,
            created_at=message["date"],
        )
        session.add(existing)
    existing.digest = assessment.digest if assessment else content_digest(text) if text else ""
    existing.similarity_hash, existing.similarity_length = assessment.similarity if assessment else similarity_signature(text)
    await session.flush()
    await trim_member_fingerprints(session, group_id, user_id, generation)
    cfg = GroupSettings.model_validate(group.settings)
    timestamp = now()
    slow = cfg.slow_repeat_enabled and bool(existing.digest) and bool(normalize(text))
    window = max(cfg.repeat_window, cfg.similar_window, cfg.burst_window, cfg.slow_repeat_window if slow else 0)
    recent = (
        await session.scalars(
            select(Fingerprint)
            .where(
                Fingerprint.group_id == group_id,
                Fingerprint.user_id == user_id,
                Fingerprint.generation == generation,
                Fingerprint.created_at >= int(timestamp) - window,
            )
            .order_by(Fingerprint.created_at.desc(), Fingerprint.message_id.desc())
            .limit(FINGERPRINT_LIMIT)
        )
    ).all()
    repeats = sum(
        bool(existing.digest)
        and row.digest == existing.digest
        and row.created_at >= timestamp - cfg.repeat_window
        for row in recent
    )
    similar = sum(
        row.created_at >= timestamp - cfg.similar_window
        and row.similarity_length >= cfg.similar_min_length
        and existing.similarity_length >= cfg.similar_min_length
        and is_similar(
            existing.similarity_hash,
            existing.similarity_length,
            row.similarity_hash,
            row.similarity_length,
            cfg.similar_threshold,
        )
        for row in recent
    )
    burst = len(
        {row.batch_key for row in recent if row.created_at >= timestamp - cfg.burst_window}
    )
    newcomer = await under_observation(session, group, member, message)
    ids = slow_repeat_ids(recent, existing, cfg) if slow and not (cfg.repeat_enabled and repeats >= cfg.repeat_count) else ()
    return MessageActivity(newcomer, repeats, similar, burst, ids)
