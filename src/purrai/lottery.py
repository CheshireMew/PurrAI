"""Transactional lottery participation, random selection and points settlement."""
import json
import secrets
from datetime import datetime
from itertools import batched, islice
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, select, update
from sqlalchemy.orm import aliased

from purrai.action_queue import enqueue
from purrai.errors import ManagementError
from purrai.lottery_schemas import LotteryConfig
from purrai.models import Group, Lottery, LotteryEntry, PointsAccount, PointsEntry, now, uid
from purrai.points_policy import get_policy
from purrai.points_rewards import credit, user_account
from purrai.points_schemas import MAX_POINTS
from purrai.sender_identity import sender_name

STATES = {"draft": "草稿", "open": "进行中", "drawn": "已开奖", "closed": "已结束", "cancelled": "已取消"}
ENTRY_STATES = {"joined": "已报名", "won": "已中奖", "lost": "未中奖", "refunded": "已退款", "refund_pending": "待退款"}
BEIJING = ZoneInfo("Asia/Shanghai")


def due(row):
    return row.state == "open" and row.config["draw_mode"] == "time" and row.config["ends_at"] <= now()


def deadline_reached():
    return and_(Lottery.config["draw_mode"].as_string() == "time", Lottery.config["ends_at"].as_float() <= now())


def sold_out():
    # Also reconcile instant activities that ran out of stock before auto-close existed.
    prizes = func.json_each(Lottery.config, "$.prizes").table_valued("value")
    total = select(func.sum(func.json_extract(prizes.c.value, "$.quantity"))).correlate(Lottery).scalar_subquery()
    won = select(func.count()).select_from(LotteryEntry).where(
        LotteryEntry.lottery_id == Lottery.id, LotteryEntry.state == "won").correlate(Lottery).scalar_subquery()
    return and_(Lottery.config["mode"].as_string() == "instant", won >= total)


def document(row):
    data = {key: getattr(row, key) for key in ("id", "group_id", "config", "state", "version",
        "participant_count", "draw_count", "message_id", "created_by", "created_at", "opened_at", "finished_at")}
    if due(row):
        data["state"] = "settling"
    return data


def entry_document(row):
    return {key: getattr(row, key) for key in ("id", "user_id", "display_name", "fee", "state",
        "prize_index", "prize_label", "reward_points", "fulfilled", "created_at")}


async def require_row(session, group_id, identifier):
    row = await session.get(Lottery, identifier)
    if row is None or row.group_id != group_id:
        raise ManagementError(404, "抽奖活动不存在")
    return row


async def notice(session, row, phase, key):
    await enqueue(session, "lottery_notice", f"lottery:{row.id}:{phase}:{key}", row.group_id,
                  payload={"lottery_id": row.id, "phase": phase, **({"entry_id": key} if phase == "winner" else {})})


async def points_available(session, group_id, config):
    needs_points = config.entry_cost or any(p.kind == "points" for p in config.prizes)
    if needs_points and not (await get_policy(session, group_id)).enabled:
        raise ManagementError(409, "请先开启本群积分功能，再设置积分消耗或积分奖品")


async def settle(session, entry, account):
    """Keep a pending receipt if an account temporarily has no balance headroom."""
    refund = entry.state == "refund_pending"
    amount = entry.fee if refund else entry.reward_points
    if not refund and (entry.state != "won" or not amount or entry.fulfilled):
        return
    if account is None:
        if refund:
            return
        account = await user_account(session, entry.group_id, {"id": entry.user_id, "first_name": entry.display_name})
    if account.balance + amount > MAX_POINTS:
        return
    await credit(session, account, amount, f"lottery-{'refund' if refund else 'prize'}:{entry.id}",
                 "lottery_refund" if refund else "lottery_prize",
                 "抽奖取消，退回报名积分" if refund else f"抽奖中奖：{entry.prize_label}")
    if refund:
        entry.state = "refunded"
    else:
        entry.fulfilled = True


async def award(session, entry, index, prize, account):
    entry.state, entry.prize_index, entry.prize_label = "won", index, prize.name
    entry.reward_points = prize.points
    await settle(session, entry, account)


async def cancel(session, row, *, settlement_limit=100):
    config = LotteryConfig.model_validate(row.config)
    if due(row):
        raise ManagementError(409, "已到开奖时间，不能取消活动")
    if row.state not in ("draft", "open") or config.mode == "instant" and row.state == "open":
        raise ManagementError(409, "此活动不能取消；即时抽奖发布后请使用结束活动")
    await session.flush()
    await session.execute(update(LotteryEntry).where(LotteryEntry.lottery_id == row.id).values(
        state=case((LotteryEntry.fee > 0, "refund_pending"), else_="refunded"))
        .execution_options(synchronize_session=False))
    for entry in list(session.identity_map.values()):
        if isinstance(entry, LotteryEntry) and entry.lottery_id == row.id:
            entry.state = "refund_pending" if entry.fee else "refunded"
    # Cancellation is immediate; a large refund is durable bounded maintenance,
    # rather than thousands of account mutations holding the only writer.
    if settlement_limit:
        await settle_batch(session, settlement_limit, row.id)
    was_open = row.state == "open"
    row.state, row.finished_at, row.version = "cancelled", now(), row.version + 1
    if was_open:
        await notice(session, row, "result", "cancel")


