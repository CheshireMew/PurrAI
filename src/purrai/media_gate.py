"""Persist distinct standalone text contributions before allowing visual media."""

import hashlib
import re

from sqlalchemy import delete, func, select

from purrai.models import ArchivedMessage, Inbox, MemberText, MessageRevision, Meta, Violation, now
from purrai.rules import compact
from purrai.message_identity import message_sender
from purrai.text_matching import message_content, mentions

KEYCAP = re.compile(r"[0-9#*]\ufe0f?\u20e3")
EMOJI = re.compile(
    "[\U0001f000-\U0001faff\u2300-\u23ff\u2600-\u27bf\u2b00-\u2bff\u00a9\u00ae\u203c\u2049\u2122\u2139\u3030\u303d\u3297\u3299]"
)
MEDIA = ("photo", "sticker", "animation", "video", "video_note")
MAX_TEXT_CREDIT = 100  # Largest configurable media_min_text_messages.


def restricted_newcomer(member, at, settings=None):
    from purrai.schemas import GroupSettings
    days = GroupSettings.model_validate(settings or {}).media_newcomer_days
    return bool(
        member
        and member.present
        and member.join_observed
        and 0 < member.joined_at <= at < member.joined_at + days * 86400
    )


async def completed_text_count(session, group_id, user_id):
    return await session.scalar(
        select(func.count()).select_from(MemberText).where(
            MemberText.group_id == group_id, MemberText.user_id == user_id,
            MemberText.credit_version == 1,
            ~MemberText.message_id.in_(select(Violation.message_id).where(
                Violation.group_id == group_id, Violation.message_id.is_not(None))),
        )
    )


def visible_text(message):
    text = message.get("text", "")
    encoded = text.encode("utf-16-le")
    custom = [entity for entity in message.get("entities", []) if entity["type"] == "custom_emoji"]
    for entity in sorted(custom, key=lambda item: item["offset"], reverse=True):
        start, end = entity["offset"] * 2, (entity["offset"] + entity["length"]) * 2
        encoded = encoded[:start] + encoded[end:]
    return KEYCAP.sub("", encoded.decode("utf-16-le"))


def visual_media(message):
    if any(message.get(kind) for kind in MEDIA):
        return True
    if message.get("document", {}).get("mime_type", "").startswith(("image/", "video/")):
        return True
    text = message.get("text", "")
    has_custom = any(entity["type"] == "custom_emoji" for entity in message.get("entities", []))
    return bool(
        text
        and not compact(visible_text(message))
        and (has_custom or EMOJI.search(text) or KEYCAP.search(text))
    )


def text_digest(message):
    if (
        not message.get("text")
        or message.get("caption")
        or visual_media(message)
        or message.get("sender_chat")
        or message.get("from", {}).get("is_bot")
        or message.get("forward_origin")
        or message.get("forward_date")
        or message.get("forward_from")
        or message.get("forward_from_chat")
        or message.get("forward_sender_name")
        or message.get("via_bot")
        or message["text"].lstrip().startswith("/")
        or any(
            message.get(kind)
            for kind in (
                "video",
                "audio",
                "voice",
                "video_note",
                "document",
                "contact",
                "poll",
                "location",
                "venue",
                "checklist",
                "rich_message",
                "paid_media",
                "game",
                "invoice",
            )
        )
        or message_content(message)[1]
        or mentions(message["text"])
        or any(entity.get("type") in ("mention", "text_mention", "url", "text_link")
               for entity in message.get("entities", []))
    ):
        return ""
    value = compact(visible_text(message))
    return hashlib.sha256(value.encode()).hexdigest() if value else ""


