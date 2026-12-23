"""Lottery configuration, money movements, draws, reuse and recovery."""
import asyncio

import pytest
from sqlalchemy import func, select

from conftest import drain, message
from purrai import lottery
from purrai.db import Database
from purrai.errors import ManagementError
from purrai.lottery import cycle, participate
from purrai.lottery_bot import LotteryBot
from purrai.lottery_messages import entry_summary, public_rules
from purrai.management import Management
from purrai.models import Lottery, LotteryEntry, PointsAccount, PointsEntry, now
from purrai.points_rewards import credit, user_account
from purrai.points_schemas import MAX_POINTS

BASE = "/api/groups/-1001/lotteries"
USER = {"id": 42, "first_name": "群友甲", "is_bot": False}


async def enable_points(client):
    path = "/api/groups/-1001/points/settings"
    doc = (await client.get(path)).json()
    doc["config"]["enabled"] = True
    result = await client.put(path, json=doc, headers={"Idempotency-Key": "lottery-enable-points"})
    assert result.status_code == 200, result.text


async def seed(db, user=42, balance=1000):
    async with db.transaction() as session:
        account = await user_account(session, -1001, {"id": user, "first_name": f"群友{user}"})
        account.balance = balance


async def balance(db, user=42):
    async with db.sessions() as session:
        return await session.scalar(select(PointsAccount.balance).where(
            PointsAccount.group_id == -1001, PointsAccount.user_id == user))


async def create(client, key="create-lottery", **changes):
    config = {"title": "群庆抽奖", "prizes": [{"name": "会员月卡", "kind": "manual", "quantity": 1}], **changes}
    response = await client.post(BASE, json={"config": config}, headers={"Idempotency-Key": key})
    assert response.status_code == 200, response.text
    return response.json()


async def operate(client, row, operation, key=None, status=200, **changes):
    response = await client.post(f"{BASE}/{row['id']}/operate",
        json={"operation": operation, "version": row["version"], **changes},
        headers={"Idempotency-Key": key or f"{operation}:{row['id']}:{row['version']}"})
    assert response.status_code == status, response.text
    return response.json()


async def join(db, row, user=42, key=None):
    async with db.transaction() as session:
        entry = await participate(session, await session.get(Lottery, row["id"]),
            {"id": user, "first_name": f"群友{user}"}, key or f"join:{user}")
        await session.flush()
        return {"id": entry.id, "state": entry.state, "prize_index": entry.prize_index, "fulfilled": entry.fulfilled}


async def test_free_raffle_unique_members_and_manual_prize_delivery(client, env):
    _, db, tg, service = env
    row = await operate(client, await create(client), "publish")
    assert row["state"] == "open"
    a, repeated = await join(db, row), await join(db, row, key="another-click")
    assert a["id"] == repeated["id"]
    await join(db, row, user=43)
    await operate(client, row, "draw", status=409, expected_participants=1)
    row = await operate(client, row, "draw", expected_participants=2)
    assert row["state"] == "drawn" and row["participant_count"] == 2
    detail = (await client.get(f"{BASE}/{row['id']}")).json()
    winners = [entry for entry in detail["entries"] if entry["state"] == "won"]
    assert len(winners) == 1 and not winners[0]["fulfilled"]
    fulfilled = await operate(client, row, "fulfill", entry_id=winners[0]["id"])
    await operate(client, fulfilled, "fulfill", entry_id=winners[0]["id"], status=409)
    await drain(service)
    results = [data["text"] for method, data in tg.calls if method == "send_message"]
    assert len(results) == 1 and "已开奖" in results[0]
    assert "已发放" in results[0] and "联系" not in results[0]
    assert f'tg://user?id={winners[0]["user_id"]}' in results[0]
    async with db.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(PointsEntry)) == 0


async def test_paid_join_needs_only_entry_cost_and_cancel_refunds_once(client, env):
    _, db, tg, service = env
    await enable_points(client)
    await seed(db, balance=100)
    row = await operate(client, await create(client, entry_cost=100, min_balance=500), "publish")
    await asyncio.gather(join(db, row, key="click-one"), join(db, row, key="click-two"))
    assert await balance(db) == 0
    cancelled = await operate(client, row, "cancel", key="cancel-one")
    assert await balance(db) == 100
    assert await operate(client, row, "cancel", key="cancel-one") == cancelled
    async with db.transaction() as session:
        await cycle(session)
        assert await session.scalar(select(func.count()).select_from(PointsEntry)) == 2
    assert await balance(db) == 100
    await drain(service)
    result, = [data["text"] for method, data in tg.calls if method == "send_message"]
    assert "已取消" in result and "退" not in result


