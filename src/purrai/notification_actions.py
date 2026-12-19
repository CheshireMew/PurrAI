"""Message deletion, notifications and archive delivery."""

from aiogram.exceptions import TelegramBadRequest

from purrai.action_delivery import deliver_once
from purrai.admin_labels import OPERATIONS, STATE
from purrai.media_gate import media_gate_exemption
from purrai.models import (
    Action,
    now,
)
from purrai.verification_state import matches_action
from purrai.runtime_notice_delivery import send_notice


class NotificationActions:
    def __init__(self, db, transport):
        self.db, self.action_call = db, transport.call

    async def prepare(self, session, action, group, verification, member):
        if not matches_action(action, verification, member):
            action.state = "cancelled"
            return False
        return True

    async def owner_alert(self, session, action, group, verification, member):
        return await send_notice(self.action_call, session, action)

    async def delete_action_message(self, session, action):
        if action.dedupe_key.startswith("cleanup:chat-reply:"):
            from purrai.chat_retraction import prepare_retraction
            if not await prepare_retraction(session, action):
                return
        try:
            await self.action_call(
                session,
                action,
                "delete_message",
                chat_id=action.payload.get("chat_id", action.group_id),
                message_id=action.payload["message_id"],
            )
        except TelegramBadRequest as exc:
            if "message to delete not found" not in str(exc).lower():
                raise
            action.payload = {**action.payload, "already_absent": True}

    async def delete(self, session, action, group, verification, member):
        from purrai.message_activity import slow_repeat_unchanged

        if any(group.settings.get(key) != value for key, value in action.payload.get("spam_settings", {}).items()):
            action.state, action.error = "cancelled", "刷屏设置已变化，取消旧删除任务"
            return
        if not await slow_repeat_unchanged(session, action, member):
            action.state, action.error = "cancelled", "慢速重复消息已变化，取消旧删除任务"
            return
        if "spam_fingerprint" in action.payload:
            from purrai.models import Fingerprint
            fingerprint = await session.get(Fingerprint, (group.id, action.user_id, action.payload["message_id"]))
            if not fingerprint or fingerprint.digest != action.payload["spam_fingerprint"]:
                action.state, action.error = "cancelled", "消息已编辑，取消旧刷屏删除任务"
                return
        if await media_gate_exemption(session, action, group, member):
            action.state, action.error = "cancelled", "成员已免除新成员发图门槛"
            return
        await self.delete_action_message(session, action)

    async def notify(self, session, action, group, verification, member):
        if "text" in action.payload:
            await deliver_once(self.action_call, session, action, "send_message",
                chat_id=action.payload["chat_id"], text=action.payload["text"][:4000])
            return
        sources = [await session.get(Action, identifier) for identifier in action.payload["action_ids"]]
        if any(item and item.state == "pending" for item in sources):
            action.available_at = now() + 2
            return False
        lines = [f"PurrAI · {group.title if group else '管理'} · 执行结果"]
        for source in sources[:20]:
            if source:
                target = f" · 用户 {source.user_id}" if source.user_id is not None else ""
                reason = source.error
                if reason and source.state == "failed" and action.payload["chat_id"] == action.group_id:
                    reason = "请在后台操作记录查看具体原因。"
                if not reason and source.payload.get("outcome") == "already_restricted":
                    reason = "已有相同或更严格的禁言，保留当前成员权限"
                lines.append(
                    f"{OPERATIONS.get(source.kind, source.kind)}{target}："
                    f"{STATE.get(source.state, source.state)}"
                    + (f"\n原因：{reason}" if reason else "")
                )
                if source.kind == "join_link" and source.state == "succeeded":
                    lines.append(source.payload.get("invite_link", ""))
        if len(sources) > 20:
            lines.append(f"共 {len(sources)} 项；其余结果可在机器人操作记录查看。")
        await deliver_once(
            self.action_call, session, action, "send_message", chat_id=action.payload["chat_id"], text="\n".join(lines)[:4000]
        )

    async def join_link(self, session, action, group, verification, member):
        response = await deliver_once(
            self.action_call, session,
            action,
            "create_chat_invite_link",
            chat_id=group.id,
            name="PurrAI 验证入群",
            creates_join_request=True,
        )
        action.payload = {**action.payload, "invite_link": response["invite_link"]}
        from purrai.group_link_identity import remember_group_link

        await remember_group_link(session, group.id, response["invite_link"])

    async def export_archive(self, session, action, group, verification, member):
        from purrai.archive import export_document
        from purrai.schemas import ArchiveFilter

        filters = ArchiveFilter.model_validate(action.payload["filters"])
        content, count = await session.info["action_execution"].external(
            lambda: export_document(self.db, group.id, filters, action.payload["cutoff"])
        )
        await deliver_once(
            self.action_call, session,
            action,
            "send_document",
            chat_id=action.actor_id,
            document=bytes(content),
            filename=f"purrai-{group.id}-messages.jsonl",
            caption=f"{group.title} · {count} 条归档消息，包含编辑版本与处置结果。媒体仅保存标识和元数据。",
        )
        action.payload = {**action.payload, "exported_count": count}

    async def warn(self, session, action, group, verification, member):
        # The same key identifies pending notifications created by earlier releases.
        if action.dedupe_key.startswith("ai-ad-notice:") and not group.settings.get("ai_ad_mute_notice", False):
            action.state, action.error = "cancelled", "本群已关闭 AI 广告禁言通知"
            return
        await deliver_once(self.action_call, session, action, "send_message", chat_id=group.id, text=action.payload["text"])

    async def auto_reply(self, session, action, group, verification, member):
        from purrai.auto_replies import send_reply
        return await send_reply(self.action_call, session, action, group)

    async def points_message(self, session, action, group, verification, member):
        from purrai.points_bot import process_message
        return await process_message(self.action_call, session, action, group)

    async def lottery_notice(self, session, action, group, verification, member):
        from purrai.lottery_bot import process_notice
        return await process_notice(self.action_call, session, action, group)

    async def group_menu(self, session, action, group, verification, member):
        from purrai.group_menu import send_menu
        return await send_menu(self.action_call, session, action, group)
