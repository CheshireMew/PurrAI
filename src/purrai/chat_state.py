"""Conversation eligibility and durable topic state primitives."""

import json
import re
from contextlib import suppress

from purrai.models import Meta
from purrai.sender_identity import sender_name
from purrai.stickers import sticker_text
from purrai.telegram_sources import channel_sources, linked_channel_post
from purrai.message_eligibility import blocked_message as blocked_message
from purrai.rules import message_content

from purrai.schemas import GroupSettings

IMAGE_BURST_WINDOW = GroupSettings().chat_burst_seconds
UNREADABLE_IMAGE = "[无法读取的图片]"


def has_image(message):
    return bool(message.get("photo") or (message.get("document") or {}).get("mime_type", "").startswith("image/"))


def message_bursts(rows, window=IMAGE_BURST_WINDOW):
    """Time-connected messages from one sender; no semantic topic guessing."""
    result, latest = [], {}
    for row in sorted(rows, key=lambda item: (item.sent_at, item.message_id)):
        if row.is_bot:
            continue
        key = row.topic_id, row.sender_id
        burst = latest.get(key)
        if burst is None or row.sent_at - burst[-1].sent_at > window:
            burst = []
            latest[key] = burst
            result.append(burst)
        burst.append(row)
    return result


def image_message_ids(rows, window=IMAGE_BURST_WINDOW):
    return {
        row.message_id
        for burst in message_bursts(rows, window)
        if any(item.text.startswith(UNREADABLE_IMAGE) for item in burst)
        for row in burst
    }


def permitted_images(rows, message_id, direct, window=IMAGE_BURST_WINDOW):
    if not direct:
        return set()
    return next((
        {row.message_id for row in burst}
        for burst in message_bursts(rows, window)
        if any(row.message_id == message_id for row in burst)
    ), set())


def message_snapshot(row):
    """Recover chat's own source metadata even when the archive is disabled."""
    try:
        snapshot = json.loads(row.reply_text)
        source = snapshot.get("source", {})
        if snapshot.get("reference_urls"):
            source = {**source, "reference_urls": snapshot["reference_urls"]}
    except (ValueError, TypeError, AttributeError):
        source = {}
    return {**source, "text": row.text}


def reply_snapshot(message, *, direct=True, linked_channel_id=0):
    """Retain source entities and eligible image/channel reference text."""
    sources = channel_sources(message)
    metadata = {"channel_sources": sources} if sources else {}
    source = {"sender_chat": message["sender_chat"]} if message.get("sender_chat") else {}
    entities = message.get("entities") or message.get("caption_entities")
    if entities:
        source["entities"] = entities
    if has_image(message):
        source["image_unavailable"] = True
    if source:
        metadata["source"] = source
    fallback = json.dumps(metadata, ensure_ascii=False) if metadata else ""
    reply = message.get("reply_to_message") or {}
    if not reply.get("message_id"):
        return fallback
    source = {"chat": message.get("chat", {}), **reply}
    sender = chat_sender(source) if anonymous_admin(source) else reply.get("sender_chat") or reply.get("from") or {}
    snapshot = {**metadata, "version": 1, "message_id": reply["message_id"],
                "sender_id": sender.get("id", 0),
                "sender_name": sender_name(sender),
                "reference_sources": channel_sources(reply)}
    channel = (reply.get("sender_chat") or {}).get("type") == "channel"
    bot_source = (sender.get("is_bot") or reply.get("via_bot") or (reply.get("forward_from") or {}).get("is_bot")
                  or ((reply.get("forward_origin") or {}).get("sender_user") or {}).get("is_bot"))
    if (direct or linked_channel_post(reply, linked_channel_id)) and (channel or has_image(reply)) and (channel or not bot_source):
        snapshot.update(text=(reply.get("text") or reply.get("caption") or "")[:1600], image_unavailable=has_image(reply))
        urls = message_content(reply)[1]
        if urls:
            snapshot["reference_urls"] = urls
    return json.dumps(snapshot, ensure_ascii=False)


def ignored_text(text, phrases, bot_username="", *, rules=None):
    # Reply keyboards send ordinary text. Match the whole button label, never a
    # word inside a real question; whitespace and Latin case are insignificant.
    from purrai.chat_commands import candidate, canonical, utility_command

    labels = {canonical(phrase) for phrase in phrases}
    return utility_command(text, bot_username, rules=rules) or canonical(text) in labels or candidate(text, rules) in labels


def anonymous_admin(message):
    chat, sender = message.get("chat") or {}, message.get("sender_chat") or {}
    return bool(
        chat.get("type") in ("group", "supergroup")
        and sender.get("type") in ("group", "supergroup")
        and type(sender.get("id")) is int and sender["id"] < 0
        and sender["id"] == chat.get("id")
    )


def chat_sender(message):
    if anonymous_admin(message):
        sender = message["sender_chat"]
        title = sender.get("title") or message["chat"].get("title") or "本群"
        return {"id": sender["id"], "first_name": f"匿名管理员 · {title}"}
    return message.get("from") or {}


def human_message(message, ignored_texts=(), *, bot_username="", rules=None):
    sender = chat_sender(message)
    origin = message.get("forward_origin") or {}
    text = sticker_text(message)
    return bool(
        text
        and not ignored_text(text, ignored_texts, bot_username, rules=rules)
        and sender.get("id")
        and not sender.get("is_bot")
        and (not message.get("sender_chat") or anonymous_admin(message))
        and not message.get("via_bot")
        and not message.get("forward_from", {}).get("is_bot")
        and not origin.get("sender_user", {}).get("is_bot")
        and not any(message.get(key) for key in ("new_chat_members", "left_chat_member", "pinned_message"))
    )


def mentioned(message, telegram):
    text = message.get("text") or message.get("caption") or ""
    username = getattr(telegram, "username", "")
    mention = bool(username and re.search(r"@" + re.escape(username) + r"(?![A-Za-z0-9_])", text, re.I))
    entities = message.get("entities") or message.get("caption_entities") or []
    mention |= any(
        e.get("type") == "text_mention" and e.get("user", {}).get("id") == telegram.user_id for e in entities
    )
    return mention


def addressed(message, telegram, name):
    text = message.get("text") or message.get("caption") or ""
    reply = message.get("reply_to_message") or {}
    return (
        mentioned(message, telegram) or name.casefold() in text.casefold() or reply.get("from", {}).get("id") == telegram.user_id
    )


async def proactive_timing(session, group_id, cfg):
    """Read ordinary and follow-up deadlines without reserving a chat request."""
    attention = await session.get(Meta, f"chat_attention:{group_id}")
    activity = json.loads(attention.value) if attention else {}
    last = max(activity.get("last_attempt", 0), activity.get("last_reply", 0))
    silent = activity.get("last_silent", 0)
    if silent and silent >= last:
        ready_at = silent + cfg.chat_silent_interval
        return attention, activity, ready_at, ready_at
    return attention, activity, last + cfg.chat_interval, last + cfg.chat_followup_interval


async def session_state(session, group_id, topic_id):
    key = f"chat_session:{group_id}:{topic_id}"
    row = await session.get(Meta, key)
    return row, json.loads(row.value) if row else {}


def has_sent_text(turn):
    with suppress(ValueError, TypeError, AttributeError):
        identifier = json.loads(turn.response).get("text_message_id")
        return type(identifier) is int and identifier > 0
    return False


def store_state(session, row, group_id, topic_id, value):
    encoded = json.dumps(value, ensure_ascii=False)
    if row:
        row.value = encoded
    else:
        session.add(Meta(key=f"chat_session:{group_id}:{topic_id}", value=encoded))
