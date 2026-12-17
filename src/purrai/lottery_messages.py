"""Telegram lottery cards and receipts use HTML. Private admin panels use plain text."""
from datetime import datetime
from html import escape
from urllib.parse import quote

from sqlalchemy import select

from purrai.lottery import BEIJING, ENTRY_STATES, STATES, due, remaining_prizes
from purrai.models import LotteryEntry


def state_label(state):
    return "结算中" if state == "settling" else STATES[state]


def reward_label(points, fulfilled):
    if points:
        return f"{points} 积分{'已入账' if fulfilled else '待入账'}"
    return "已发放" if fulfilled else "待管理员发放"


def mention(user_id, name, username=""):
    label = " ".join(name.split())[:60] or "群友"
    link = f"https://t.me/{quote(username, safe='')}" if username else f"tg://user?id={int(user_id)}"
    return f'<a href="{link}">{escape(label)}</a>'


def prize_status(entry):
    if not entry.reward_points and not entry.fulfilled:
        return "请联系群管理员领奖"
    return reward_label(entry.reward_points, entry.fulfilled)


def entry_summary(entry):
    if entry.state in ("refunded", "refund_pending"):
        return "活动已取消"
    if entry.state != "won":
        return ENTRY_STATES[entry.state]
    return f"抽中 <b>{escape(entry.prize_label)}</b> · {reward_label(entry.reward_points, entry.fulfilled)}"


def participation_message(row, entry):
    who = mention(entry.user_id, entry.display_name)
    title = f"<b>{escape(row.config['title'])}</b>"
    if entry.state == "joined":
        return f"🎟 {who} 已成功报名「{title}」，祝你好运！"
    if entry.state == "lost":
        return f"🎲 {who} 参与了「{title}」，这次没抽中。"
    return f"🎉 {title} · 中奖啦！\n恭喜 {who} 抽中 <b>{escape(entry.prize_label)}</b>！\n{prize_status(entry)}"


async def personal_history(session, row, user_id, name):
    entries = (await session.scalars(select(LotteryEntry).where(
        LotteryEntry.lottery_id == row.id, LotteryEntry.user_id == user_id)
        .order_by(LotteryEntry.created_at.desc(), LotteryEntry.id).limit(3))).all()
    header = f"🎟 {mention(user_id, name)} · <b>{escape(row.config['title'])}</b>"
    if not entries:
        return f"{header}\n还没有参与记录。"
    return "\n".join([header, *(f"・{entry_summary(entry)}" for entry in entries)])


def schedule(config):
    if config["draw_mode"] == "time":
        label = "定时开奖" if config["mode"] == "raffle" else "定时结束"
        stamp = datetime.fromtimestamp(config["ends_at"], BEIJING).strftime("%Y-%m-%d %H:%M") if config["ends_at"] else "待设置"
        return f"{label} · {stamp}（北京时间）"
    if config["draw_mode"] == "participants":
        return f"满 {config['participant_target']} 人自动开奖"
    return "管理员手动开奖" if config["mode"] == "raffle" else "管理员手动结束"


def prize_label(prize):
    return prize["name"] + (f"（{prize['points']} 积分）" if prize["kind"] == "points" else "")


def probability(prize, total_weight):
    return f"{prize['weight'] / total_weight * 100:.6f}".rstrip("0").rstrip(".") + "%"


def public_rules(row, remaining=None):
    config = row.config
    instant = config["mode"] == "instant"
    lines = [f"🎉 <b>{escape(config['title'])}</b>", ""]
    total_weight = sum(p["weight"] for p in config["prizes"])
    for index, prize in enumerate(config["prizes"]):
        label = escape(prize_label(prize))
        if prize["kind"] == "none":
            lines.append(f"🎲 {label} · {probability(prize, total_weight)}")
        elif instant:
            left = remaining[index] if remaining is not None else prize["quantity"]
            stock = f"剩 {left} 份 · {probability(prize, total_weight)}" if left else "已抽完"
            lines.append(f"🎁 <b>{label}</b> · {stock}")
        else:
            lines.append(f"🎁 <b>{label}</b> × {prize['quantity']} 份")
    lines.append(f"\n⏰ {schedule(config)}")
    if instant:
        lines.append(f"⚡ 即抽即开 · 每人每天限 {config['daily_limit']} 次")
        if remaining is not None and any(not left and p["quantity"] for left, p in zip(remaining, config["prizes"])):
            lines.append("抽到已领完的奖品算未中奖。")
    if description := config["description"].strip():
        tag = "blockquote expandable" if description.count("\n") >= 3 or len(description) > 100 else "blockquote"
        lines.append(f"\n<{tag}>{escape(description)}</blockquote>")
    return "\n".join(lines)


