"""Group buttons and durable announcements; no AI is involved in drawing."""
from sqlalchemy import select

from purrai.action_delivery import deliver_once
from purrai.action_queue import enqueue
from purrai.errors import ManagementError
from purrai.group_menu import matched_action
from purrai.lottery import deadline_reached, due, outcome, participate, remaining_prizes, require_row, sold_out
from purrai.lottery_messages import entry_summary, keyboard, public_result, public_rules
from purrai.models import Action, Group, Lottery, LotteryEntry, now


class LotteryBot:
    def __init__(self, db, tg, answers=None):
        self.db, self.tg = db, tg
        from purrai.callback_answers import CallbackAnswers
        self.answers = answers or CallbackAnswers(tg, getattr(db, "settings", None))

    async def observe(self, message):
        words = message.get("text", "").strip().split()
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
                if menu_operation or len(words) != 1 or words[0].split("@", 1)[0].lower() != "/lottery":
                    return False
                if "@" in words[0] and words[0].split("@", 1)[1].casefold() != getattr(self.tg, "username", "").casefold():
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
        group_id = query.get("message", {}).get("chat", {}).get("id")
        user, answer = query.get("from", {}), "此抽奖按钮已失效。"
        try:
            if len(parts) != 3 or parts[1] not in ("join", "mine", "rules", "page") or not group_id or not user.get("id") or user.get("is_bot"):
                raise ManagementError(403, answer)
            async with self.db.sessions() as session:
                group = await session.get(Group, group_id)
                if not group or not group.approved:
                    raise ManagementError(403, "本群未获准使用机器人")
                if parts[1] != "page":
                    await require_row(session, group_id, parts[2])
            if parts[1] == "page":
                if not parts[2].isdecimal() or len(parts[2]) > 8 or int(parts[2]) < 1:
                    raise ManagementError(400, answer)
                async with self.db.transaction() as session:
                    await enqueue(session, "lottery_notice", f"lottery-page:{query['id']}", group_id,
                        payload={"phase": "list", "page": int(parts[2]), "message_id": query["message"].get("message_id")})
                answer = f"正在查看第 {int(parts[2])} 页。"
            elif parts[1] == "rules":
                async with self.db.transaction() as session:
                    row = await require_row(session, group_id, parts[2])
                    if row.state != "open" or due(row) or (
                            row.config["mode"] == "instant" and not any(await remaining_prizes(session, row))):
                        raise ManagementError(409, "本场已截止，请发送 /lottery 查看进行中的活动。")
                    await enqueue(session, "lottery_notice", f"lottery-rules:{query['id']}", group_id,
                        payload={"lottery_id": parts[2], "phase": "rules"})
                answer = "完整规则已安排发送到群内，请核对后参与。"
            elif parts[1] == "join":
                member = await self.tg.call("get_chat_member", chat_id=group_id, user_id=user["id"])
                if not (member["status"] in ("member", "creator", "administrator")
                        or member["status"] == "restricted" and member.get("is_member")):
                    raise ManagementError(403, "只有仍在本群的成员可以参与")
                async with self.db.transaction() as session:
                    row = await require_row(session, group_id, parts[2])
                    entry = await participate(session, row, user, query["id"])
                    answer = outcome(entry)
            else:
                async with self.db.sessions() as session:
                    entries = (await session.scalars(select(LotteryEntry).where(
                        LotteryEntry.lottery_id == parts[2], LotteryEntry.user_id == user["id"])
                        .order_by(LotteryEntry.created_at.desc(), LotteryEntry.id).limit(3))).all()
                    answer = ("最近的参与记录：\n" + "\n".join(map(entry_summary, entries))
                              if entries else "你还没有参加此活动。")
        except ManagementError as exc:
            answer = str(exc)
        await self.answers.send(query["id"], answer, show_alert=True)
        return True

    async def close(self):
        await self.answers.close()


async def resume_notices(session, group_id):
    # A removed group may still have unsent results. Never replay an ambiguous send.
    notices = select(Action).where(Action.group_id == group_id, Action.kind == "lottery_notice",
        Action.state == "cancelled", Action.payload["phase"].as_string().in_(("announcement", "result", "winner", "retire")),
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
    text = "本群进行中的抽奖\n点击活动查看完整规则后再参与。" if rows else "本页暂无进行中的抽奖。" if page > 1 else "本群暂时没有进行中的抽奖。"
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
    # Only edit messages with a confirmed Telegram receipt. Keep personal history accessible.
    sent = select(Action.payload["delivery"]["result"]["message_id"].as_integer()).where(
        Action.group_id == row.group_id, Action.kind == "lottery_notice",
        Action.payload["lottery_id"].as_string() == row.id,
        Action.payload["phase"].as_string().in_(("announcement", "rules")),
        Action.payload["delivery"]["state"].as_string() == "confirmed")
    message_ids = set(await session.scalars(sent))
    message_ids.add(row.message_id)
    for message_id in message_ids:
        if message_id:
            await enqueue(session, "lottery_notice", f"lottery:{row.id}:retire:{message_id}", row.group_id,
                payload={"phase": "retire", "lottery_id": row.id, "message_id": message_id})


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
        await deliver_once(call, session, action, "edit_message_reply_markup", chat_id=group.id,
            message_id=action.payload["message_id"], reply_markup=keyboard(row))
        return
    if phase == "winner":
        entry = await session.get(LotteryEntry, action.payload["entry_id"])
        if not entry or entry.fulfilled:
            action.state = "cancelled"
            return
        text = f"{row.config['title']}\n{entry.display_name[:60]}（{entry.user_id}）抽中：{entry.prize_label}\n请联系群管理员领奖。"
        markup = None
    elif phase in ("announcement", "rules"):
        remaining = await remaining_prizes(session, row)
        if row.state != "open" or due(row) or (row.config["mode"] == "instant" and not any(remaining)):
            action.state = "cancelled"
            return
        text, markup = public_rules(row, remaining), keyboard(row)
    elif phase == "result":
        await retire_buttons(session, row)
        text, markup = await public_result(session, row), keyboard(row)
    else:
        action.state = "cancelled"
        return
    response = await deliver_once(call, session, action, "send_message", chat_id=group.id, text=text, reply_markup=markup)
    if phase == "announcement" and response.get("message_id"):
        row.message_id = response["message_id"]
    if phase in ("announcement", "rules") and row.state != "open":
        await retire_buttons(session, row)
