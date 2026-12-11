import json

import pytest
from aiogram.types import Message
from sqlalchemy import select

from conftest import drain, message
from purrai import sender_profile
from purrai.advertisement_context import prepare_review
from purrai.chat_model import ChatReply
from purrai.models import Action, AdvertisementReview, ChatTurn, Group, Member, Meta, now
from purrai.policy_work import PolicyExecution
from purrai.rules import ai_keyword_hints
from purrai.shared_policy import effective_rules
from test_advertisement_review import records
from test_combined_chat_review import combined
from test_points_bot import configure, user_message


def channel_profiles(tg, values):
    original = tg.call

    async def call(method, **kwargs):
        result = await original(method, **kwargs)
        if method == "get_chat" and kwargs["chat_id"] in values:
            return {"id": kwargs["chat_id"], "type": "private", **values[kwargs["chat_id"]]}
        return result

    tg.call = call


CHANNEL = {"id": -1009876543210, "type": "channel", "title": "琥珀远航", "username": "ArbitraryProfileChannel"}


async def test_empty_bio_keeps_personal_channel_and_refreshes_old_cache(env):
    _, db, tg, _ = env
    channel_profiles(tg, {42: {"personal_chat": CHANNEL}})
    async with db.transaction() as session:
        session.add(Meta(key="sender_profile:42", value=json.dumps(
            {"user_id": 42, "bio": "", "status": "empty", "checked_at": now()})))
    profile = await sender_profile.SenderProfiles(db, tg).fetch(42)
    assert profile["status"] == "empty" and profile["personal_chat"] == CHANNEL
    incoming = {**message(1, "日常正文"), "_sender_profile": profile}
    assert sender_profile.biography(incoming) == ""
    assert sender_profile.personal_channel(incoming) == CHANNEL
    assert "琥珀远航" in sender_profile.profile_text(incoming)
    assert sender_profile.digest(profile) != sender_profile.digest({**profile, "personal_chat": None})
    assert sender_profile.personal_channel({**incoming, "from": {"id": 43}}) is None
    assert sender_profile.personal_channel({**incoming, "sender_chat": {"id": -1005}}) is None


@pytest.mark.parametrize("target", ["@ArbitraryProfileChannel", "channel:-1009876543210"])
async def test_personal_channel_blacklist_handles_locally_without_model_or_chat(env, client, target):
    from purrai.runtime import Runtime

    settings, db, tg, service = env
    settings.chat_api_key = "offline-test"
    channel_profiles(tg, {42: {"personal_chat": CHANNEL}})
    response = await client.post("/api/groups/-1001/rules", json={
        "kind": "block_target", "value": target, "mode": "exact", "penalty": "ban"},
        headers={"Idempotency-Key": "personal-channel-target"})
    assert response.status_code == 200, response.text
    async with db.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "chat_enabled": True, "chat_proactive": True}
        session.add(Member(group_id=-1001, user_id=42, joined_at=now() - 86400 * 30, present=True))
    runtime = Runtime(db, tg, service)
    try:
        await runtime.events.message(Message.model_validate(message(901, "@PurrAITestBot 一起聊天吧",
            **{"from": {"id": 42, "is_bot": False, "first_name": "成员"}})))
        review, = await records(db, AdvertisementReview)
        assert review.state == "handled" and review.result["source"] == "rules"
        async with db.sessions() as session:
            assert not (await session.scalars(select(ChatTurn).where(
                ChatTurn.state.in_(("pending", "generating", "sending"))))).all()
        assert not await service.advertisement_review.run_one()
        await drain(service)
        assert any(method == "delete_message" for method, _ in tg.calls)
        assert any(method == "ban_chat_member" for method, _ in tg.calls)
    finally:
        await runtime.stop()


async def test_personal_channel_change_cancels_pending_penalty(env, client):
    _, db, tg, service = env
    values = {42: {"personal_chat": CHANNEL}}
    channel_profiles(tg, values)
    response = await client.post("/api/groups/-1001/rules", json={
        "kind": "block_target", "value": "channel:-1009876543210", "penalty": "ban"},
        headers={"Idempotency-Key": "personal-channel-change"})
    assert response.status_code == 200
    await service.message(message(902, "普通正文"))
    values[42] = {}
    await drain(service)
    assert not any(method in ("delete_message", "ban_chat_member") for method, _ in tg.calls)
    assert all(row.state == "cancelled" for row in await records(db, Action)
               if row.kind in ("delete", "advertisement_ban"))


@pytest.mark.parametrize("advertisement", [False, True])
async def test_personal_channel_keyword_is_shared_by_body_name_and_profile_and_reaches_both_model_paths(env, client, advertisement):
    await configure(client)
    runtime, worker, model, audit = await combined(env)
    model.result = ChatReply(should_reply=False, is_advertisement=advertisement, decision_reason="测试广告判断独立于接话")
    channel_profiles(env[2], {42: {"personal_chat": CHANNEL}})
    for scope in ("either", "bio"):
        response = await client.post("/api/groups/-1001/rules", json={
            "kind": "keyword", "value": "琥珀", "scope": scope, "mode": "pinyin",
            "penalty": "ai_confirmed_mute"}, headers={"Idempotency-Key": "channel-root-" + scope})
        assert response.status_code == 200
    try:
        await runtime.events.message(Message.model_validate(user_message(903, "柴郡喵，来我主页了解")))
        assert await runtime.chat.run_one()
        assert len(model.calls) == 1 and not audit.calls
        system, payload = model.calls[0]
        target = next(row for row in payload["messages"] if row["id"] == 903)
        assert target["bio"] == "" and target["personal_chat"] == CHANNEL
        assert any(hint["keyword"] == "琥珀" and "bio" in hint["matched_fields"]
                   for hint in payload["keyword_hints"])
        assert system.index("广告判断与是否接话独立") < system.index("你在旁听多人群聊")
        assert not await worker.run_one()
        review, = await records(env[1], AdvertisementReview)
        assert review.state == ("advertisement" if advertisement else "clean")
        async with PolicyExecution(env[1]) as session:
            review = await session.scalar(select(AdvertisementReview).where(AdvertisementReview.message_id == 903))
            request, _, rules = await prepare_review(session, [review])
            assert request[0]["bio"] == "" and request[0]["personal_chat"] == CHANNEL
            assert any(h["keyword"] == "琥珀" for h in request[0]["keyword_hints"])
        for text, name in (("琥.珀", ""), ("", "琥.珀")):
            assert any(h["keyword"] == "琥珀" for h in ai_keyword_hints(text, rules, name))
        response = await client.get("/api/groups/-1001/rules")
        assert response.status_code == 200
        async with env[1].sessions() as session:
            assert any(r["value"] == "琥珀" for r in await effective_rules(session, -1001))
        await drain(env[3])
        assert any(method == "restrict_chat_member" for method, _ in env[2].calls) == advertisement
    finally:
        await runtime.stop()