async def pick_winners(session, eligible, quantity):
    """Sample unique entries in prize order without expanding the prize inventory."""
    count = await session.scalar(select(func.count()).select_from(LotteryEntry).where(*eligible))
    if not count:
        return 0, iter(())
    positions = secrets.SystemRandom().sample(range(1, count + 1), min(count, quantity))
    ranked = select(LotteryEntry.id, func.row_number().over(order_by=LotteryEntry.id).label("position"))
    ranked = ranked.where(*eligible).subquery()
    # One JSON parameter avoids SQLite's bind limit for large draws.
    sampled = func.json_each(json.dumps(positions)).table_valued("value")
    query = select(ranked.c.position, ranked.c.id).where(ranked.c.position.in_(select(sampled.c.value)))
    by_position = dict((await session.execute(query)).all())
    return count, (by_position[position] for position in positions)


async def draw(session, row, *, settlement_limit=100):
    config = LotteryConfig.model_validate(row.config)
    if row.state != "open" or config.mode != "raffle":
        raise ManagementError(409, "只有进行中的报名抽奖可以开奖")
    eligible = (LotteryEntry.lottery_id == row.id, LotteryEntry.state == "joined")
    count, selected = await pick_winners(session, eligible, sum(p.quantity for p in config.prizes))
    await session.execute(update(LotteryEntry).where(*eligible).values(state="lost"))
    for index, prize in enumerate(config.prizes):
        for ids in batched(islice(selected, prize.quantity), 500):
            await session.execute(update(LotteryEntry).where(LotteryEntry.id.in_(ids)).values(
                state="won", prize_index=index, prize_label=prize.name, reward_points=prize.points))
    # All wins are durable together. Maintenance continues large points payouts in batches.
    if settlement_limit and any(p.points for p in config.prizes):
        await settle_batch(session, settlement_limit, row.id)
    row.state, row.finished_at, row.draw_count = "drawn", now(), count
    row.version += 1
    await notice(session, row, "result", "draw")


async def close(session, row):
    if row.state != "open" or row.config["mode"] != "instant":
        raise ManagementError(409, "只有进行中的即时抽奖可以结束")
    row.state, row.finished_at, row.version = "closed", now(), row.version + 1
    await notice(session, row, "result", "close")


async def participate(session, row, user, request_id):
    """Caller holds the database writer lock; no network I/O inside this transaction."""
    previous = await session.scalar(select(LotteryEntry).where(
        LotteryEntry.lottery_id == row.id, LotteryEntry.request_id == request_id))
    if previous:
        if previous.user_id != user["id"]:
            raise ManagementError(409, "参与请求与用户不一致")
        return previous
    config = LotteryConfig.model_validate(row.config)
    if config.mode == "raffle":
        previous = await session.scalar(select(LotteryEntry).where(
            LotteryEntry.lottery_id == row.id, LotteryEntry.user_id == user["id"]))
        if previous:
            return previous
    group = await session.get(Group, row.group_id)
    if not group or not group.approved:
        raise ManagementError(403, "本群未获准使用机器人")
    if row.state == "closed" and config.mode == "instant" and not any(await remaining_prizes(session, row)):
        raise ManagementError(409, "奖品已全部抽完，本次未扣积分")
    if row.state != "open":
        raise ManagementError(409, "活动未开始或已结束")
    if due(row):
        raise ManagementError(409, "报名或抽奖时间已结束，正在结算")
    if user.get("is_bot") or not user.get("id"):
        raise ManagementError(403, "只有群成员本人可以参与")
    await points_available(session, row.group_id, config)
    day = datetime.fromtimestamp(now(), BEIJING).date()
    account = None
    if config.entry_cost:
        account = await session.scalar(select(PointsAccount).where(
            PointsAccount.group_id == row.group_id, PointsAccount.user_id == user["id"]))
        balance = account.balance if account else 0
        if balance < config.entry_cost:
            raise ManagementError(409, f"当前 {balance} 积分，参与需要 {config.entry_cost} 积分")
    existing = await session.scalar(select(func.count()).select_from(LotteryEntry).where(
        LotteryEntry.lottery_id == row.id, LotteryEntry.user_id == user["id"]))
    if config.mode == "instant":
        today = await session.scalar(select(func.count()).select_from(LotteryEntry).where(
            LotteryEntry.lottery_id == row.id, LotteryEntry.user_id == user["id"], LotteryEntry.day == day.isoformat()))
        if today >= config.daily_limit:
            raise ManagementError(409, f"今天已抽 {today} 次，达到每日 {config.daily_limit} 次上限")
        remaining = await remaining_prizes(session, row)
        if not any(left for index, left in enumerate(remaining) if config.prizes[index].kind != "none"):
            raise ManagementError(409, "奖品已全部抽完，本次未扣积分")
    entry = LotteryEntry(id=uid(), lottery_id=row.id, group_id=row.group_id, user_id=user["id"],
        display_name=sender_name(user), request_id=request_id, day=day.isoformat(), fee=config.entry_cost,
        state="joined", reward_points=0, fulfilled=False)
    session.add(entry)
    if config.entry_cost:
        await credit(session, account, -config.entry_cost, f"lottery-fee:{entry.id}", "lottery_fee",
                     f"抽奖{'报名' if config.mode == 'raffle' else '消费'}：{config.title}", user["id"])
    row.participant_count += int(not existing)
    if config.mode == "instant":
        value, index = secrets.randbelow(sum(p.weight for p in config.prizes)), 0
        for index, prize in enumerate(config.prizes):
            if value < prize.weight:
                break
            value -= prize.weight
        entry.state = "lost"
        if prize.kind != "none" and remaining[index] > 0:
            await award(session, entry, index, prize, account)
        row.draw_count += 1
        if entry.state == "won" and prize.kind == "manual":
            await notice(session, row, "winner", entry.id)
        if entry.state == "won" and sum(remaining) == 1:
            await close(session, row)
    await session.flush()
    if config.mode == "raffle" and config.draw_mode == "participants" and row.participant_count >= config.participant_target:
        await draw(session, row)
    return entry


