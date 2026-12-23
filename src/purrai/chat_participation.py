"""Local opening-message and repetition checks, independent of model verdicts."""

import hashlib
import json
import re

from sqlalchemy import select
from sqlalchemy.orm import aliased

from purrai.chat_retraction import receipt
from purrai.chat_state import mentioned
from purrai.models import ChatMessage, ChatTurn, Meta, now
from purrai.rules import compact, normalize

MAX_SEEN = 1000
SHORT_REASON = "独立开场过短或为纯数字"
REPEAT_REASON = "同一成员近期已发送相同内容"


def body(text, cfg, telegram):
    value = normalize(text).strip()
    username = normalize(getattr(telegram, "username", "")).lstrip("@")
    if username:
        value = re.sub(r"@" + re.escape(username) + r"(?![a-z0-9_])", "", value).strip()
    names = {normalize(cfg.chat_name), normalize(getattr(telegram, "display_name", ""))}
    for name in sorted(names - {""}, key=len, reverse=True):
        if value.startswith(name):
            value = value[len(name):].lstrip(" ，,：:。.!！?？")
            break
    return compact(value)


def low_information(text, cfg, telegram):
    if text.startswith(("[贴纸", "[无法读取的图片]")):
        return False
    value = body(text, cfg, telegram)
    return len(value) < cfg.chat_min_opening_chars or cfg.chat_ignore_numeric_openings and value.isdecimal()


def fingerprint(topic_id, sender_id, text, cfg, telegram):
    digest = hashlib.sha256(body(text, cfg, telegram).encode()).hexdigest()
    return f"{topic_id}:{sender_id}:{digest}"


async def load(session, group_id, cfg):
    row = await session.get(Meta, f"chat_participation:{group_id}")
    try:
        data = json.loads(row.value) if row else {}
        seen = data.get("seen", {})
        seen = {key: value for key, value in seen.items()
                if isinstance(value, dict) and isinstance(value.get("at"), (int, float))
                and cfg.chat_repeat_hours > 0 and value["at"] >= now() - cfg.chat_repeat_hours * 3600
                and type(value.get("message_id")) is int}
    except (ValueError, TypeError, AttributeError):
        seen = {}
    return row, seen


async def reply_ids(session, group_id, topic_id, cfg):
    turns = await session.scalars(select(ChatTurn).where(
        ChatTurn.group_id == group_id, ChatTurn.topic_id == topic_id,
        ChatTurn.created_at >= now() - cfg.chat_context_hours * 3600, ChatTurn.sent_message_id.is_not(None),
        ChatTurn.state.not_in(("retracted", "retracting", "retraction_failed")),
    ))
    result = set()
    for turn in turns:
        result.add(turn.sent_message_id)
        result.update(value for value in receipt(turn).get("sent_message_ids", []) if type(value) is int)
    return result


async def dialogue_history(session, group_id, topic_id, telegram):
    source, answer = aliased(ChatMessage), aliased(ChatMessage)
    return (await session.execute(select(source.sender_id, source.message_id, answer.received_at).where(
        source.group_id == group_id, source.topic_id == topic_id, source.eligible.is_(True),
        answer.group_id == group_id, answer.topic_id == topic_id, answer.is_bot.is_(True),
        answer.sender_id == telegram.user_id, answer.reply_to_id == source.message_id,
        select(ChatTurn.id).where(ChatTurn.group_id == group_id, ChatTurn.topic_id == topic_id,
            ChatTurn.message_id == source.message_id, ChatTurn.sent_message_id.is_not(None),
            ChatTurn.state.not_in(("retracted", "retracting", "retraction_failed"))).exists(),
    ))).all()


def has_dialogue(history, sender_id, message_id, received_at, cfg):
    return bool(cfg.chat_dialogue_seconds and received_at and any(user == sender_id and source != message_id
        and received_at - cfg.chat_dialogue_seconds <= answered <= received_at for user, source, answered in history))


async def followup_ids(session, messages, cfg, telegram):
    """Use replies already delivered in this topic when the message arrived."""
    candidates = [row for row in messages if not row.is_bot and not row.reply_to_id]
    if not cfg.chat_dialogue_seconds or not candidates:
        return set()
    first = candidates[0]
    history = await dialogue_history(session, first.group_id, first.topic_id, telegram)
    return {row.message_id for row in candidates
            if has_dialogue(history, row.sender_id, row.message_id, row.received_at, cfg)}


async def assess(session, group_id, topic_id, message_id, sender_id, text, cfg, telegram, *, reply_to=0, reference_text="", remember=False, explicit_mention=False):
    if (not explicit_mention and low_information(text, cfg, telegram) and not (reference_text and not low_information(reference_text, cfg, telegram))
            and reply_to not in await reply_ids(session, group_id, topic_id, cfg)
            and not has_dialogue(await dialogue_history(session, group_id, topic_id, telegram), sender_id, message_id, now(), cfg)):
        return SHORT_REASON
    row, seen = await load(session, group_id, cfg)
    key = fingerprint(topic_id, sender_id, text, cfg, telegram)
    previous = seen.get(key)
    if previous and previous["message_id"] != message_id:
        return REPEAT_REASON
    if remember and not previous:
        seen[key] = {"message_id": message_id, "at": now()}
        if len(seen) > MAX_SEEN:
            seen = dict(sorted(seen.items(), key=lambda item: item[1]["at"], reverse=True)[:MAX_SEEN])
        encoded = json.dumps({"seen": seen})
        if row:
            row.value = encoded
        else:
            session.add(Meta(key=f"chat_participation:{group_id}", value=encoded))
    return ""


async def excluded_ids(session, group_id, topic_id, records, cfg, telegram, *, opening_exempt_ids=()):
    _, seen = await load(session, group_id, cfg)
    replies = await reply_ids(session, group_id, topic_id, cfg)
    dialogue = await dialogue_history(session, group_id, topic_id, telegram)
    received = dict((await session.execute(select(ChatMessage.message_id, ChatMessage.received_at).where(
        ChatMessage.group_id == group_id, ChatMessage.topic_id == topic_id,
        ChatMessage.message_id.in_([row["id"] for row in records]),
    ))).all())
    excluded = set()
    merged = {}
    for row in records:
        merged[row["id"]] = {**row, **merged.get(row["id"], {})}
    for row in merged.values():
        if row.get("bot"):
            continue
        reference = row.get("quote") or merged.get(row.get("reply_to"), {}).get("text", "")
        meaningful_reference = bool(row.get("image_unavailable") or reference and not low_information(reference, cfg, telegram))
        if (row["id"] not in opening_exempt_ids and not mentioned({"text": row["text"]}, telegram)
                and low_information(row["text"], cfg, telegram) and not meaningful_reference and row.get("reply_to") not in replies
                and not has_dialogue(dialogue, row.get("speaker_id"), row["id"], received.get(row["id"]), cfg)):
            excluded.add(row["id"])
        key = fingerprint(topic_id, row.get("speaker_id", 0), row["text"], cfg, telegram)
        if key in seen and seen[key]["message_id"] != row["id"]:
            excluded.add(row["id"])
    return excluded
