import pytest
from sqlalchemy import select

from conftest import drain, message
from purrai.models import Action, Fingerprint, Group, Member, Rule, Violation, Whitelist, now
from purrai.public_policy import published
from purrai.schemas import GroupSettings


def test_spam_defaults_match_public_install():
    cfg = GroupSettings()
    assert (cfg.repeat_window, cfg.repeat_count, cfg.similar_window, cfg.similar_count,
            cfg.burst_window, cfg.burst_count) == (30, 3, 60, 3, 10, 4)
    assert cfg.slow_repeat_enabled
    assert (cfg.slow_repeat_window, cfg.slow_repeat_count, cfg.slow_repeat_min_interval,
            cfg.slow_repeat_min_percent) == (2400, 3, 60, 80)
    public = published()["settings"]
    for key, value in cfg.model_dump().items():
        if key.startswith(("repeat_", "slow_repeat_", "similar_", "burst_")):
            assert public[key] == value


async def test_commands_never_add_spam_evidence_or_dilute_slow_repeat_count(env):
    _, db, tg, service = env
    sent = int(now())
    await service.message(message(1, "青铜铃", date=sent - 1100))
    await service.message(message(2, "青铜铃", date=sent - 550))
    for identifier, text in enumerate(("/help", "/help", "/help", "/lottery", "签到", "積分", "积分排行",
                                       "积分红包 10 2", "@other_bot balance", "/lookup@other_bot"), 3):
        fields = {"entities": [{"offset": 0, "length": len(text), "type": "bot_command"}]} if identifier == 12 else {}
        await service.message(message(identifier, text, date=sent - 2, **fields))
    async with db.sessions() as session:
        assert sorted(await session.scalars(select(Fingerprint.message_id))) == [1, 2]
        assert await session.scalar(select(Violation)) is None
    await service.message(message(13, "青铜铃", date=sent))
    await drain(service)
    assert sorted(kw["message_id"] for op, kw in tg.calls if op == "delete_message") == [1, 2, 13]
    assert sum(op == "restrict_chat_member" for op, _ in tg.calls) == 1


async def test_custom_points_command_changes_are_used_without_reseeding(env, client):
    from test_points_bot import configure

    _, db, _, service = env
    doc = await configure(client)
    aliases = doc["config"]["commands"]
    for number, active in enumerate((["查询风筝甲"], ["查询风筝乙"], []), 1):
        aliases["balance"] = active
        await configure(client, commands=aliases)
        for idx, text in enumerate(("查询风筝甲", "查询风筝乙")):
            mid = number * 10 + idx
            await service.message(message(mid, text, user_id=50 + number))
            async with db.sessions() as session:
                fp = await session.get(Fingerprint, (-1001, 50 + number, mid))
                assert (fp is None) == (text in active)


async def test_command_exclusion_keeps_content_rules_and_ordinary_message_checks(env):
    _, db, tg, service = env
    async with db.transaction() as session:
        session.add(Rule(group_id=-1001, kind="keyword", value="签到"))
    await service.message(message(1, "签到"))
    await drain(service)
    assert [kw["message_id"] for op, kw in tg.calls if op == "delete_message"] == [1]
    for identifier, text in enumerate(("/普通的句子", "积分是什么？", "在群里讨论_余额"), 2):
        await service.message(message(identifier, text))
    await service.message(message(5, "积分", user_id=43, entities=[
        {"type": "text_link", "offset": 0, "length": 2, "url": "https://example.com"}]))
    await service.message(message(6, "积分", user_id=44, forward_origin={"type": "hidden_user"}))
    async with db.sessions() as session:
        assert sorted(await session.scalars(select(Fingerprint.message_id))) == [2, 3, 4, 5, 6]
        assert await session.scalar(select(Action).where(Action.kind == "spam_mute")) is None


@pytest.mark.parametrize("text", ["15.", "雾蓝的风筝"])
async def test_slow_repeats_only_delete_three_matching_messages_and_mute(env, text):
    _, db, tg, service = env
    instant = int(now())
    # The first three messages were 710 and 526 seconds apart.
    for identifier, age in ((1, 2500), (2, 1236), (3, 526)):
        await service.message(message(identifier, text, date=instant - age))
    await service.message(message(4, text, user_id=43, date=instant - 300))
    async with db.sessions() as session:
        assert await session.scalar(select(Violation)) is None
    await service.message(message(5, text, date=instant))
    await drain(service)
    assert sorted(data["message_id"] for op, data in tg.calls if op == "delete_message") == [2, 3, 5]
    assert [data["user_id"] for op, data in tg.calls if op == "restrict_chat_member"] == [42]
    assert not any(op == "ban_chat_member" for op, _ in tg.calls)
    async with db.sessions() as session:
        mute = await session.scalar(select(Action).where(Action.kind == "spam_mute"))
        assert mute.state == "succeeded" and mute.payload["slow_repeat"]["ids"] == [5, 3, 2]