async def remaining_prizes(session, row):
    counts = dict((await session.execute(select(LotteryEntry.prize_index, func.count()).where(
        LotteryEntry.lottery_id == row.id, LotteryEntry.state == "won").group_by(LotteryEntry.prize_index))).all())
    return [max(0, prize["quantity"] - counts.get(index, 0)) for index, prize in enumerate(row.config["prizes"])]


async def settle_batch(session, limit, lottery_id=None):
    refund = LotteryEntry.state == "refund_pending"
    amount = case((refund, LotteryEntry.fee), else_=LotteryEntry.reward_points)
    # Resolve a refund against the debit even when the Telegram binding changed.
    # Only older records without a receipt use an existing matching user account.
    original = aliased(PointsAccount)
    query = select(LotteryEntry, original, PointsAccount).select_from(LotteryEntry).join(
        Group, Group.id == LotteryEntry.group_id
    ).outerjoin(
        PointsEntry, and_(refund, PointsEntry.group_id == LotteryEntry.group_id,
                          PointsEntry.request_id == "lottery-fee:" + LotteryEntry.id)
    ).outerjoin(original, and_(original.id == PointsEntry.account_id, original.group_id == LotteryEntry.group_id,
        PointsEntry.kind == "lottery_fee", PointsEntry.delta == -LotteryEntry.fee)
    ).outerjoin(PointsAccount, and_(PointsEntry.id.is_(None), PointsAccount.group_id == LotteryEntry.group_id,
        PointsAccount.user_id == LotteryEntry.user_id)
    ).where(
        Group.approved.is_(True), ~refund | original.id.is_not(None) | PointsAccount.id.is_not(None),
        refund | ((LotteryEntry.state == "won")
            & (LotteryEntry.reward_points > 0) & LotteryEntry.fulfilled.is_(False)),
        func.coalesce(original.balance, PointsAccount.balance, 0) <= MAX_POINTS - amount,
    )
    if lottery_id is not None:
        query = query.where(LotteryEntry.lottery_id == lottery_id)
    entries = (await session.execute(query.order_by(LotteryEntry.created_at, LotteryEntry.id).limit(limit))).all()
    for entry, debit_account, user in entries:
        await settle(session, entry, debit_account or user)
    return len(entries)


async def cycle(session, limit=100, *, deadlines_only=False):
    condition = deadline_reached()
    if not deadlines_only:
        condition = condition | sold_out()
    query = select(Lottery).join(Group).where(Group.approved.is_(True), Lottery.state == "open",
        condition).order_by(Lottery.created_at, Lottery.id).limit(10)
    rows = (await session.scalars(query)).all()
    for row in rows:
        if row.config["mode"] == "raffle":
            await draw(session, row, settlement_limit=0)
        else:
            await close(session, row)
    if deadlines_only and not rows:
        return 0
    settled = await settle_batch(session, limit)
    return limit if len(rows) == 10 else settled


def outcome(entry):
    if entry.state == "won":
        return f"恭喜抽中：{entry.prize_label}。" + (
            f"奖励 {entry.reward_points} 积分{'已入账' if entry.fulfilled else '待入账，余额已满时请先腾出空间'}。"
            if entry.reward_points else "奖品已发放。" if entry.fulfilled else "请联系群管理员领奖。")
    if entry.state == "lost":
        return "本次未中奖。" + (f"已消耗 {entry.fee} 积分。" if entry.fee else "")
    if entry.state in ("refunded", "refund_pending"):
        return "活动已取消。" + (f"报名积分 {entry.fee} {'已退回' if entry.state == 'refunded' else '待退回，余额达到上限时请先腾出空间'}。" if entry.fee else "")
    return f"报名成功，每人一次机会。{'已扣除 ' + str(entry.fee) + ' 积分，未中奖不退。' if entry.fee else '本次不扣积分。'}"