def admin_summary(row, remaining):
    config = row.config
    lines = [config["title"], state_label(row.state)]
    if config["description"]:
        lines.append(config["description"])
    cost = config["entry_cost"]
    lines.append(f"每次消耗 {cost} 积分" if config["mode"] == "instant" else (
        f"报名消耗 {cost} 积分，每人一次机会，未中奖不退" if cost else "免费报名，每人一次机会"))
    lines.append(schedule(config))
    lines.append(f"当前 {row.participant_count} 人参与" + (f"，已抽 {row.draw_count} 次" if config["mode"] == "instant" else ""))
    lines.append("奖品：")
    total_weight = sum(p["weight"] for p in config["prizes"])
    for index, prize in enumerate(config["prizes"]):
        count = f" · 剩余 {remaining[index]}/{prize['quantity']} 份" if prize["kind"] != "none" else ""
        odds = f" · 概率 {probability(prize, total_weight)}" if config["mode"] == "instant" else ""
        lines.append(prize_label(prize) + count + odds)
    if config["mode"] == "instant":
        lines.append(f"每人每天最多 {config['daily_limit']} 次，北京时间零点重置。每次独立随机。奖品领完后对应概率计为未中奖，其余概率不变。全部领完后自动结束。")
    else:
        slots = sum(prize["quantity"] for prize in config["prizes"])
        lines.append(f"共 {slots} 个中奖名额，每人最多中奖一次。报名人数少于名额时，按上列顺序发放奖品。")
        if cost:
            lines.append("只有管理员在开奖前取消整场活动，才会退回报名积分。")
    if any(p["kind"] == "manual" for p in config["prizes"]):
        lines.append("实物、兑换码等非积分奖品由群管理员发放。")
    return "\n".join(lines)


def keyboard(row):
    buttons = []
    if row.state == "open" and not due(row):
        label = "🎲 抽一次" if row.config["mode"] == "instant" else "🎟 立即报名"
        cost = row.config["entry_cost"]
        label = f"{label} · 消耗 {cost} 积分" if cost else "🎟 免费报名"
        buttons.append([{"text": label, "style": "success", "callback_data": f"lot:join:{row.id}"}])
    buttons.append([{"text": "📋 在群里查我的抽奖记录", "callback_data": f"lot:mine:{row.id}"}])
    return {"inline_keyboard": buttons}


async def public_result(session, row, *, call=None):
    title = escape(row.config["title"])
    status = STATES[row.state]
    if row.state == "cancelled":
        return f"📢 <b>{title}</b> {status}"
    if row.config["mode"] == "raffle":
        lines = [f"🏆 <b>{title} · {status}</b>", ""]
        if not row.draw_count:
            lines.append("本场无人报名。")
        else:
            lines.extend(await winner_lines(session, row, call=call))
    else:
        lines = [f"🎲 <b>{title} · {status}</b>"]
        if not any(await remaining_prizes(session, row)):
            lines.append("奖品已全部抽完。")
    return "\n".join(lines)


async def winner_lines(session, row, *, call=None):
    # Keep a single reliable delivery. Reserve space for the title and result header.
    available = 3700
    lines = []
    previous = None
    users, complete = {}, False
    query = select(LotteryEntry).where(LotteryEntry.lottery_id == row.id, LotteryEntry.state == "won")
    winners = await session.stream_scalars(query.order_by(LotteryEntry.prize_index, LotteryEntry.fulfilled, LotteryEntry.id)
                                          .execution_options(yield_per=64))
    try:
        async for entry in winners:
            group = entry.prize_index, entry.fulfilled
            if group != previous:
                header = f"🎁 <b>{escape(entry.prize_label)}</b> · {prize_status(entry)}"
                available -= len(header.encode("utf-16-le")) // 2 + 3
                if previous is not None:
                    lines.append("")
                lines.append(header)
            who = mention(entry.user_id, entry.display_name)
            available -= len(who.encode("utf-16-le")) // 2 + 1
            if available < 0:
                break
            lines.append(who)
            users[entry.user_id] = entry.display_name
            previous = group
        else:
            complete = True
    finally:
        await winners.close()
    if complete:
        if call:
            # Resolve only names that fit in this message, after closing the DB cursor.
            # Public username links also survive private previews and forwarded copies.
            for user_id, name in users.items():
                member = await call("get_chat_member", chat_id=row.group_id, user_id=user_id)
                user = member.get("user", {})
                if user.get("id") != user_id:
                    raise ValueError("无法核实中奖用户，请重试发送开奖结果")
                if username := user.get("username"):
                    old = mention(user_id, name)
                    lines = [line.replace(old, mention(user_id, name, username)) for line in lines]
        return lines
    remaining = await remaining_prizes(session, row)
    counts = [prize["quantity"] - left for prize, left in zip(row.config["prizes"], remaining)]
    summary = []
    for prize, count in zip(row.config["prizes"], counts):
        if count:
            summary.append(f"🎁 {escape(prize_label(prize))} · {count} 份")
    return [f"共 {sum(counts)} 人中奖", *summary, "\n点击下方按钮查看自己的中奖结果。"]
