"""Eligible history, frozen request prefixes and confirmed reply receipts."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, literal, or_, select, union_all

from purrai.shared_policy import effective_rules
from purrai.advertisement_store import latest_reviews
from purrai.advertisement_routing import shared_review
from purrai.chat_input import LINK_REASON, has_link, input_reasons
from purrai import chat_commands
from purrai.chat_participation import excluded_ids as participation_exclusions
from purrai.chat_messages import recent_messages
from purrai.group_link_identity import own_channel_id
from purrai.chat_state import UNREADABLE_IMAGE, blocked_message, ignored_text, image_message_ids, mentioned, message_bursts, message_snapshot, permitted_images, session_state, store_state
from purrai.models import ArchivedMessage, ChatMessage, ChatTurn, Group, MessageRevision, Meta, now
from purrai.schemas import GroupSettings
from purrai.policy_work import policy_work
from purrai.rules import message_content, assess
from purrai.message_identity import profile_name
from purrai.telegram_sources import channel_sources, external_channel_reasons, linked_channel_post, stored_channel_sources


def latest_payload():
    # Match archive ordering, including out-of-order originals and edits. The
    # archive_id index bounds each lookup to one message's retained revisions.
    return select(MessageRevision.payload).where(MessageRevision.archive_id == ArchivedMessage.id).order_by(
        MessageRevision.event_at.desc(), MessageRevision.is_edit.desc(),
        MessageRevision.update_id.desc(), MessageRevision.id.desc(),
    ).limit(1).correlate(ArchivedMessage).scalar_subquery()


def exclude_bot_replies(records, excluded):
    while True:
        replies = {row["id"] for row in records if row.get("bot") and row.get("reply_to") in excluded}
        if replies <= excluded:
            return
        excluded.update(replies)


def filter_policy(context, cfg, rules, command_state, recent, sources, speakers, source_metadata,
                  sent_at, names, linked_channel_id, excluded, reviews, message_id, direct,
                  bot_username, payloads, allowed_images, group_id):
    context = [dict(row) for row in context]
    excluded = set(excluded)
    ignored = cfg.chat_ignored_texts + chat_commands.learned(command_state, cfg, rules)
    linked_posts = {identifier for identifier, sender in speakers.items() if linked_channel_id and sender == linked_channel_id}
    context_ids = {row["id"] for row in context}
    links = {identifier for identifier, payload in payloads.items()
             if identifier not in linked_posts and has_link(*message_content(payload), rules=rules)}
    excluded.update(identifier for identifier, payload in payloads.items()
                    if identifier in context_ids and (payload.get("sender_chat") or {}).get("type") == "channel"
                    and not linked_channel_post(payload, linked_channel_id))
    excluded.update(identifier for identifier, timestamp in sent_at.items()
                    if timestamp < now() - cfg.chat_context_hours * 3600)
    excluded.update(identifier for identifier, review in reviews.items()
                    if review.state not in ("clean", "exempt") and not shared_review(review, message_id))
    context = [{**row, "advertisement_reviewed": reviews[row["id"]].state in ("clean", "exempt")}
               if row["id"] in reviews else row for row in context]
    excluded.update(identifier for identifier, sender in speakers.items() if sender in cfg.chat_no_reply_user_ids)
    excluded.update(identifier for identifier, name in names.items()
                    if assess("", [], rules, cfg.model_dump(), sender_name=name)["name_reasons"])
    excluded.update(row.message_id for row in sources if not row.eligible and not (
        row.message_id in allowed_images and row.text.startswith(UNREADABLE_IMAGE)
    ))
    excluded.update(image_message_ids(recent, cfg.chat_burst_seconds) - allowed_images)
    excluded.update(identifier for identifier, origins in source_metadata.items() if external_channel_reasons(
        origins, group_id, cfg.model_dump(), rules, linked_channel_id=linked_channel_id,
    ))
    for burst in message_bursts(recent, cfg.chat_burst_seconds):
        if not any(row.is_bot for row in burst) and any(reason != LINK_REASON for reason in input_reasons(
            "\n".join(row.text for row in burst), rules, cfg.model_dump(),
            direct=direct and any(row.message_id == message_id for row in burst),
        )):
            excluded.update(row.message_id for row in burst)
    records = context + [
        {"id": row.message_id, "speaker_id": row.sender_id, "name": row.sender_name, "text": row.text,
         "bot": row.is_bot, "reply_to": row.reply_to_id}
        for row in sources
    ]
    if cfg.chat_advertiser_cooldown:
        excluded.update(row["id"] for row in records if not row.get("bot")
                        and chat_commands.advertiser_blocked(command_state, row.get("speaker_id"), cfg))
    links.update(row["id"] for row in records if row["id"] not in linked_posts and has_link(row["text"], rules=rules))
    excluded.update(links)
    excluded.update(row["id"] for row in records if row.get("reply_to") in links)
    excluded.update(row["id"] for row in records if (
        not row["text"].strip()
        or ignored_text(row["text"], ignored, bot_username, rules=rules)
        or not row.get("bot") and chat_commands.known_ad(command_state, row["text"], row.get("speaker_id"), row.get("name", ""), rules=rules)
        or not row.get("bot") and any(reason != LINK_REASON or row["id"] not in linked_posts for reason in
            input_reasons(row["text"], rules, cfg.model_dump(), direct=direct and row["id"] == message_id,
                          urls=message_content(payloads.get(row["id"], {}))[1]))
        or not row.get("bot") and assess("", [], rules, cfg.model_dump(), sender_name=row.get("name", ""))["name_reasons"]
    ))
    # Do not keep our old commentary on removed content as a fresh topic.
    exclude_bot_replies(records, excluded)
    result = []
    for row in context:
        if row["id"] in excluded:
            continue
        quote = row.get("quote", "")
        if (row.get("reply_to") in excluded or any(reason != LINK_REASON or row.get("reply_to") not in linked_posts
                for reason in input_reasons(quote, rules, cfg.model_dump(),
                    urls=payloads.get(row["id"], {}).get("reference_urls", [])))
                or quote and (ignored_text(quote, ignored, bot_username, rules=rules)
                              or chat_commands.known_ad(command_state, quote,
                                  row.get("reply_to_speaker_id"), names.get(row.get("reply_to"), row.get("reply_to_name", "")), rules=rules))):
            row = {key: value for key, value in row.items()
                   if key not in ("reply_to", "quote", "reply_to_speaker_id", "reply_to_name")}
        result.append(row)
    return result, excluded


class ChatContext:
    def __init__(self, telegram):
        self.tg = telegram

    async def allowed(self, session, group_id, message_id, sender_id):
        return not await session.scalar(select(blocked_message(group_id, message_id, sender_id)))

    async def recent(self, session, group_id, topic_id):
        return await recent_messages(session, group_id, topic_id)

    async def filter(self, session, group_id, topic_id, context, cfg, *, message_id=0, direct=False):
        """Cached text is reusable only while its sources are still eligible."""
        if not context:
            return []
        _, command_state = await chat_commands.load(session, group_id)
        rules = await effective_rules(session, group_id)
        speakers = {row["id"]: row["speaker_id"] for row in context}
        for row in context:
            if row.get("reply_to"):
                speakers.setdefault(row["reply_to"], row.get("reply_to_speaker_id", 0))
        recent = await self.recent(session, group_id, topic_id)
        allowed_images = permitted_images(recent, message_id, direct, cfg.chat_burst_seconds)
        if direct:
            target = next((row for row in recent if row.message_id == message_id), None)
            if target and target.reply_to_id:
                allowed_images.add(target.reply_to_id)
        sources = [row for row in recent if row.message_id in speakers]
        speakers.update({row.message_id: row.sender_id for row in sources})
        for row in sources:
            if row.reply_to_id:
                speakers.setdefault(row.reply_to_id, 0)
        source_metadata = {row["id"]: row.get("channel_sources", []) for row in context}
        source_metadata.update({row.message_id: stored_channel_sources(row.reply_text) for row in sources})
        # Older chat rows did not retain channel origins. Recover them from the
        # independent archive, including sources already absent from chat's window.
        payloads = {row.message_id: message_snapshot(row) for row in sources}
        sent_at = {row["id"]: row["sent_at"] for row in context if "sent_at" in row}
        sent_at.update({row.message_id: row.sent_at for row in sources})
        names = {row.message_id: row.sender_name for row in sources}
        for identifier, sender, payload, name, username, timestamp in await session.execute(select(
            ArchivedMessage.message_id, ArchivedMessage.sender_id, latest_payload(),
            ArchivedMessage.sender_name, ArchivedMessage.username, ArchivedMessage.sent_at,
        ).where(ArchivedMessage.group_id == group_id, ArchivedMessage.message_id.in_(speakers))):
            sent_at[identifier] = timestamp
            speakers[identifier] = sender or 0
            if sender and sender > 0:
                names[identifier] = profile_name({"first_name": name, "username": username})
            if payload:
                source_metadata[identifier] = channel_sources(payload)
                payloads[identifier] = {**payloads.get(identifier, {}), **payload}
        context = [{**row, "name": names[row["id"]]} if row["id"] in names else row for row in context]
        linked_channel_id = await own_channel_id(session, group_id)
        # Include frozen entries whose small rolling ChatMessage row has aged out.
        # A single batch checks the existing moderation facts, without an LLM call.
        candidates = union_all(*(select(
            literal(identifier).label("message_id"), literal(sender).label("sender_id"),
        ) for identifier, sender in speakers.items())).subquery()
        excluded = set(await session.scalars(select(candidates.c.message_id).where(
            blocked_message(group_id, candidates.c.message_id, candidates.c.sender_id),
        )))
        reviews = await latest_reviews(session, group_id, speakers)
        session.info.setdefault("policy_messages", {}).update({(group_id, identifier): sender for identifier, sender in speakers.items()})
        result, excluded = await policy_work(session, filter_policy, context, cfg, rules, command_state,
            recent, sources, speakers, source_metadata, sent_at, names, linked_channel_id, excluded,
            reviews, message_id, direct, getattr(self.tg, "username", ""), payloads, allowed_images, group_id)
        opening_exempt_ids = {identifier for identifier, payload in payloads.items() if mentioned(payload, self.tg)}
        opening_exempt_ids.update(identifier for identifier, sender in speakers.items()
                                  if linked_channel_id and sender == linked_channel_id)
        excluded.update(await participation_exclusions(session, group_id, topic_id, result, cfg, self.tg,
                                                       opening_exempt_ids=opening_exempt_ids))
        exclude_bot_replies(result, excluded)
        return [({key: value for key, value in row.items()
                  if key not in ("reply_to", "quote", "reply_to_speaker_id", "reply_to_name")}
                 if row.get("reply_to") in excluded else row)
                for row in result if row["id"] not in excluded]

    def clean_conditions(self, group_id, topic_id, allowed_images=()):
        own_reply = (
            select(ChatTurn.id)
            .where(
                ChatTurn.group_id == group_id,
                ChatTurn.topic_id == topic_id,
                ChatTurn.sent_message_id.is_not(None),
                ChatTurn.message_id == ChatMessage.reply_to_id,
            )
            .exists()
        )
        return (
            ChatMessage.group_id == group_id,
            ChatMessage.topic_id == topic_id,
            or_(ChatMessage.eligible.is_(True), and_(
                ChatMessage.message_id.in_(allowed_images), ChatMessage.text.startswith(UNREADABLE_IMAGE),
            )),
            ChatMessage.text != "",
            ~blocked_message(group_id, ChatMessage.message_id, ChatMessage.sender_id),
            or_(
                ChatMessage.is_bot.is_(False),
                and_(
                    ChatMessage.sender_id == self.tg.user_id,
                    own_reply,
                ),
            ),
        )

    async def build(self, session, turn, cfg):
        if turn.review_only:
            return await self.review(session, turn, cfg)
        reset = await session.get(Meta, f"chat_reset:{turn.group_id}")
        reset_at = float(reset.value) if reset else 0
        _, state = await session_state(session, turn.group_id, turn.topic_id)
        continuing = (
            state.get("context_reset", 0) == reset_at and now() - state.get("context_started", 0) < cfg.chat_context_hours * 3600
        )
        history = state.get("sent_context", []) if continuing else []
        history_ids = {row["id"] for row in history}
        cursor = state.get("context_cursor", 0) if continuing else 0
        recent = await self.recent(session, turn.group_id, turn.topic_id)
        allowed_images = permitted_images(recent, turn.message_id, turn.direct, cfg.chat_burst_seconds)
        image_ids = image_message_ids(recent, cfg.chat_burst_seconds) - allowed_images
        conditions = (
            *self.clean_conditions(turn.group_id, turn.topic_id, allowed_images),
            ChatMessage.sent_at >= now() - cfg.chat_context_hours * 3600,
            ChatMessage.received_at >= reset_at,
            ChatMessage.message_id.not_in(image_ids),
            ~select(ChatTurn.id).where(
                ChatTurn.group_id == turn.group_id,
                ChatTurn.message_id == ChatMessage.message_id,
                ChatTurn.state == "pending",
                ChatTurn.direct.is_(True), ChatTurn.id != turn.id,
            ).exists(),
        )
        rows = (
            await session.scalars(
                select(ChatMessage)
                .where(
                    *conditions,
                    ChatMessage.id > cursor,
                    ChatMessage.message_id.not_in(history_ids),
                )
                .order_by(ChatMessage.id.desc())
                .limit(80)
            )
        ).all()
        _, command_state = await chat_commands.load(session, turn.group_id)
        rules = await effective_rules(session, turn.group_id)
        def select_rows():
            ignored = cfg.chat_ignored_texts + chat_commands.learned(command_state, cfg, rules)
            return [row for row in rows if not ignored_text(row.text, ignored, getattr(self.tg, "username", ""), rules=rules)][:cfg.chat_history]
        rows = await policy_work(session, select_rows)
        source_ids = {row.reply_to_id for row in rows if row.reply_to_id}
        sources = (
            {
                row.message_id: row
                for row in (
                    await session.scalars(
                        select(ChatMessage).where(*conditions, ChatMessage.message_id.in_(source_ids))
                    )
                ).all()
            }
            if source_ids
            else {}
        )
        selected, size = [], 0
        for row in rows:
            if size + len(row.text) > 18000:
                break
            selected.append(row)
            size += len(row.text)
        visible_ids = {row["id"] for row in history} | {row.message_id for row in selected}
        result = []
        for row in selected:
            source = sources.get(row.reply_to_id)
            origins = stored_channel_sources(row.reply_text)
            quote = source.text[:500] if source and source.message_id not in visible_ids else ""
            if size + len(quote) > 18000:
                quote = ""
            size += len(quote)
            result.append(
                {
                    "id": row.message_id,
                    "speaker_id": row.sender_id,
                    "name": row.sender_name,
                    "bot": row.is_bot,
                    "text": row.text,
                    "sent_at": row.sent_at,
                    **({"image_unavailable": True} if message_snapshot(row).get("image_unavailable") else {}),
                    **({"channel_sources": origins} if origins else {}),
                    **({"reply_to": row.reply_to_id} if source or row.reply_to_id in visible_ids or row.is_bot else {}),
                    **({"quote": quote} if quote else {}),
                    "time": datetime.fromtimestamp(row.sent_at, ZoneInfo("Asia/Shanghai")).strftime(
                        "%H:%M:%S"
                    ),
                }
            )
        result.reverse()
        for row in selected:
            if not row.reply_to_id:
                continue
            entry = next(item for item in result if item["id"] == row.message_id)
            source = sources.get(row.reply_to_id)
            if source:
                entry.update(reply_to_speaker_id=source.sender_id, reply_to_name=source.sender_name)
                continue
            reference = await self.reference(session, row)
            if reference:
                other_size = sum(len(item["text"]) + len(item.get("quote", ""))
                                 for item in result if item["id"] != row.message_id)
                if "quote" in reference:
                    reference["quote"] = reference["quote"][:max(0, 18000 - other_size - len(entry["text"]))]
                entry.update(reference)
        target = next((row for row in selected if row.message_id == turn.message_id), None)
        if target and turn.direct:
            entry = next(row for row in result if row["id"] == turn.message_id)
            if turn.message_id in image_message_ids(recent, cfg.chat_burst_seconds):
                entry["image_unavailable"] = True
        combined = await self.filter(session, turn.group_id, turn.topic_id, history + result, cfg,
                                     message_id=turn.message_id, direct=turn.direct)
        history = [row for row in combined if row["id"] in history_ids]
        result = [row for row in combined if row["id"] not in history_ids]
        # Preserve eligible sent content; moderation takes priority over prefix reuse.
        # At the bound, rotate a batch instead of shifting the prefix on every message.
        while history and (
            len(history) + len(result) > cfg.chat_history
            or sum(len(row["text"]) + len(row.get("quote", "")) for row in history + result) > 18000
        ):
            history = history[(len(history) + 1) // 2 :]
        return history + result

    async def review(self, session, turn, cfg):
        """Reassess one message without importing it into conversational history."""
        group = await session.get(Group, turn.group_id)
        target = await session.scalar(select(ChatMessage).where(
            ChatMessage.group_id == turn.group_id, ChatMessage.message_id == turn.message_id,
        ))
        if (not group or not group.approved or not group.enabled or not cfg.chat_enabled
                or not cfg.chat_advertiser_cooldown or not target or target.is_bot
                or now() - target.sent_at > cfg.chat_message_max_age_seconds or now() - turn.created_at > cfg.chat_message_max_age_seconds
                or not await self.allowed(session, turn.group_id, turn.message_id, target.sender_id)):
            return []
        return [{"id": target.message_id, "speaker_id": target.sender_id, "name": target.sender_name,
                 "text": target.text, "bot": False, **await self.reference(session, target)}]

    async def reference(self, session, target):
        """Supply factual reply identity, plus eligible explicit image/channel text."""
        try:
            snapshot = json.loads(target.reply_text)
            if snapshot.get("version") != 1 or snapshot.get("message_id") != target.reply_to_id:
                snapshot = {}
        except (ValueError, TypeError, AttributeError):
            snapshot = {}
        archived = await session.scalar(select(ArchivedMessage).where(
            ArchivedMessage.group_id == target.group_id, ArchivedMessage.message_id == target.reply_to_id,
            ArchivedMessage.source == "telegram",
        ))
        sender_id = archived.sender_id if archived else snapshot.get("sender_id", 0)
        sender_name = archived.sender_name if archived else snapshot.get("sender_name", "")
        if not snapshot and not archived:
            return {}
        if not await self.allowed(
            session, target.group_id, target.reply_to_id, sender_id,
        ):
            return {}
        linked_channel_id = await own_channel_id(session, target.group_id)
        own_post = bool(linked_channel_id and sender_id == linked_channel_id)
        include_text = bool(("text" in snapshot or own_post and archived) and not (archived and archived.sender_type == "bot"))
        text = ((archived.text or archived.caption) if archived else snapshot["text"]) if include_text else ""
        group = await session.get(Group, target.group_id)
        rules = await effective_rules(session, target.group_id)
        origins = snapshot.get("reference_sources", [])
        urls = snapshot.get("reference_urls", [])
        if archived:
            payload = await session.scalar(select(latest_payload()).select_from(ArchivedMessage).where(
                ArchivedMessage.id == archived.id,
            ))
            if payload:
                origins = channel_sources(payload)
                urls = message_content(payload)[1]
        def check_reference():
            return (external_channel_reasons(origins, target.group_id, group.settings, rules,
                                             linked_channel_id=linked_channel_id),
                    [reason for reason in input_reasons(text, rules, group.settings, urls=urls)
                     if reason != LINK_REASON or not own_post])
        invalid_source, reasons = await policy_work(session, check_reference)
        if invalid_source:
            return {}
        if reasons:
            text = ""
        image = include_text and bool(archived and archived.message_type == "photo" or snapshot.get("image_unavailable"))
        return {"reply_to": target.reply_to_id,
                **({"reply_to_speaker_id": sender_id} if sender_id else {}),
                **({"reply_to_name": sender_name} if sender_name else {}),
                **({"quote": text[:1600]} if include_text else {}),
                **({"image_unavailable": True} if image else {})}

    async def remember_sent_context(self, session, turn, context):
        group = await session.get(Group, turn.group_id)
        cfg = GroupSettings.model_validate(group.settings)
        row, state = await session_state(session, turn.group_id, turn.topic_id)
        reset = await session.get(Meta, f"chat_reset:{turn.group_id}")
        reset_at = float(reset.value) if reset else 0
        if state.get("context_reset", 0) != reset_at or now() - state.get("context_started", 0) >= cfg.chat_context_hours * 3600:
            state["context_started"] = now()
        cursor = await session.scalar(select(func.max(ChatMessage.id)).where(
            ChatMessage.group_id == turn.group_id, ChatMessage.topic_id == turn.topic_id,
        )) or 0
        waiting = await session.scalar(select(func.min(ChatMessage.id)).join(ChatTurn, and_(
            ChatTurn.group_id == ChatMessage.group_id, ChatTurn.message_id == ChatMessage.message_id,
        )).where(
            ChatMessage.group_id == turn.group_id, ChatMessage.topic_id == turn.topic_id,
            ChatTurn.state == "pending",
        ))
        state.update(
            sent_context=context,
            context_reset=reset_at,
            # An unready message has not been sent to the model yet. Keep it
            # beyond the cursor; already-frozen entries are deduplicated above.
            context_cursor=min(cursor, waiting - 1) if waiting is not None else cursor,
        )
        store_state(session, row, turn.group_id, turn.topic_id, state)


    async def valid_turn(self, session, turn, original, sender_id, context):
        current = await session.get(ChatTurn, turn.id)
        group = await session.get(Group, turn.group_id)
        target = await session.scalar(
            select(ChatMessage).where(
                ChatMessage.group_id == turn.group_id,
                ChatMessage.message_id == turn.message_id,
            )
        )
        reset = await session.get(Meta, f"chat_reset:{turn.group_id}")
        cfg = GroupSettings.model_validate(group.settings)
        valid = (
            current.state == "generating"
            and group.approved
            and group.settings.get("chat_enabled")
            and target
            and (target.eligible or turn.review_only)
            and target.sender_id == sender_id
            and (turn.review_only or sender_id not in group.settings.get("chat_no_reply_user_ids", []))
            and target.text == original
            and now() - target.sent_at <= cfg.chat_message_max_age_seconds
            and now() - turn.created_at <= cfg.chat_message_max_age_seconds
            and not (reset and float(reset.value) > turn.created_at)
            and await self.allowed(session, turn.group_id, turn.message_id, sender_id)
        )
        if valid:
            valid = context == (await self.review(session, turn, cfg) if turn.review_only else
                                await self.filter(session, turn.group_id, turn.topic_id, context, cfg,
                                                  message_id=turn.message_id, direct=turn.direct))
        return current, group, valid
