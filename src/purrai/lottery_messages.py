"""Public rules and results use the exact saved configuration."""
from datetime import datetime

from sqlalchemy import select

from purrai.lottery import BEIJING, ENTRY_STATES, STATES, due, remaining_prizes
from purrai.models import LotteryEntry


def state_label(state):
    return "结算中" if state == "settling" else STATES[state]


def reward_label(points, fulfilled):
    if points:
        return f"{points} 积分{'已入账' if fulfilled else '待入账'}"
    return "已发放" if fulfilled else "待管理员发放"


def entry_summary(entry):
    if entry.state == "refunded":
        return f"已退回 {entry.fee} 报名积分" if entry.fee else "活动已取消"
    if entry.state == "refund_pending":
        return f"待退回 {entry.fee} 报名积分"
    if entry.state != "won":
        return ENTRY_STATES[entry.state]
    return f"已中奖：{entry.prize_label[:20]} · {reward_label(entry.reward_points, entry.fulfilled)}"


def public_rules(row, remaining=None):
    config = row.config
    lines = [config["title"], state_label(row.state)]
    if config["description"]:
        lines.append(config["description"])
    cost = config["entry_cost"]
    lines.append(f"每次消耗 {cost} 积分" if config["mode"] == "instant" else (
        f"报名消耗 {cost} 积分，每人一次机会，未中奖不退" if cost else "免费报名，每人一次机会"))
    if config["draw_mode"] == "time":
        label = "定时开奖" if config["mode"] == "raffle" else "定时结束"
        stamp = datetime.fromtimestamp(config["ends_at"], BEIJING).strftime("%Y-%m-%d %H:%M") if config["ends_at"] else "待设置"
        lines.append(f"{label} · {stamp}（北京时间）")
    elif config["draw_mode"] == "participants":
        lines.append(f"满 {config['participant_target']} 人自动开奖")
    else:
        lines.append("管理员手动开奖" if config["mode"] == "raffle" else "管理员手动结束")
    lines.append(f"当前 {row.participant_count} 人参与" + (f"，已抽 {row.draw_count} 次" if config["mode"] == "instant" else ""))
    lines.append("奖品：")
    total_weight = sum(p["weight"] for p in config["prizes"])
    for index, prize in enumerate(config["prizes"]):
        label = prize["name"] + (f"（{prize['points']} 积分）" if prize["kind"] == "points" else "")
        count = f" · {prize['quantity']} 份" if prize["kind"] != "none" else ""
        if remaining is not None and prize["kind"] != "none":
            count = f" · 剩余 {remaining[index]}/{prize['quantity']} 份"
        probability = ""
        if config["mode"] == "instant":
            percent = f"{prize['weight'] / total_weight * 100:.6f}".rstrip("0").rstrip(".")
            probability = f" · 概率 {percent}%"
        lines.append(label + count + probability)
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
        label = f"消耗 {row.config['entry_cost']} 积分抽一次" if row.config["mode"] == "instant" else (
            f"消耗 {row.config['entry_cost']} 积分报名" if row.config["entry_cost"] else "免费参与抽奖")
        buttons.append([{"text": label, "callback_data": f"lot:join:{row.id}"}])
    buttons.append([{"text": "我的参与 / 中奖记录", "callback_data": f"lot:mine:{row.id}"}])
    return {"inline_keyboard": buttons}


async def public_result(session, row):
    lines = [row.config["title"], STATES[row.state], f"共 {row.participant_count} 人参与"]
    if row.state == "cancelled":
        if not row.config["entry_cost"] or not row.participant_count:
            return "\n".join(lines)
        lines.append("本场已取消，报名积分将原路退回。")
        pending = await session.scalar(select(LotteryEntry.id).where(
            LotteryEntry.lottery_id == row.id, LotteryEntry.state == "refund_pending").limit(1))
        if pending:
            lines.append("报名积分正在分批退回。余额达到上限的账户，会在余额降低后自动补发。")
    elif row.config["mode"] == "raffle":
        if not row.draw_count:
            lines.append("本场无人报名，未发放奖品。")
        else:
            lines.extend(await winner_lines(session, row))
    else:
        if not any(await remaining_prizes(session, row)):
            lines.append("奖品已全部抽完。")
        lines.append(f"共完成 {row.draw_count} 次即时抽奖。已完成的抽奖保留结果，结束活动不退回已消耗积分。")
    return "\n".join(lines)


async def winner_lines(session, row):
    # Keep a single reliable delivery. Reserve space for the title and result header.
    available = 3800
    lines = []
    query = select(LotteryEntry).where(LotteryEntry.lottery_id == row.id, LotteryEntry.state == "won")
    winners = await session.stream_scalars(query.order_by(LotteryEntry.prize_index, LotteryEntry.id)
                                          .execution_options(yield_per=64))
    try:
        async for entry in winners:
            reward = reward_label(entry.reward_points, entry.fulfilled)
            line = f"{entry.display_name[:30]}（{entry.user_id}）：{entry.prize_label} · {reward}"
            available -= len(line.encode("utf-16-le")) // 2 + 1
            if available < 0:
                break
            lines.append(line)
        else:
            return lines
    finally:
        await winners.close()
    remaining = await remaining_prizes(session, row)
    counts = [prize["quantity"] - left for prize, left in zip(row.config["prizes"], remaining)]
    summary = []
    for prize, count in zip(row.config["prizes"], counts):
        if count:
            amount = f"（{prize['points']} 积分）" if prize["points"] else ""
            summary.append(f"{prize['name']}{amount} · {count} 份")
    return [f"共 {sum(counts)} 人中奖", *summary, "点击下方「我的参与 / 中奖记录」查看个人结果。"]
