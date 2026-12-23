"""Group buttons and durable announcements; no AI is involved in drawing."""
from functools import partial

from sqlalchemy import select

from purrai.action_delivery import deliver_once
from purrai.action_queue import enqueue
from purrai.command_text import addressed_command
from purrai.errors import ManagementError
from purrai.group_menu import matched_action
from purrai.lottery import deadline_reached, due, participate, remaining_prizes, require_row, sold_out
from purrai.lottery_messages import keyboard, participation_message, personal_history, public_result, public_rules
from purrai.models import Action, Group, Lottery, LotteryEntry, now
from purrai.sender_identity import sender_name


def lottery_command(text, username):
    words = text.strip().split()
    return len(words) == 1 and addressed_command(words[0], username) == "/lottery"


class LotteryBot:
    def __init__(self, db, tg, answers=None):
        self.db, self.tg = db, tg
        from purrai.callback_answers import CallbackAnswers
        self.answers = answers or CallbackAnswers(tg, getattr(db, "settings", None))

    async def observe(self, message):
        chat, user = message.get("chat", {}), message.get("from", {})
        if (chat.get("type") not in ("group", "supergroup") or not user.get("id") or user.get("is_bot")
                or message.get("sender_chat") or now() - message.get("date", 0) > 120):
            return False
        async with self.db.transaction() as session:
            group = await session.get(Group, chat["id"])
            if not group or not group.approved:
                return False
            menu_operation = await matched_action(session, group.id, message.get("text", ""))
            if menu_operation != "lottery":
                if menu_operation or not lottery_command(message.get("text", ""), getattr(self.tg, "username", "")):
                    return False
            elif message.get("via_bot") or message.get("forward_origin"):
                return False
            await enqueue(session, "lottery_notice", f"lottery-list:{group.id}:{message['message_id']}", group.id,
                payload={"phase": "list", **({"menu_text": message["text"]} if menu_operation else {})})
        return True

    async def callback(self, query):
        data = query.get("data", "")
        if not data.startswith("lot:"):
            return False
        parts = data.split(":")
        message = query.get("message", {})
        group_id = message.get("chat", {}).get("id")
        topic_id = message.get("message_thread_id") if message.get("is_topic_message") else None
        user, answer = query.get("from", {}), ""
        try:
            if len(parts) != 3 or parts[1] not in ("join", "mine", "rules", "page") or not group_id or not user.get("id") or user.get("is_bot"):
                raise ManagementError(403, "此抽奖按钮已失效。")
            async with self.db.sessions() as session:
                group = await session.get(Group, group_id)
                if not group or not group.approved:
                    raise ManagementError(403, "本群未获准使用机器人")
                if parts[1] != "page":
                    await require_row(session, group_id, parts[2])
            if parts[1] == "page":
                if not parts[2].isdecimal() or len(parts[2]) > 8 or int(parts[2]) < 1:
                    raise ManagementError(400, "此抽奖按钮已失效。")
                async with self.db.transaction() as session:
                    await enqueue(session, "lottery_notice", f"lottery-page:{query['id']}", group_id,
                        payload={"phase": "list", "page": int(parts[2]), "message_id": query["message"].get("message_id")})
            elif parts[1] == "rules":
                async with self.db.transaction() as session:
                    row = await require_row(session, group_id, parts[2])
                    if row.state != "open" or due(row) or (
                            row.config["mode"] == "instant" and not any(await remaining_prizes(session, row))):
                        raise ManagementError(409, "本场已截止，请发送 /lottery 查看进行中的活动。")
                    await enqueue(session, "lottery_notice", f"lottery-rules:{query['id']}", group_id,
                        payload={"lottery_id": parts[2], "phase": "rules", "topic_id": topic_id})
            elif parts[1] == "join":
                member = await self.tg.call("get_chat_member", chat_id=group_id, user_id=user["id"])
                if not (member["status"] in ("member", "creator", "administrator")
                        or member["status"] == "restricted" and member.get("is_member")):
                    raise ManagementError(403, "只有仍在本群的成员可以参与")
                async with self.db.transaction() as session:
                    row = await require_row(session, group_id, parts[2])
                    await participate(session, row, user, query["id"], topic_id=topic_id)
            else:
                async with self.db.transaction() as session:
                    await enqueue(session, "lottery_notice", f"lottery-mine:{query['id']}", group_id, user["id"],
                        payload={"lottery_id": parts[2], "phase": "mine", "topic_id": topic_id,
                                 "display_name": sender_name(user, limit=60)})
        except ManagementError as exc:
            # Only the person who tapped should see errors such as their current balance.
            answer = str(exc)
        await self.answers.send(query["id"], answer)
        return True

    async def close(self):
        await self.answers.close()


async def resume_notices(session, group_id):
    # A removed group may still have unsent results. Never replay an ambiguous send.
    notices = select(Action).where(Action.group_id == group_id, Action.kind == "lottery_notice",
        Action.state == "cancelled", Action.payload["phase"].as_string().in_(("announcement", "result", "winner", "retire", "pin")),
        Action.error.in_(("", "所有者已撤销此群接入"))).order_by(Action.created_at.desc())
    for action in await session.scalars(notices):
        if action.payload.get("delivery", {}).get("state") not in (None, "rejected"):
            continue
        row = await session.get(Lottery, action.payload["lottery_id"])
        if not row or row.group_id != group_id or not row.opened_at:
            continue
        phase = action.payload["phase"]
        if phase in ("announcement", "result"):
            from purrai.lottery_admin import latest_notice
            if due(row) or await session.scalar(latest_notice(row)) is not action:
                continue
        action.state, action.error, action.available_at = "pending", "", now()


