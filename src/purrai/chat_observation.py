"""Record incoming chat messages and decide whether to queue a reply."""

import logging

from sqlalchemy import delete, select

from purrai.shared_policy import effective_rules
from purrai.chat_input import LINK_REASON, has_link, input_reasons
from purrai import chat_commands
from purrai.chat_participation import assess as participation_reason
from purrai.chat_retraction import RECEIPT_RETENTION
from purrai.group_link_identity import own_channel_id
from purrai.chat_state import (
    UNREADABLE_IMAGE, addressed, chat_sender, has_image, human_message, ignored_text,
    mentioned, message_bursts, reply_snapshot,
)
from purrai.models import ChatMessage, ChatTurn, Group, now
from purrai.rules import message_content, assess, ai_keyword_rules
from purrai.message_identity import profile_name
from purrai.schemas import GroupSettings
from purrai.stickers import sticker_text
from purrai.chat_telemetry import observation
from purrai.telegram_sources import channel_sources, external_channel_reasons, linked_channel_post
from purrai.policy_work import PolicyExecution, policy_work
from purrai.action_execution import ActionSuperseded

logger = logging.getLogger(__name__)


class ChatObservation:
    def __init__(self, db, telegram, settings, contexts, stickers, wakeup):
        self.db, self.tg, self.settings = db, telegram, settings
        self.contexts, self.stickers, self.wakeup = contexts, stickers, wakeup

    async def observe(self, message, edited=False, update_id=0):
        # Each handoff rechecks its source/configuration. A concurrent edit
        # restarts observation with the same durable message identity.
        for _ in range(3):
            try:
                return await self.observe_current(message, edited, update_id)
            except ActionSuperseded:
                continue
        raise ConnectionError("聊天输入在检查期间持续变化，稍后重试")

    async def observe_current(self, message, edited=False, update_id=0):
        if message.get("chat", {}).get("type") not in ("group", "supergroup"):
            return
        group_id, message_id = message["chat"]["id"], message["message_id"]
        sender = chat_sender(message)
        text = sticker_text(message)
        async with PolicyExecution(self.db) as session:
            session.info["policy_messages"] = {(group_id, message_id): sender.get("id", 0)}
            row = await session.scalar(
                select(ChatMessage).where(
                    ChatMessage.group_id == group_id,
                    ChatMessage.message_id == message_id,
                )
            )
            group = await session.get(Group, group_id)
            if not group or not group.approved:
                return
            linked_channel_id = await own_channel_id(session, group_id)
            channel_post = linked_channel_post(message, linked_channel_id)
            if channel_post:
                sender = {"id": linked_channel_id, "first_name": message["sender_chat"].get("title", "")}
                session.info["policy_messages"] = {(group_id, message_id): linked_channel_id}
            cfg = GroupSettings.model_validate(group.settings)
            no_reply = sender.get("id") in cfg.chat_no_reply_user_ids
            if row and (message.get("edit_date", 0), update_id) < (row.edited_at, row.update_id):
                return
            if not row and (not cfg.chat_enabled or not self.settings.chat_ready):
                return
            direct = addressed(message, self.tg, cfg.chat_name)
            rules = await effective_rules(session, group_id)
            urls = message_content(message)[1]
            def assess_input():
                reasons = input_reasons(text, rules, group.settings, direct=direct, urls=urls)
                if channel_post:
                    reasons = [reason for reason in reasons if reason != LINK_REASON]
                reasons += assess("", [], rules, group.settings, sender_name=profile_name(sender))["name_reasons"]
                reply = message.get("reply_to_message") or {}
                if not linked_channel_post(reply, linked_channel_id) and has_link(*message_content(reply), rules=rules):
                    reasons.append(LINK_REASON)
                reasons += external_channel_reasons(channel_sources(message), group_id, group.settings, rules,
                                                    linked_channel_id=linked_channel_id)
                return reasons
            reasons = await policy_work(session, assess_input)
            allowed = bool(sender.get("id")) and await self.contexts.allowed(session, group_id, message_id, sender["id"])
            human = await policy_work(session, human_message, message, bot_username=getattr(self.tg, "username", ""), rules=rules)
            command_state = await chat_commands.observe(
                session, group_id, {**message, "from": sender}, cfg,
                eligible=bool(not no_reply and not direct and not reasons and not urls and not has_image(message)
                              and not (message.get("forward_origin") or message.get("forward_date"))
                              and human and allowed),
                edited=edited, advertising=bool(reasons), rules=rules,
            )
            ignored = cfg.chat_ignored_texts + await policy_work(session, chat_commands.learned, command_state, cfg, rules)
            command = await policy_work(session, ignored_text, text, ignored, getattr(self.tg, "username", ""), rules=rules)
            can_review = bool(
                not reasons and not command and allowed and group.enabled and cfg.chat_advertiser_cooldown
                and sender.get("id") not in self.settings.superadmin_ids
                and human
                and not has_image(message)
            )
            keyword_review = can_review and bool(await policy_work(session, ai_keyword_rules, text, rules, profile_name(sender)))
            known_ad = await policy_work(session, chat_commands.known_ad, command_state, text, sender.get("id"), profile_name(sender), rules=rules)
            review_only = can_review and (
                known_ad
                or chat_commands.advertiser_blocked(command_state, sender.get("id"), cfg)
            )
            if known_ad:
                reasons.append("聊天广告历史命中")
            if cfg.chat_advertiser_cooldown and (any(getattr(reason, "advertiser_cooldown", False) for reason in reasons)
                    or known_ad):
                await chat_commands.remember_advertiser(session, group_id, sender.get("id"))
            if cfg.chat_advertiser_cooldown and chat_commands.advertiser_blocked(command_state, sender.get("id"), cfg):
                reasons.append("广告账号聊天冷却中")
            image = has_image(message) and await policy_work(session, human_message, {**message, "text": UNREADABLE_IMAGE}, rules=rules)
            eligible = (channel_post and bool(text) or await policy_work(session, human_message,
                {**message, "text": text or UNREADABLE_IMAGE} if image else message, ignored,
                bot_username=getattr(self.tg, "username", ""), rules=rules,
            )) and (channel_post or direct or not (image or
                has_image(message.get("reply_to_message") or {}) and
                not linked_channel_post(message.get("reply_to_message") or {}, linked_channel_id)))
            if command:
                image, eligible = False, False
                logger.info("聊天口令已排除 group=%s message=%s", group_id, message_id)
            if eligible and not no_reply and not reasons and allowed and not image and not channel_post:
                topic_id = (message.get("message_thread_id") or 0) if message.get("is_topic_message") else 0
                reason = await participation_reason(
                    session, group_id, topic_id, message_id, sender["id"], text, cfg, self.tg,
                    reply_to=(message.get("reply_to_message") or {}).get("message_id", 0),
                    reference_text=(UNREADABLE_IMAGE if direct and has_image(message.get("reply_to_message") or {})
                                    else message_content(message.get("reply_to_message") or {})[0]),
                    remember=not row and not edited and now() - cfg.chat_message_max_age_seconds <= message["date"] <= now() + 60,
                    explicit_mention=mentioned(message, self.tg),
                )
                if reason:
                    reasons.append(reason)
            eligible = eligible and not reasons and not no_reply
            if no_reply:
                image = False
            # Conversational repetition/short-opening gates must not suppress a
            # configured keyword review. Eligible conversations retain normal replies.
            review_only = review_only or keyword_review and (not eligible or not cfg.chat_proactive and not direct)
            if eligible or image:
                eligible, image = eligible and allowed, image and allowed
            if image and not reasons:
                text = UNREADABLE_IMAGE + ("\n" + text if text else "")
            if reasons:
                image = False
                logger.info("聊天输入已拦截 group=%s message=%s reasons=%s", group_id, message_id, reasons)
            topic = (message.get("message_thread_id") or 0) if message.get("is_topic_message") else 0
            if cfg.chat_enabled and self.settings.chat_ready and sender.get("id"):
                explanation = ("广告后续审查，不参与聊天" if review_only else "不回复名单：不参与聊天" if no_reply else "聊天忽略口令" if command else "；".join(reasons) if reasons else
                    "目标成员或消息已受限" if not allowed else "图片不可读取，未直接叫到机器人" if image and not direct else
                    "消息已超过处理时限" if now() - message["date"] > cfg.chat_message_max_age_seconds else
                    "主动参与已关闭，未直接叫到机器人" if not cfg.chat_proactive and not direct else
                    "编辑或重复收到的消息，不新建回复" if edited or row else
                    "消息不属于可参与的普通文字对话" if not eligible else
                    "本群关联频道帖，保留作聊天上下文" if channel_post else "已进入聊天调度，等待模型判断")
                await observation(session, group_id, message_id, topic,
                                  "context" if channel_post and eligible else "queued" if (eligible or review_only) and not (edited or row) and (cfg.chat_proactive or direct or review_only)
                                  and not (image and not direct) and now() - message["date"] <= cfg.chat_message_max_age_seconds else "filtered", explanation)
            if row:
                row.text, row.eligible = text[:1600], eligible
                row.sender_name = profile_name(sender)
                row.reply_text = reply_snapshot(message, direct=direct, linked_channel_id=linked_channel_id)
                row.edited_at, row.update_id = message.get("edit_date", 0), update_id
                return  # Editing and redelivery never create another reply.
            if not (eligible or image or review_only or reasons and human) or (edited and not image) or not cfg.chat_enabled or not self.settings.chat_ready:
                return
            # Ordinary supergroup replies also carry a thread ID. Only forum
            # topic messages belong to separate conversations and send targets.
            topic_id = (message.get("message_thread_id") or 0) if message.get("is_topic_message") else 0
            reply = message.get("reply_to_message") or {}
            row = ChatMessage(
                group_id=group_id,
                topic_id=topic_id,
                message_id=message_id,
                sender_id=sender["id"],
                sender_name=profile_name(sender),
                text=text[:1600],
                reply_to_id=reply.get("message_id", 0),
                reply_text=reply_snapshot(message, direct=direct, linked_channel_id=linked_channel_id),
                sent_at=message["date"],
                received_at=now(),
                update_id=update_id,
                eligible=eligible,
            )
            session.add(row)
            await session.flush()
            # Only a small rolling chat window is kept; the independent archive is untouched.
            older = (
                select(ChatMessage.id)
                .where(
                    ChatMessage.group_id == group_id,
                    ChatMessage.topic_id == topic_id,
                )
                .order_by(ChatMessage.sent_at.desc(), ChatMessage.message_id.desc())
                .offset(80)
            )
            await session.execute(delete(ChatMessage).where(ChatMessage.id.in_(older)))
            if channel_post or not await self.schedule(session, row, cfg, message, direct, image, reasons, review_only):
                return
        self.wakeup.set()

    async def schedule(self, session, row, cfg, message, direct, image, reasons, review_only=False):
        group_id, topic_id = row.group_id, row.topic_id
        message_id = row.message_id
        if review_only:
            from purrai.models import AdvertisementReview
            if await session.scalar(select(AdvertisementReview.id).where(
                AdvertisementReview.group_id == group_id, AdvertisementReview.message_id == message_id).limit(1)):
                return  # The independent queue owns review and its retry lifecycle.
            if now() - message["date"] > cfg.chat_message_max_age_seconds:
                return
            session.add(ChatTurn(group_id=group_id, topic_id=topic_id, message_id=message_id,
                                 review_only=True, available_at=now()))
            return True
        recent = await self.contexts.recent(session, group_id, topic_id)
        burst = next((items for items in message_bursts(recent, cfg.chat_burst_seconds) if row in items), [])
        if not burst:
            return  # Old recovered messages may already be outside the rolling window.
        if reasons or image and not direct:
            return
        await self.stickers.activity(session, group_id, topic_id, cfg.chat_antifraud_interval)
        if not cfg.chat_proactive and not direct:
            logger.info("聊天未进入模型 group=%s message=%s reason=主动参与关闭，消息未叫到机器人", group_id, message_id)
            return
        if now() - message["date"] > cfg.chat_message_max_age_seconds:
            logger.info(
                "聊天未进入模型 group=%s topic=%s message=%s reason=消息已过期",
                group_id, topic_id, message_id,
            )
            return  # Recovered history supplies context, never belated interjections.
        session.add(
            ChatTurn(
                group_id=group_id,
                topic_id=topic_id,
                message_id=message_id,
                direct=direct,
                available_at=now(),
            )
        )
        await session.execute(
            delete(ChatTurn).where(
                ChatTurn.group_id == group_id,
                ChatTurn.created_at < now() - RECEIPT_RETENTION,
                ChatTurn.state.not_in(("pending", "generating", "sending")),
            )
        )
        return True