async def test_refund_uses_original_receipt_after_unbinding(client, env):
    _, db, _, _ = env
    await enable_points(client)
    await seed(db, balance=500)
    row = await operate(client, await create(client, entry_cost=100), "publish")
    await join(db, row)
    async with db.sessions() as session:
        account = await session.scalar(select(PointsAccount))
    response = await client.put(f"/api/groups/-1001/points/{account.id}/identity",
        json={"user_id": None, "display_name": "原账户", "reason": "修正绑定", "version": account.version},
        headers={"Idempotency-Key": "lottery-unbind-user"})
    assert response.status_code == 200
    await operate(client, row, "cancel")
    async with db.sessions() as session:
        assert (await session.scalars(select(PointsAccount.id))).all() == [account.id]
        assert (await session.get(PointsAccount, account.id)).balance == 500
        assert await session.scalar(select(PointsEntry.account_id).where(PointsEntry.kind == "lottery_refund")) == account.id


@pytest.mark.parametrize("operation,kind,expected", [("cancel", "refund", 1000), ("draw", "prize", 958)])
async def test_unrelated_ledger_key_cannot_swallow_settlement(client, env, operation, kind, expected):
    _, db, _, _ = env
    await enable_points(client)
    await seed(db)
    row = await operate(client, await create(client, entry_cost=100,
        prizes=[{"kind": "points", "name": "幸运积分", "points": 58}]), "publish")
    entry = await join(db, row)
    key = f"lottery-{kind}:{entry['id']}"
    async with db.transaction() as session:
        other = await user_account(session, -1001, {"id": 77, "first_name": "其他账户"})
        await credit(session, other, 3, key, "adjustment", "历史手工操作")
        account_id, version = other.id, other.version
    blocked = await client.post(f"/api/groups/-1001/points/{account_id}/adjust",
        json={"delta": 1, "reason": "手工操作", "version": version}, headers={"Idempotency-Key": key + "-new"})
    assert blocked.status_code == 409
    result = await operate(client, row, operation)
    assert await operate(client, row, operation) == result
    async with db.transaction() as session:
        assert await cycle(session) == 0
        assert await session.scalar(select(func.count()).select_from(PointsEntry).where(
            PointsEntry.kind == f"lottery_{kind}")) == 1
    assert await balance(db, 77) == 3 and await balance(db) == expected


async def test_insufficient_balance_for_entry_fee_never_charges(client, env):
    _, db, _, _ = env
    await enable_points(client)
    await seed(db, balance=90)
    row = await operate(client, await create(client, entry_cost=100, min_balance=500), "publish")
    with pytest.raises(ManagementError, match="参与需要 100"):
        await join(db, row)
    assert await balance(db) == 90
    assert not (await client.get(f"{BASE}/{row['id']}")).json()["entries"]


async def test_legacy_requirements_do_not_block_free_entry_or_survive_reuse(client, env):
    _, db, _, _ = env
    retired = dict(min_balance=500, min_active_days=3, active_window_days=7, min_participants=10)
    draft = await create(client, **retired)
    assert retired.keys().isdisjoint(draft["config"])
    row = await operate(client, draft, "publish")
    async with db.transaction() as session:
        stored = await session.get(Lottery, row["id"])
        stored.config = {**stored.config, **retired}
        rules = public_rules(stored)
        assert "成团" not in rules and "余额" not in rules and "聊天积分" not in rules
    await join(db, row)
    drawn = await operate(client, row, "draw")
    assert drawn["state"] == "drawn" and drawn["draw_count"] == 1
    assert retired.keys().isdisjoint((await operate(client, drawn, "copy"))["config"])
    assert await balance(db) is None


async def test_target_count_draws_once_and_awards_points_atomically(client, env):
    _, db, tg, service = env
    await enable_points(client)
    for user in (42, 43, 44):
        await seed(db, user=user, balance=1000)
    row = await operate(client, await create(client, entry_cost=100, draw_mode="participants", participant_target=3,
        prizes=[{"name": "贡献奖励", "kind": "points", "points": 200, "quantity": 2}]), "publish")
    receipts = await asyncio.gather(*(join(db, row, user=user) for user in (42, 43, 44)))
    detail = (await client.get(f"{BASE}/{row['id']}")).json()
    assert detail["state"] == "drawn" and detail["draw_count"] == 3
    assert len([entry for entry in detail["entries"] if entry["state"] == "won"]) == 2
    last = next(entry for entry in detail["entries"] if entry["id"] == receipts[-1]["id"])
    assert (receipts[-1]["state"], receipts[-1]["fulfilled"]) == (last["state"], last["fulfilled"])
    assert sum([await balance(db, user) for user in (42, 43, 44)]) == 3100
    await operate(client, detail, "draw", status=409)
    await drain(service)
    result, = [data["text"] for method, data in tg.calls if method == "send_message"]
    assert "已开奖" in result and result.count("贡献奖励") == 1 and result.count("tg://user?id=") == 2
    assert "200 积分已入账" in result and "报名成功" not in result
    names = [line for line in result.splitlines() if line.startswith('<a href="tg://user?id=')]
    assert len(names) == 2 and all(line.count("</a>") == 1 for line in names)