async def list_activities(call, session, action, group):
    page = action.payload.get("page", 1)
    query = select(Lottery).where(Lottery.group_id == group.id, Lottery.state == "open",
        ~deadline_reached(), ~sold_out()).order_by(Lottery.created_at.desc(), Lottery.id)
    rows = (await session.scalars(query.offset((page - 1) * 10).limit(11))).all()
    text = "🎉 本群进行中的抽奖" if rows else "本页暂无进行中的抽奖。" if page > 1 else "本群暂时没有进行中的抽奖。"
    buttons = [[{"text": row.config["title"], "callback_data": f"lot:rules:{row.id}"}] for row in rows[:10]]
    navigation = []
    if page > 1:
        navigation.append({"text": "上一页", "callback_data": f"lot:page:{page - 1}"})
    if len(rows) > 10:
        navigation.append({"text": "下一页", "callback_data": f"lot:page:{page + 1}"})
    if navigation:
        buttons.append(navigation)
        text += f"\n第 {page} 页"
    message_id = action.payload.get("message_id")
    await deliver_once(call, session, action, "edit_message_text" if message_id else "send_message",
        chat_id=group.id, text=text, reply_markup={"inline_keyboard": buttons},
        **({"message_id": message_id} if message_id else {}))


async def retire_buttons(session, row):
    # Telegram can promote a lone inline button into the pinned banner.
    # Keep the history button only on unpinned activity details.
    phase = Action.payload["phase"].as_string()
    sent = select(Action.payload["delivery"]["result"]["message_id"].as_integer(), phase).where(
        Action.group_id == row.group_id, Action.kind == "lottery_notice",
        Action.payload["lottery_id"].as_string() == row.id,
        phase.in_(("announcement", "rules")),
        Action.payload["delivery"]["state"].as_string() == "confirmed")
    messages = dict((await session.execute(sent)).all())
    messages[row.message_id] = "announcement"
    for message_id, source in messages.items():
        if message_id:
            await enqueue(session, "lottery_notice", f"lottery:{row.id}:retire:{message_id}", row.group_id,
                payload={"phase": "retire", "lottery_id": row.id, "message_id": message_id,
                         "keep_history": source == "rules"})


async def process_notice(call, session, action, group):
    if not group or not group.approved:
        action.state = "cancelled"
        return
    phase = action.payload["phase"]
    if phase == "list":
        if ("menu_text" in action.payload
                and await matched_action(session, group.id, action.payload["menu_text"]) != "lottery"):
            action.state, action.error = "cancelled", "底部菜单已更新或清除，取消旧按钮任务"
            return
        return await list_activities(call, session, action, group)
    row = await require_row(session, group.id, action.payload["lottery_id"])
    if not row.opened_at or (phase in ("result", "retire") and row.state == "open"):
        action.state = "cancelled"
        return
    if phase == "retire":
        markup = keyboard(row) if action.payload.get("keep_history") else None
        await deliver_once(call, session, action, "edit_message_reply_markup", chat_id=group.id,
            message_id=action.payload["message_id"], reply_markup=markup)
        return
    if phase == "pin":
        await deliver_once(call, session, action, "pin_chat_message", chat_id=group.id,
            message_id=action.payload["message_id"], disable_notification=True)
        return
    markup = None
    if phase in ("participation", "winner"):
        entry = await session.get(LotteryEntry, action.payload["entry_id"])
        if not entry or entry.lottery_id != row.id or (row.config["mode"] == "raffle" and row.state != "open"):
            action.state = "cancelled"
            return
        text = participation_message(row, entry)
    elif phase == "mine":
        text = await personal_history(session, row, action.user_id, action.payload["display_name"])
    elif phase in ("announcement", "rules"):
        remaining = await remaining_prizes(session, row)
        if row.state != "open" or due(row) or (row.config["mode"] == "instant" and not any(remaining)):
            action.state = "cancelled"
            return
        text, markup = public_rules(row, remaining), keyboard(row)
    elif phase == "result":
        await retire_buttons(session, row)
        text = await public_result(session, row, call=partial(call, session, action))
    else:
        action.state = "cancelled"
        return
    options = {"message_thread_id": action.payload["topic_id"]} if action.payload.get("topic_id") else {}
    response = await deliver_once(call, session, action, "send_message", chat_id=group.id, text=text,
        parse_mode="HTML", link_preview_options={"is_disabled": True}, reply_markup=markup,
        disable_notification=phase in ("participation", "mine"), **options)
    if phase == "announcement" and response.get("message_id"):
        row.message_id = response["message_id"]
    if response.get("message_id") and (phase == "announcement" or phase == "result" and row.state in ("drawn", "closed")):
        # Pin separately so a permission error cannot resend the announcement or result.
        message_id = response["message_id"]
        await enqueue(session, "lottery_notice", f"lottery:{row.id}:pin:{message_id}", row.group_id,
            payload={"phase": "pin", "lottery_id": row.id, "message_id": message_id})
    if phase in ("announcement", "rules") and row.state != "open":
        await retire_buttons(session, row)