@pytest.mark.parametrize("case", ["short_gap", "chat", "expired", "album", "disabled", "whitelist", "admin"])
async def test_slow_repeat_false_positives(env, client, case):
    _, db, tg, service = env
    if case == "disabled":
        response = await client.patch("/api/groups/-1001/settings", json={"settings": {"slow_repeat_enabled": False}})
        assert response.status_code == 200
    elif case == "whitelist":
        async with db.transaction() as session:
            session.add(Whitelist(group_id=-1001, user_id=42, moderation=True))
    elif case == "admin":
        tg.members[(-1001, 42)] = {"status": "administrator"}
    instant = int(now())
    ages = {"short_gap": (550, 500, 0), "expired": (2450, 500, 0)}.get(case, (1000, 500, 0))
    for identifier, age in enumerate(ages, 1):
        if case == "chat" and identifier == 2:
            await service.message(message(8, "明天几点碰面", date=instant - 750))
        extra = {"media_group_id": "one"} if case == "album" and identifier < 3 else {}
        await service.message(message(identifier, "收到", date=instant - age, **extra))
    await drain(service)
    assert not any(op in ("delete_message", "restrict_chat_member") for op, _ in tg.calls)
    async with db.sessions() as session:
        assert await session.scalar(select(Violation)) is None


@pytest.mark.parametrize("change", ["earlier_edit", "command_edit", "settings", "none"])
async def test_slow_repeat_uses_saved_ratio_and_rechecks_all_evidence(env, client, change):
    _, db, tg, service = env
    response = await client.patch("/api/groups/-1001/settings", json={"settings": {
        "slow_repeat_min_percent": 75, "repeat_enabled": False, "slow_repeat_window": 1800}})
    assert response.status_code == 200
    instant = int(now())
    for identifier, age in enumerate((1200, 900, 600, 0), 1):
        await service.message(message(identifier, "蓝鲸" if identifier != 2 else "晚安", date=instant - age))
    async with db.sessions() as session:
        assert await session.scalar(select(Action).where(Action.kind == "spam_mute")) is not None
    if change == "earlier_edit":
        await service.message(message(1, "纠正后的内容", date=instant - 1200, edit_date=instant), edited=True)
    elif change == "command_edit":
        await service.message(message(1, "签到", date=instant - 1200, edit_date=instant), edited=True)
        async with db.sessions() as session:
            assert await session.get(Fingerprint, (-1001, 42, 1)) is None
    elif change == "settings":
        response = await client.patch("/api/groups/-1001/settings", json={"settings": {"slow_repeat_min_percent": 80}})
        assert response.status_code == 200
    await drain(service)
    assert sorted(data["message_id"] for op, data in tg.calls if op == "delete_message") == (
        [1, 3, 4] if change == "none" else [])
    assert sum(op == "restrict_chat_member" for op, _ in tg.calls) == (1 if change == "none" else 0)


async def test_slow_repeat_settings_validate_inherited_window_and_local_spacing(client):
    response = await client.patch("/api/groups/-1001/settings", json={"settings": {"slow_repeat_min_interval": 700}})
    assert response.status_code == 200
    result = await client.patch("/api/settings/defaults", json={
        "settings": {"slow_repeat_window": 1200}, "request_id": "invalid-slow-window"})
    assert result.status_code == 422
    result = await client.patch("/api/settings/defaults", json={
        "settings": {"slow_repeat_window": 2100, "slow_repeat_count": 4}, "request_id": "valid-slow-window"})
    assert result.status_code == 200
    group = (await client.get("/api/groups/-1001/settings/inheritance")).json()
    assert group["settings"]["slow_repeat_min_interval"] == 700
    assert group["settings"]["slow_repeat_window"] == 2100 and group["settings"]["slow_repeat_count"] == 4


async def test_four_different_messages_in_ten_seconds_trigger_burst(env):
    _, db, tg, service = env
    instant = int(now())
    for identifier, body in enumerate(("一", "二", "三", "四"), 1):
        await service.message(message(identifier, body, date=instant - (4 - identifier)))
        if identifier < 4:
            async with db.sessions() as session:
                assert await session.scalar(select(Violation)) is None
    await drain(service)
    assert [kw["message_id"] for op, kw in tg.calls if op == "delete_message"] == [4]
    assert sum(op == "restrict_chat_member" for op, _ in tg.calls) == 1