@pytest.mark.parametrize("participants", [0, 1, 2])
async def test_timed_raffle_draws_once_after_restart_even_if_underfilled(client, env, monkeypatch, participants):
    _, db, _, _ = env
    await enable_points(client)
    deadline = now() + 60
    prizes = [{"name": "月卡"}, {"name": "积分奖", "kind": "points", "points": 30, "quantity": 24}]
    row = await operate(client, await create(client, entry_cost=100, draw_mode="time", ends_at=deadline,
                                            min_participants=10, prizes=prizes), "publish")
    for user in range(42, 42 + participants):
        await seed(db, user=user)
        await join(db, row, user=user)
    async with db.transaction() as session:
        stored = await session.get(Lottery, row["id"])
        stored.config = {**stored.config, "min_participants": 10}
        await cycle(session)
        assert stored.state == "open"
    monkeypatch.setattr(lottery, "now", lambda: deadline)
    assert (await client.get(f"{BASE}/{row['id']}")).json()["state"] == "settling"
    await operate(client, row, "cancel", status=409)
    await operate(client, row, "draw", status=409)
    with pytest.raises(ManagementError, match="时间已结束"):
        await join(db, row, user=99)
    reopened = Database(db.url)
    try:
        async with reopened.transaction() as session:
            await cycle(session)
        async with reopened.transaction() as session:
            await cycle(session)
    finally:
        await reopened.close()
    detail = (await client.get(f"{BASE}/{row['id']}")).json()
    assert detail["state"] == "drawn" and detail["draw_count"] == participants
    assert detail["remaining"] == [max(0, 1 - participants), 24 - max(0, participants - 1)]
    assert len(detail["entries"]) == participants
    for entry in detail["entries"]:
        assert entry["state"] == "won"
        assert await balance(db, entry["user_id"]) == 900 + entry["reward_points"]
    assert (await client.get(BASE)).json()["total"] == 1


async def test_large_draw_all_winners_recorded_points_settled_once_and_result_fits(client, env):
    _, db, tg, service = env
    await enable_points(client)
    prizes = [{"name": "群友积分奖励" * 8, "kind": "points", "points": 30, "quantity": 101},
              {"name": "月卡", "quantity": 501}]
    row = await operate(client, await create(client, prizes=prizes), "publish")
    await drain(service)
    async with db.transaction() as session:
        stored = await session.get(Lottery, row["id"])
        stored.participant_count = 605
        rules = public_rules(stored)
        assert "× 101 份" in rules and "× 501 份" in rules and "中奖名额" not in rules
        await session.execute(LotteryEntry.__table__.insert(), [
            dict(lottery_id=row["id"], group_id=-1001, user_id=i, display_name=f"群友{i}", request_id=str(i),
                 day="2026-12-13", fee=0) for i in range(1, 606)])
    drawn = await operate(client, row, "draw")
    assert drawn["state"] == "drawn"
    async with db.transaction() as session:
        winners = select(LotteryEntry).where(LotteryEntry.lottery_id == row["id"], LotteryEntry.state == "won")
        assert len({entry.user_id for entry in await session.scalars(winners)}) == 602
        assert await session.scalar(select(func.count()).select_from(PointsEntry)) == 100
        assert await cycle(session) == 1
        assert await cycle(session) == 0
        assert await session.scalar(select(func.sum(PointsAccount.balance))) == 101 * 30
    await drain(service)
    result = [data for method, data in tg.calls if method == "send_message"][-1]
    text = result["text"]
    assert "共 602 人中奖" in text and "月卡 · 501 份" in text
    assert "完整名单请向群管理员查询" in text and "下方按钮" not in text and result["reply_markup"] is None
    assert len(text.encode("utf-16-le")) <= 4096 * 2


async def test_instant_stock_daily_limit_idempotency_and_end(client, env, monkeypatch):
    _, db, _, _ = env
    await enable_points(client)
    await seed(db)
    row = await operate(client, await create(client, mode="instant", entry_cost=50, daily_limit=2,
        prizes=[{"name": "积分奖", "kind": "points", "points": 100, "quantity": 1, "weight": 1},
                {"name": "礼品", "kind": "manual", "quantity": 1, "weight": 1},
                {"name": "未中奖", "kind": "none", "quantity": 0, "weight": 8}]), "publish")
    monkeypatch.setattr(lottery.secrets, "randbelow", lambda _: 0)
    first = await join(db, row, key="instant-first")
    assert first["state"] == "won" and first["fulfilled"]
    assert await join(db, row, key="instant-first") == first
    assert await balance(db) == 1050
    assert (await join(db, row, key="instant-second"))["state"] == "lost"  # depleted slot retains its probability
    assert await balance(db) == 1000
    with pytest.raises(ManagementError, match="达到每日"):
        await join(db, row, key="instant-third")
    current = now()
    monkeypatch.setattr(lottery, "now", lambda: current + 86400)
    monkeypatch.setattr(lottery.secrets, "randbelow", lambda _: 1)
    assert (await join(db, row, key="instant-next-day"))["state"] == "won"
    with pytest.raises(ManagementError, match="奖品已全部抽完"):
        await join(db, row, key="instant-out-of-stock")
    assert await balance(db) == 950
    closed = (await client.get(f"{BASE}/{row['id']}")).json()
    assert closed["state"] == "closed"
    assert closed["draw_count"] == 3 and closed["participant_count"] == 1
    assert await balance(db) == 950