async def remember_text(session, message, edited=False):
    if edited:
        return
    digest = text_digest(message)
    if not digest:
        return
    group_id, user_id, message_id = message["chat"]["id"], message["from"]["id"], message["message_id"]
    same_message = await session.get(MemberText, (group_id, user_id, message_id))
    if same_message and same_message.credit_version == 1:
        return
    same_text = await session.scalar(
        select(MemberText).where(
            MemberText.group_id == group_id,
            MemberText.user_id == user_id,
            MemberText.digest == digest,
        )
    )
    if same_text:
        # Delayed originals keep the earliest observed occurrence of that text.
        if same_text.credit_version != 1 or message_id < same_text.message_id:
            same_text.message_id = message_id
        same_text.credit_version = 1
        return
    # Keep the earliest distinct messages, sufficient for every allowed
    # threshold and for delayed originals. Credit persists across rejoins.
    boundary = await session.scalar(select(MemberText.message_id).where(
        MemberText.group_id == group_id, MemberText.user_id == user_id,
        MemberText.credit_version == 1,
    ).order_by(MemberText.message_id).offset(MAX_TEXT_CREDIT - 1).limit(1))
    if boundary is not None and message_id >= boundary:
        return
    if same_message:
        same_message.digest, same_message.credit_version = digest, 1
    else:
        session.add(MemberText(group_id=group_id, user_id=user_id, message_id=message_id, digest=digest))
    await session.flush()
    if boundary is not None:
        excess = select(MemberText.message_id).where(
            MemberText.group_id == group_id, MemberText.user_id == user_id,
            MemberText.credit_version == 1,
        ).order_by(MemberText.message_id).offset(MAX_TEXT_CREDIT)
        await session.execute(delete(MemberText).where(
            MemberText.group_id == group_id, MemberText.user_id == user_id,
            MemberText.message_id.in_(excess),
        ).execution_options(synchronize_session=False))


async def text_count_before(session, message, minimum):
    group_id, user_id = message["chat"]["id"], message_sender(message)["id"]

    async def count():
        return await session.scalar(
            select(func.count())
            .select_from(MemberText)
            .where(
                MemberText.group_id == group_id,
                MemberText.user_id == user_id,
                MemberText.credit_version == 1,
                MemberText.message_id < message["message_id"],
                ~MemberText.message_id.in_(select(Violation.message_id).where(
                    Violation.group_id == group_id, Violation.message_id.is_not(None))),
            )
        )

    total = await count()
    if total >= minimum:
        return total
    key = f"text-history:v2:{group_id}:{user_id}"
    seeded = await session.get(Meta, key)
    if seeded and int(seeded.value) >= minimum:
        return total
    # Only already-processed originals can provide historical credit. Receipt
    # archiving may already contain later messages from the same polling batch.
    revisions = await session.stream_scalars(
        select(MessageRevision)
        .join(ArchivedMessage, ArchivedMessage.id == MessageRevision.archive_id)
        .join(Inbox, Inbox.id == MessageRevision.update_id)
        .where(
            ArchivedMessage.group_id == group_id,
            ArchivedMessage.sender_id == user_id,
            ArchivedMessage.sender_type == "user",
            ArchivedMessage.message_type == "text",
            ArchivedMessage.source == "telegram",
            ArchivedMessage.message_id < message["message_id"],
            ArchivedMessage.deletion_state == "not_requested",
            MessageRevision.is_edit.is_(False),
            Inbox.state == "done",
            ~ArchivedMessage.message_id.in_(
                select(Violation.message_id).where(Violation.group_id == group_id)
            ),
        )
        .order_by(ArchivedMessage.message_id)
    )
    try:
        async for revision in revisions:
            if revision.reasons:
                continue
            await remember_text(session, revision.payload)
            total = await count()
            if total >= minimum:
                break
    finally:
        await revisions.close()
    if seeded:
        seeded.value = str(minimum)
    else:
        session.add(Meta(key=key, value=str(minimum)))
    return total


async def media_gate_exemption( session, action, group, member):
    if action.actor_id or not group or action.payload.get("chat_id", group.id) != group.id:
        return False
    violation = await session.get(Violation, action.payload.get("violation_id", ""))
    from purrai.reason_policy import matches
    from purrai.shared_policy import effective_rules
    rules = await effective_rules(session, group.id)
    # Also recognize queued tasks from before this update. A combined
    # advertising/profile violation must still follow its own policy.
    if not violation or violation.profile_violation or not violation.reasons or not all(
        matches(reason, "media_gate", rules) for reason in violation.reasons
    ):
        return False
    minimum = group.settings.get("media_min_text_messages", 3)
    from purrai.points_trust import member_trust
    return (
        not group.enabled or not minimum or not restricted_newcomer(member, now(), group.settings)
        or await completed_text_count(session, group.id, action.user_id) >= minimum
        or (await member_trust(session, group.id, action.user_id)).newcomer
    )