async def test_configured_hour_window_catches_ten_to_thirty_minute_repeats(env, client):
    import json
    from pathlib import Path

    settings = json.loads((Path(__file__).resolve().parents[1] / "tests/fixtures/slow_spam_policy.json").read_text(encoding="utf-8"))["group_settings"]
    response = await client.patch("/api/groups/-1001/settings", json={"settings": settings})
    assert response.status_code == 200, response.text
    _, db, tg, service = env
    instant = now()
    # Old copies outside the configured window must not count or get removed.
    for identifier, age in ((10, 3700), (11, 1800), (12, 600), (13, 0)):
        await service.message({**message(identifier, "会网购的来"), "date": int(instant - age)})
        if identifier < 13:
            async with db.sessions() as session:
                assert await session.scalar(select(Action).where(Action.kind == "spam_mute")) is None
    await drain(service)
    assert sorted(data["message_id"] for method, data in tg.calls if method == "delete_message") == [11, 12, 13]
    assert sum(method == "restrict_chat_member" for method, _ in tg.calls) == 1
    assert not any(method == "ban_chat_member" for method, _ in tg.calls)


@pytest.mark.parametrize("text", ["在线", "今天这句话被同一个人连续发送。"])
async def test_repeated_word_or_sentence_deletes_copies_and_mutes_thirty_minutes(env, text):
    _, db, tg, service = env
    async with db.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "repeat_count": 3, "similar_enabled": False, "burst_enabled": False}
    for identifier in (1, 2, 3):
        await service.message(message(identifier, text))
    started = now()
    await drain(service)
    assert sorted(kw["message_id"] for method, kw in tg.calls if method == "delete_message") == [1, 2, 3]
    restrictions = [kw for method, kw in tg.calls if method == "restrict_chat_member"]
    assert len(restrictions) == 1
    assert started + 1795 <= restrictions[0]["until_date"] <= now() + 1801
    assert not any(method == "ban_chat_member" for method, _ in tg.calls)
    async with db.sessions() as session:
        assert not (await session.scalar(select(Violation))).warning_active
        assert (await session.scalar(select(Action).where(Action.kind == "spam_mute"))).state == "succeeded"


@pytest.mark.parametrize("exemption", ["administrator", "whitelist", "disabled"])
async def test_spam_penalty_respects_existing_exemptions(env, exemption):
    _, db, tg, service = env
    async with db.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "repeat_count": 3, "similar_enabled": False, "burst_enabled": False}
        if exemption == "whitelist":
            session.add(Whitelist(group_id=-1001, user_id=42, moderation=True))
        if exemption == "disabled":
            group.enabled = False
    if exemption == "administrator":
        tg.members[(-1001, 42)] = {"status": "administrator"}
    for identifier in (1, 2, 3):
        await service.message(message(identifier, "在线"))
    await drain(service)
    assert not any(method in ("delete_message", "restrict_chat_member", "ban_chat_member") for method, _ in tg.calls)


async def test_disabling_spam_rule_cancels_queued_penalty_and_deletions(env):
    _, db, tg, service = env
    async with db.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "repeat_count": 3, "similar_enabled": False, "burst_enabled": False}
    for identifier in (1, 2, 3):
        await service.message(message(identifier, "在线"))
    async with db.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "repeat_enabled": False}
    await drain(service)
    assert not any(method in ("delete_message", "restrict_chat_member", "ban_chat_member") for method, _ in tg.calls)


async def test_spam_does_not_overwrite_manual_restriction(env):
    _, db, tg, service = env
    async with db.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "repeat_count": 3, "similar_enabled": False, "burst_enabled": False}
    for identifier in (1, 2, 3):
        await service.message(message(identifier, "在线"))
    tg.members[(-1001, 42)] = {"status": "restricted", "is_member": True, "until_date": int(now() + 3600),
                                "can_send_messages": False}
    await drain(service)
    assert not any(method in ("restrict_chat_member", "ban_chat_member") for method, _ in tg.calls)