async def test_instant_concurrent_last_prize_not_overdrawn(client, env, monkeypatch):
    _, db, _, _ = env
    await enable_points(client)
    for user in (42, 43):
        await seed(db, user=user)
    row = await operate(client, await create(client, mode="instant", entry_cost=50,
        prizes=[{"name": "最后一份", "kind": "points", "points": 100, "quantity": 1}]), "publish")
    monkeypatch.setattr(lottery.secrets, "randbelow", lambda _: 0)
    results = await asyncio.gather(join(db, row, user=42), join(db, row, user=43), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum([await balance(db, user) for user in (42, 43)]) == 2050


async def test_timed_instant_ends_without_refunding_completed_draws(client, env, monkeypatch):
    _, db, _, _ = env
    await enable_points(client)
    await seed(db)
    deadline = now() + 60
    row = await operate(client, await create(client, mode="instant", entry_cost=50, draw_mode="time", ends_at=deadline,
        prizes=[{"name": "月卡", "quantity": 2}]), "publish")
    await join(db, row)
    monkeypatch.setattr(lottery, "now", lambda: deadline + 1)
    async with db.transaction() as session:
        await cycle(session)
    assert (await client.get(f"{BASE}/{row['id']}")).json()["state"] == "closed"
    assert await balance(db) == 950


async def test_copy_history_preserves_config_but_resets_people_results_stock_and_time(client, env):
    _, db, _, _ = env
    row = await operate(client, await create(client, draw_mode="time", ends_at=now() + 600), "publish")
    await join(db, row)
    row = await operate(client, row, "draw")
    copied = await operate(client, row, "copy", key="copy-past-draw")
    assert copied == await operate(client, row, "copy", key="copy-past-draw")
    assert copied["id"] != row["id"] and copied["state"] == "draft"
    assert copied["config"] == {**row["config"], "ends_at": 0}
    assert copied["participant_count"] == copied["draw_count"] == 0 and copied["message_id"] is None
    detail = (await client.get(f"{BASE}/{copied['id']}")).json()
    assert detail["entries"] == [] and detail["remaining"] == [1]
    await operate(client, copied, "publish", status=422)
    copied["config"]["ends_at"] = now() + 1200
    response = await client.put(f"{BASE}/{copied['id']}", json={"config": copied["config"], "version": copied["version"]},
                                headers={"Idempotency-Key": "schedule-copied-draw"})
    assert response.status_code == 200, response.text
    published = await operate(client, response.json(), "publish")
    await join(db, published)
    assert (await client.get(f"{BASE}/{row['id']}")).json()["state"] == "drawn"


async def test_published_config_immutable_and_stale_or_conflicting_requests_rejected(client, env):
    draft = await create(client)
    assert await create(client) == draft
    row = await operate(client, draft, "publish")
    response = await client.put(f"{BASE}/{row['id']}", json={"config": {**row["config"], "entry_cost": 500}, "version": row["version"]},
                                headers={"Idempotency-Key": "change-published"})
    assert response.status_code == 409
    await operate(client, draft, "cancel", status=409)
    await operate(client, draft, "cancel", key=f"publish:{draft['id']}:{draft['version']}", status=409)
    assert (await client.get(f"{BASE}/{row['id']}")).json()["config"]["entry_cost"] == 0


async def test_refund_and_points_reward_pending_at_balance_cap_recover_once(client, env):
    _, db, _, _ = env
    await enable_points(client)
    await seed(db, balance=MAX_POINTS)
    row = await operate(client, await create(client, entry_cost=100), "publish")
    await join(db, row)
    await seed(db, balance=MAX_POINTS)
    await operate(client, row, "cancel")
    detail = (await client.get(f"{BASE}/{row['id']}")).json()
    assert detail["entries"][0]["state"] == "refund_pending"
    await seed(db, balance=100)
    async with db.transaction() as session:
        await cycle(session)
        await cycle(session)
    assert await balance(db) == 200
    reward = await operate(client, await create(client, key="reward-cap", prizes=[
        {"name": "积分", "kind": "points", "points": 100, "quantity": 1}]), "publish")
    await join(db, reward)
    await seed(db, balance=MAX_POINTS)
    await operate(client, reward, "draw")
    assert not (await client.get(f"{BASE}/{reward['id']}")).json()["entries"][0]["fulfilled"]
    await seed(db, balance=100)
    async with db.transaction() as session:
        await cycle(session)
        await cycle(session)
    assert await balance(db) == 200


async def test_buttons_check_group_membership_and_retry_after_lost_ack(client, env):
    _, db, tg, service = env
    await enable_points(client)
    await seed(db)
    row = await operate(client, await create(client, entry_cost=100), "publish")
    bot = LotteryBot(db, tg)
    query = {"id": "callback-query-first", "from": USER, "message": {"chat": {"id": -1001}}, "data": f"lot:join:{row['id']}"}
    tg.members[(-1001, 42)] = {"status": "left"}
    assert await bot.callback(query)
    assert await balance(db) == 1000
    tg.members[(-1001, 42)] = {"status": "member"}
    tg.fail["answer_callback_query"] = 1
    assert await bot.callback(query)
    assert await balance(db) == 900
    assert await bot.callback(query)
    assert await balance(db) == 900
    assert await bot.callback({**query, "id": "second-tap"})
    assert await bot.callback({**query, "id": "query-other-group", "message": {"chat": {"id": -1002}}})
    assert await balance(db) == 900
    await drain(service)
    card, receipt = [data for method, data in tg.calls if method == "send_message"]
    assert "消耗 100 积分" in card["reply_markup"]["inline_keyboard"][0][0]["text"]
    assert receipt["chat_id"] == -1001 and "群友甲" in receipt["text"] and "已成功报名" in receipt["text"]
    assert "900" not in receipt["text"] and "退" not in receipt["text"]
    answers = [data for method, data in tg.calls if method == "answer_callback_query"]
    assert answers and all(not answer["show_alert"] for answer in answers)
    assert not any(answer["text"] for answer in answers[1:-1])
    await bot.close()


async def test_timed_card_and_history_are_concise_group_messages(client, env):
    from datetime import datetime

    _, db, tg, service = env
    await enable_points(client)
    await seed(db)
    deadline = datetime(2099, 12, 17, tzinfo=lottery.BEIJING).timestamp()
    row = await operate(client, await create(client, title="红包 <抽奖>", draw_mode="time", ends_at=deadline,
        description="欢迎参加\n\nhttps://example.com/?a=1&b=2\n活动 <介绍>", entry_cost=256,
        prizes=[{"name": "红包🧧", "quantity": 10}]), "publish")
    await drain(service)
    card, = [data for method, data in tg.calls if method == "send_message"]
    text = card["text"]
    assert card["parse_mode"] == "HTML" and card["link_preview_options"]["is_disabled"]
    assert text.startswith("🎉 <b>红包 &lt;抽奖&gt;</b>")
    assert text.index("红包🧧") < text.index("2099-12-17 00:00（北京时间）") < text.index("<blockquote expandable>")
    assert "https://example.com/?a=1&amp;b=2" in text and "活动 &lt;介绍&gt;" in text
    assert text.count("10") == 1 and "× 10 份" in text
    assert all(word not in text for word in ("当前", "人参与", "剩余", "名额", "退", "发放", "进行中", "每人限报一次"))
    [join_button], [mine_button] = card["reply_markup"]["inline_keyboard"]
    assert join_button["text"] == "🎟 立即报名 · 消耗 256 积分"
    assert mine_button["text"] == "📋 在群里查我的抽奖记录"
    bot = LotteryBot(db, tg)
    query = {"from": {**USER, "first_name": "甲 <&>"}, "message": {"chat": {"id": -1001},
             "is_topic_message": True, "message_thread_id": 123}}
    try:
        for key, button in (("empty", mine_button), ("signup", join_button), ("records", mine_button)):
            event = {**query, "id": key, "data": button["callback_data"]}
            await bot.callback(event)
            await bot.callback(event)
            await drain(service)
        empty, signup, history = [data for method, data in tg.calls if method == "send_message"][1:]
        assert "还没有参与记录" in empty["text"] and "已成功报名" in signup["text"] and "已报名" in history["text"]
        for reply in (empty, signup, history):
            assert reply["chat_id"] == -1001 and reply["message_thread_id"] == 123
            assert 'href="tg://user?id=42">甲 &lt;&amp;&gt;</a>' in reply["text"]
        assert await balance(db) == 744
        await operate(client, row, "draw")
        await drain(service)
        result = [data for method, data in tg.calls if method == "send_message"][-1]
        assert "🏆" in result["text"] and "甲 &lt;&amp;&gt;" in result["text"] and "红包🧧" in result["text"]
        assert "请联系群管理员领奖" in result["text"] and result["reply_markup"] is None
        edit, = [data for method, data in tg.calls if method == "edit_message_reply_markup"]
        assert edit["reply_markup"] is None
        await bot.callback({**query, "id": "after", "data": mine_button["callback_data"]})
        await drain(service)
        after = [data for method, data in tg.calls if method == "send_message"][-1]
        assert "抽中" in after["text"] and "红包🧧" in after["text"]
        answers = [data for method, data in tg.calls if method == "answer_callback_query"]
        assert len(answers) == 7 and all(not a["show_alert"] and not a["text"] for a in answers)
    finally:
        await bot.close()


async def test_instant_draw_sends_one_result_per_click_to_group(client, env, monkeypatch):
    _, db, tg, service = env
    await enable_points(client)
    await seed(db)
    row = await operate(client, await create(client, mode="instant", entry_cost=50, daily_limit=3,
        prizes=[{"name": "幸运奖", "kind": "points", "points": 30, "quantity": 2},
                {"name": "月卡 & 礼包"}, {"name": "未中奖", "kind": "none", "quantity": 0}]), "publish")
    await drain(service)
    bot = LotteryBot(db, tg)
    try:
        for i in range(3):
            monkeypatch.setattr(lottery.secrets, "randbelow", lambda _: i)
            event = {"from": USER, "message": {"chat": {"id": -1001}}, "id": f"draw-{i}",
                     "data": f"lot:join:{row['id']}"}
            await bot.callback(event)
            await bot.callback(event)
            await drain(service)
        card, points, manual, lost = [data for method, data in tg.calls if method == "send_message"]
        assert "每人每天限 3 次" in card["text"] and "33.333333%" in card["text"]
        assert card["reply_markup"]["inline_keyboard"][0][0]["text"] == "🎲 抽一次 · 消耗 50 积分"
        assert "30 积分已入账" in points["text"] and "中奖啦" in points["text"]
        assert "月卡 &amp; 礼包" in manual["text"] and "联系群管理员" in manual["text"]
        assert "没抽中" in lost["text"]
        assert all(d["chat_id"] == -1001 and "群友甲" in d["text"] for d in (points, manual, lost))
        assert await balance(db) == 880
        assert all(not d["show_alert"] and not d["text"] for m, d in tg.calls if m == "answer_callback_query")
    finally:
        await bot.close()


async def test_result_links_use_verified_current_usernames_and_id_fallback(client, env):
    _, db, tg, service = env
    row = await operate(client, await create(client, prizes=[{"name": "月卡", "quantity": 3}]), "publish")
    for user in (42, 43):
        await join(db, row, user=user)
    tg.members[(-1001, 42)] = {"status": "member", "user": {"id": 42, "username": "current_member"}}
    await operate(client, row, "draw")
    await drain(service)
    result, = [data["text"] for method, data in tg.calls if method == "send_message"]
    names = [line for line in result.splitlines() if line.startswith("<a ")]
    assert len(names) == 2 and all(line.count("</a>") == 1 for line in names)
    assert '<a href="https://t.me/current_member">群友42</a>' in names
    assert '<a href="tg://user?id=43">群友43</a>' in names
    queries = [data["user_id"] for method, data in tg.calls if method == "get_chat_member"]
    assert sorted(queries) == [42, 43]


async def test_official_announcement_and_result_are_both_pinned_without_reposting(client, env, monkeypatch):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import PinChatMessage
    from purrai.models import Action

    _, db, tg, service = env
    row = await operate(client, await create(client), "publish")
    original = tg.call
    reject_pin = True

    async def call(method, **kwargs):
        if method == "pin_chat_message" and reject_pin:
            raise TelegramBadRequest(method=PinChatMessage(**kwargs), message="not enough rights to pin a message")
        return await original(method, **kwargs)

    monkeypatch.setattr(tg, "call", call)
    await drain(service)
    async with db.sessions() as session:
        pin = await session.scalar(select(Action).where(Action.kind == "lottery_notice",
            Action.payload["phase"].as_string() == "pin"))
        assert pin.state == "failed" and pin.payload["delivery"]["state"] == "rejected"
        pin_id = pin.id
    detail = (await client.get(f"{BASE}/{row['id']}")).json()
    assert detail["deliveries"][0]["state"] == "succeeded"
    assert len([data for method, data in tg.calls if method == "send_message"]) == 1
    reject_pin = False
    retry = await client.post(f"/api/actions/{pin_id}/retry", headers={"Idempotency-Key": "lottery-pin-retry"})
    assert retry.status_code == 200, retry.text
    await drain(service)
    async with db.transaction() as session:
        await lottery.notice(session, await session.get(Lottery, row["id"]), "rules", "view")
    await drain(service)
    rules_id = tg.message_id
    assert len([data for method, data in tg.calls if method == "pin_chat_message"]) == 1
    await join(db, row)
    await operate(client, row, "draw")
    await drain(service)
    await drain(service)
    messages = [data for method, data in tg.calls if method == "send_message"]
    pins = [data for method, data in tg.calls if method == "pin_chat_message"]
    assert len(messages) == 3 and len(pins) == 2
    assert messages[0]["reply_markup"] == messages[1]["reply_markup"]
    [join_button], [mine_button] = messages[0]["reply_markup"]["inline_keyboard"]
    assert join_button["text"] == "🎟 免费报名"
    edits = {data["message_id"]: data["reply_markup"] for method, data in tg.calls
             if method == "edit_message_reply_markup"}
    assert edits == {detail["message_id"]: None, rules_id: {"inline_keyboard": [[mine_button]]}}
    assert "已开奖" in messages[-1]["text"] and messages[-1]["reply_markup"] is None
    assert [p["message_id"] for p in pins] == [detail["message_id"], tg.message_id]
    assert all(p["disable_notification"] and p["chat_id"] == -1001 for p in pins)
    assert not any(method == "unpin_chat_message" for method, _ in tg.calls)


async def test_notice_uncertain_delivery_not_repeated_and_result_survives(client, env):
    _, db, tg, service = env
    row = await operate(client, await create(client), "publish")
    tg.fail["send_message"] = 1
    await drain(service)
    detail = (await client.get(f"{BASE}/{row['id']}")).json()
    assert detail["deliveries"][0]["state"] == "failed" and "未确认" in detail["deliveries"][0]["error"]
    await drain(service)
    assert len([call for call in tg.calls if call[0] == "send_message"]) == 1
    assert not any(method == "pin_chat_message" for method, _ in tg.calls)
    await join(db, row)
    await operate(client, row, "draw")
    await drain(service)
    assert len([call for call in tg.calls if call[0] == "send_message"]) == 2


async def test_draft_cannot_announce_and_instant_must_have_prizes(client, env):
    _, db, tg, service = env
    draft = await create(client)
    cancelled = await operate(client, draft, "cancel")
    await operate(client, cancelled, "announce", status=409)
    config = {"title": "空奖池", "mode": "instant", "entry_cost": 10,
              "prizes": [{"name": "未中奖", "kind": "none", "quantity": 0}]}
    response = await client.post(BASE, json={"config": config}, headers={"Idempotency-Key": "empty-prizes"})
    assert response.status_code == 422
    legacy = await create(client, key="legacy-empty-prizes")
    async with db.transaction() as session:
        (await session.get(Lottery, legacy["id"])).config = lottery.LotteryConfig.model_validate(config).model_dump()
    await operate(client, legacy, "publish", status=422)
    await drain(service)
    assert not any(method == "send_message" for method, _ in tg.calls)


async def test_activity_pages_and_sold_out_buttons(client, env):
    _, db, tg, service = env
    await enable_points(client)
    await seed(db)
    bot = LotteryBot(db, tg)
    try:
        rows = [await operate(client, await create(client, key=f"page-entry-{i}", title=f"抽奖{i}"), "publish")
                for i in range(11)]
        instant = await operate(client, await create(client, key="page-instant", mode="instant", entry_cost=20), "publish")
        await drain(service)
        original = tg.message_id
        await join(db, instant)
        await drain(service)
        edits = [data for method, data in tg.calls if method == "edit_message_reply_markup"]
        assert edits and edits[-1]["message_id"] == original
        assert edits[-1]["reply_markup"] is None
        result = [data for method, data in tg.calls if method == "send_message" and "已结束" in data["text"]]
        assert len(result) == 1 and result[0]["reply_markup"] is None
        assert await bot.observe(message(982, "/lottery", **{"from": USER}))
        await drain(service)
        listing = [data for method, data in tg.calls if method == "send_message"][-1]
        markup = str(listing["reply_markup"])
        assert "lot:page:2" in markup and rows[0]["id"] not in markup and instant["id"] not in markup
        query = {"from": USER, "message": message(tg.message_id, listing["text"])}
        await bot.callback({**query, "id": "second-page", "data": "lot:page:2"})
        await drain(service)
        page = [data for method, data in tg.calls if method == "edit_message_text"][-1]
        assert rows[0]["id"] in str(page) and "lot:page:1" in str(page)
        sent = tg.message_id
        await bot.callback({**query, "id": "expired-rules", "data": f"lot:rules:{instant['id']}"})
        await drain(service)
        assert tg.message_id == sent and await balance(db) == 980
    finally:
        await bot.close()


async def test_notice_status_survives_rules_and_manual_retry(client, env):
    _, db, tg, service = env
    row = await operate(client, await create(client), "publish")
    await operate(client, row, "announce", status=409)
    tg.fail["send_message"] = 1
    await drain(service)
    async with db.transaction() as session:
        stored = await session.get(Lottery, row["id"])
        for i in range(6):
            await lottery.notice(session, stored, "rules", str(i))
    await drain(service)
    detail = (await client.get(f"{BASE}/{row['id']}")).json()
    assert [item["state"] for item in detail["deliveries"]] == ["failed"]
    await operate(client, row, "announce")
    await drain(service)
    detail = (await client.get(f"{BASE}/{row['id']}")).json()
    assert [item["state"] for item in detail["deliveries"]] == ["succeeded"]


async def test_revocation_defers_draw_and_restores_only_unsent_notices(client, env, monkeypatch):
    settings, db, tg, service = env
    admin = Management(db, tg, service, settings)
    await enable_points(client)
    deadline = now() + 90
    prizes = [{"name": "同名奖", "kind": "points", "points": points} for points in (18, 58)]
    row = await operate(client, await create(client, draw_mode="time", ends_at=deadline, prizes=prizes), "publish")
    for user in (42, 43):
        await join(db, row, user=user)
    await admin.group_access(1, -1001, False)
    monkeypatch.setattr(lottery, "now", lambda: deadline)
    async with db.transaction() as session:
        await cycle(session)
        assert (await session.get(Lottery, row["id"])).state == "open"
        assert await session.scalar(select(func.count()).select_from(PointsEntry)) == 0
    await admin.group_access(1, -1001, True)
    async with db.transaction() as session:
        await cycle(session, deadlines_only=True)
        assert (await session.get(Lottery, row["id"])).state == "drawn"
        summaries = [entry_summary(entry) for entry in await session.scalars(select(LotteryEntry))]
        assert all(any(f"{n} 积分已入账" in text for text in summaries) for n in (18, 58))
    await admin.group_access(1, -1001, False)
    await admin.group_access(1, -1001, True)
    await drain(service)
    await admin.group_access(1, -1001, False)
    await admin.group_access(1, -1001, True)
    await drain(service)
    messages = [data["text"] for method, data in tg.calls if method == "send_message"]
    assert len(messages) == 1 and "已开奖" in messages[0]
    assert await balance(db, 42) + await balance(db, 43) == 76


async def test_lottery_list_command_and_rules_button_use_existing_event_routes(client, env):
    from aiogram.types import Message
    from purrai.runtime import Runtime
    from test_bot_admin import deliver
    _, db, tg, service = env
    row = await operate(client, await create(client), "publish")
    runtime = Runtime(db, tg, service)
    try:
        tg.username = "PurrAITestBot"
        assert not await runtime.events.lottery.observe(message(980, "/lottery@OtherBot", **{"from": USER}))
        await runtime.events.message(Message.model_validate(message(981, "/lottery", **{"from": USER})))
        await drain(service)
        assert any(f"lot:rules:{row['id']}" in str(data.get("reply_markup")) for method, data in tg.calls)
        query = {"id": "rules-query", "chat_instance": "lottery-test", "from": dict(USER),
            "message": message(982, "群庆抽奖"), "data": f"lot:rules:{row['id']}"}
        await deliver(runtime, {"callback_query": query})
        await drain(service)
        card = [data for method, data in tg.calls if method == "send_message"][-1]
        assert "每人限报一次" not in card["text"] and "免费报名" in card["reply_markup"]["inline_keyboard"][0][0]["text"]
        query.update(id="join-query", data=f"lot:join:{row['id']}")
        await deliver(runtime, {"callback_query": query})
        await deliver(runtime, {"callback_query": query})
        async with db.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(LotteryEntry)) == 1
    finally:
        await runtime.stop()


