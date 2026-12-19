"""Identify groups and channels explicitly shared in Telegram message metadata."""

import json

from purrai.telegram_links import TelegramLink, allowed_link

from purrai.advertising_constants import CHANNEL_PREFIX, GROUP_PREFIX


def stored_channel_sources(snapshot):
    try:
        value = json.loads(snapshot)
        sources = value.get("channel_sources", [])
        return sources if isinstance(sources, list) else []
    except (ValueError, TypeError, AttributeError):
        return []


def linked_channel_post(message, linked_channel_id):
    sender = message.get("sender_chat") or {}
    return bool(linked_channel_id and sender.get("type") == "channel" and sender.get("id") == linked_channel_id)


def channel_sources(message):
    """Only the message author's own cross-chat reference or forward counts.

    Keep the historical channel_sources snapshot key for older chat receipts.
    Never follow reply_to_message or treat an author's user ID as a chat ID.
    """
    result = []
    group_id = (message.get("chat") or {}).get("id")

    def add(chat, kind, post=0):
        identifier = chat.get("id")
        if (chat.get("type") not in ("channel", "group", "supergroup")
                or type(identifier) is not int or identifier >= 0 or identifier == group_id):
            return
        source = {"id": identifier, "type": chat["type"], "username": chat.get("username") or "", "kind": kind,
                  "post": post if type(post) is int and post > 0 else 0}
        if source not in result:
            result.append(source)

    external = message.get("external_reply") or {}
    origin = external.get("origin") or {}
    # A topic in this group is also an external_reply. Its author may have
    # posted as a channel, so prefer the containing chat and its own post ID.
    if external.get("chat"):
        chat = external["chat"]
        post = external.get("message_id")
        if not post and (origin.get("chat") or {}).get("id") == chat.get("id"):
            post = origin.get("message_id")
        add(chat, "reference", post)
    else:
        add(origin.get("chat") or origin.get("sender_chat") or {}, "reference",
            origin.get("message_id") or external.get("message_id"))
    if not message.get("is_automatic_forward"):
        origin = message.get("forward_origin") or {}
        add(origin.get("chat") or origin.get("sender_chat") or message.get("forward_from_chat") or {},
            "forward", origin.get("message_id") or message.get("forward_from_message_id"))
    return result


def external_channel_reasons(sources, group_id, settings, rules=(), *, linked_channel_id=0, text=""):
    from purrai.advertising_patterns import discussion
    from purrai.business_rules import BusinessReason
    from purrai.schemas import GroupSettings
    from purrai.text_matching import normalize

    action = {"delete": "delete", "permanent_mute": "mute", "ban": "ban"}[GroupSettings.model_validate(settings).external_channel_penalty]
    reasons = []
    for source in sources:
        source_type = source.get("type", "channel")
        if source_type not in ("channel", "group", "supergroup"):
            continue
        identifier = source.get("id")
        if type(identifier) is not int or identifier >= 0 or identifier in (group_id, linked_channel_id):
            continue
        post = str(source.get("post") or "")
        username = source.get("username", "").lower().lstrip("@")
        private = TelegramLink("private_post", str(identifier), post)
        public = TelegramLink("public", username, post) if username else None
        if allowed_link(private, settings, rules, group_id=group_id) or (
            public and allowed_link(public, settings, rules, group_id=group_id)
        ):
            continue
        kind = "引用" if source.get("kind") == "reference" else "转发"
        target = f"{identifier}" + (f" (@{username})" if username else "")
        if source_type == "channel":
            reasons.append(BusinessReason(f"{CHANNEL_PREFIX}{kind}频道 {target}", action))
        elif text and discussion(normalize(text), rules):
            # Same configured discussion exception as an explicit external group link.
            reasons.append(BusinessReason(f"举报或防骗{kind}外群，仅删除：{target}", "delete"))
        else:
            reasons.append(BusinessReason(f"{GROUP_PREFIX}{kind}外群 {target}", action))
    return list(dict.fromkeys(reasons))