@pytest.mark.parametrize("duration", [0, 7200, 600, 1820])
async def test_spam_adds_mute_and_restores_only_its_own_restriction(env, monkeypatch, duration):
    from purrai import actions, restriction_actions
    _, db, tg, service = env
    instant = [now()]
    monkeypatch.setattr(actions, "now", lambda: instant[0])
    monkeypatch.setattr(restriction_actions, "now", lambda: instant[0])
    async with db.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "repeat_count": 3, "similar_enabled": False, "burst_enabled": False}
    for identifier in (1, 2, 3):
        await service.message(message(identifier, "普通重复消息"))
    instant[0] = now() + 1
    prior_until = int(instant[0] + duration) if duration else 0
    tg.members[(-1001, 42)] = {"status": "restricted", "is_member": True, "until_date": prior_until,
                              **tg.defaults, "can_invite_users": False}
    async with db.transaction() as session:
        (await session.get(Member, (-1001, 42))).restriction_conflict = True
    await drain(service)
    assert not tg.members[(-1001, 42)]["can_send_messages"]
    assert not tg.members[(-1001, 42)]["can_invite_users"]
    async with db.sessions() as session:
        restore = await session.scalar(select(Action).where(Action.kind == "unmute"))
        if duration == 600:
            assert restore.payload["expire_previous"]
            assert tg.members[(-1001, 42)]["until_date"] == int(instant[0] + 1800)
        else:
            assert restore is not None and restore.available_at == int(instant[0] + 1800)
            assert tg.members[(-1001, 42)]["until_date"] == prior_until
    # A future restore must not hold up newer work for the same member.
    from purrai.action_queue import enqueue
    async with db.transaction() as session:
        following = await enqueue(session, "unban", "later-task", -1001, 42, {"request_cooldown": True})
    await drain(service)
    async with db.sessions() as session:
        assert (await session.get(Action, following.id)).state == "succeeded"
    instant[0] += (601 if duration == 600 else 1801)
    if duration == 1820:
        await drain(service)
        assert not tg.members[(-1001, 42)]["can_send_messages"]
        instant[0] = prior_until + 1
        await drain(service)
        assert tg.members[(-1001, 42)]["can_send_messages"]
        assert tg.members[(-1001, 42)]["can_invite_users"]
        assert tg.members[(-1001, 42)]["until_date"] == 0
        return
    tg.fail["restrict_chat_member"] = 1
    await drain(service)
    assert not tg.members[(-1001, 42)]["can_send_messages"]
    instant[0] += 10
    await drain(service)
    assert tg.members[(-1001, 42)]["can_send_messages"] is (duration != 600)
    assert tg.members[(-1001, 42)]["can_invite_users"] is (duration == 600)
    if duration == 600:
        return  # PurrAI's remaining mute ends by Telegram's native expiry.
    assert tg.members[(-1001, 42)]["until_date"] == prior_until
    async with db.sessions() as session:
        assert (await session.get(Member, (-1001, 42))).owned_restriction is None


@pytest.mark.parametrize("replacement", ["administrator", "permanent_penalty", "before_send_failure", "lost_receipt"])
async def test_scheduled_restore_checks_ownership_and_recovers_delivery(env, monkeypatch, replacement):
    from purrai.action_queue import enqueue
    from purrai import actions, restriction_actions
    _, db, tg, service = env
    async with db.transaction() as session:
        session.add(Member(group_id=-1001, user_id=42))
        await enqueue(session, "manual_mute", "partial-overlay", -1001, 42, {"duration_seconds": 1800})
    tg.members[(-1001, 42)] = {"status": "restricted", "is_member": True, "until_date": 0,
                              **tg.defaults, "can_invite_users": False}
    if replacement == "before_send_failure":
        tg.fail["restrict_chat_member"] = 1
        await drain(service)
        async with db.transaction() as session:
            (await session.scalar(select(Action).where(Action.kind == "manual_mute"))).available_at = 0
    await drain(service)
    assert not tg.members[(-1001, 42)]["can_send_messages"]
    async with db.transaction() as session:
        restore = await session.scalar(select(Action).where(Action.kind == "unmute"))
        instant = [restore.available_at + 1]
        if replacement == "permanent_penalty":
            member = await session.get(Member, (-1001, 42))
            member.owned_restriction = {**member.owned_restriction, "kind": "ai_ad", "source_action": "new-penalty"}
        elif replacement == "administrator":
            (await session.get(Member, (-1001, 42))).restriction_conflict = True
            tg.members[(-1001, 42)]["can_pin_messages"] = False
    monkeypatch.setattr(actions, "now", lambda: instant[0])
    monkeypatch.setattr(restriction_actions, "now", lambda: instant[0])
    sent = len([1 for method, _ in tg.calls if method == "restrict_chat_member"])
    if replacement == "lost_receipt":
        original = tg.call
        failed = False
        async def lose_once(method, **kwargs):
            nonlocal failed
            result = await original(method, **kwargs)
            if method == "restrict_chat_member" and not failed:
                failed = True
                raise ConnectionError("response lost after acceptance")
            return result
        monkeypatch.setattr(tg, "call", lose_once)
    await drain(service)
    instant[0] += 10
    await drain(service)
    if replacement in ("administrator", "permanent_penalty"):
        assert len([1 for method, _ in tg.calls if method == "restrict_chat_member"]) == sent
        assert not tg.members[(-1001, 42)]["can_send_messages"]
    else:
        assert tg.members[(-1001, 42)]["can_send_messages"]
        assert not tg.members[(-1001, 42)]["can_invite_users"]
        assert len([1 for method, _ in tg.calls if method == "restrict_chat_member"]) == sent + 1