async def test_unauthorized_admin_cannot_write(client, env):
    from purrai.models import Session
    _, db, _, _ = env
    async with db.transaction() as session:
        user_session = await session.scalar(select(Session))
        user_session.user_id = 77
    response = await client.post(BASE, json={"config": {"title": "越权", "prizes": [{"name": "奖品"}]}},
                                 headers={"Idempotency-Key": "unauthorized-write"})
    assert response.status_code == 403


async def test_private_bot_create_edit_publish_draw_fulfill_and_reuse(env):
    from purrai.runtime import Runtime
    from test_bot_admin import click, deliver, markup, open_group, private
    _, db, tg, service = env
    runtime = Runtime(db, tg, service)
    try:
        await open_group(runtime, tg)
        await click(runtime, tg, "抽奖管理")
        await click(runtime, tg, "新建免费报名抽奖")
        await deliver(runtime, {"message": private("周末福利")})
        await deliver(runtime, {"message": private("奖品 月卡 30")})
        assert "周末福利" in markup(tg)["text"]
        assert "共 30 个中奖名额" in markup(tg)["text"]
        assert all(label not in str(markup(tg)) for label in ("积分门槛", "活跃条件", "成团人数"))
        await click(runtime, tg, "设置开奖方式")
        await deliver(runtime, {"message": private("定时 2099-10-01 20:00")})
        assert "定时开奖 · 2099-10-01 20:00（北京时间）" in markup(tg)["text"]
        await click(runtime, tg, "修改标题")
        await deliver(runtime, {"message": private("周末福利第二版")})
        await click(runtime, tg, "发布到本群")
        await click(runtime, tg, "确认")
        async with db.sessions() as session:
            stored = await session.scalar(select(Lottery))
            row = {"id": stored.id}
            assert stored.state == "open" and stored.config["title"] == "周末福利第二版"
        await join(db, row)
        await click(runtime, tg, "立即开奖")
        await click(runtime, tg, "确认")
        await click(runtime, tg, "登记已发")
        await click(runtime, tg, "确认")
        await click(runtime, tg, "复用配置")
        async with db.sessions() as session:
            rows = (await session.scalars(select(Lottery))).all()
            assert len(rows) == 2 and {row.state for row in rows} == {"drawn", "draft"}
            assert (await session.scalar(select(LotteryEntry))).fulfilled
    finally:
        await runtime.stop()
