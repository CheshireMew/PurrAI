import asyncio
import json

import pytest
from aiogram.types import Message
from sqlalchemy import select

from conftest import drain
from purrai.chat_model import ChatModelError, ChatReply
from purrai.models import AdvertisementReview, ChatTurn, Group, Meta, Violation, now
from purrai.runtime import Runtime
from test_advertisement_review import records, reviewer
from test_bio_advertising import profiles
from test_chat import FakeModel, age_reply, due
from test_external_channel_ads import group_quote
from test_points_bot import configure, flush, user_message
from test_points_trust import contribution


async def combined(env, *, chat=True):
    worker, audit = await reviewer(env, lambda _: False)
    async with env[1].transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "chat_enabled": chat, "chat_proactive": False, "ai_ad_limit": 1}
    runtime = Runtime(env[1], env[2], env[3])
    model = FakeModel()
    runtime.chat.model = model
    return runtime, worker, model, audit


async def test_unapproved_external_group_quote_stops_before_chat_or_model_review(env):
    runtime, worker, model, audit = await combined(env)
    async with env[1].transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "chat_proactive": True, "external_channel_penalty": "permanent_mute"}
    try:
        incoming = user_message(120, "这家算便宜还是贵？", **group_quote())
        await runtime.events.message(Message.model_validate(incoming))
        assert not await runtime.chat.run_one()
        assert not await worker.run_one()
        assert not model.calls and not audit.calls
        review, = await records(env[1], AdvertisementReview)
        assert review.state == "handled"
        await drain(env[3])
        assert [k["message_id"] for m, k in env[2].calls if m == "delete_message"] == [120]
        assert [k["user_id"] for m, k in env[2].calls if m == "restrict_chat_member"] == [42]
        assert not any(m in ("ban_chat_member", "send_message") for m, _ in env[2].calls)
    finally:
        await runtime.stop()


@pytest.mark.parametrize("chat", [False, True])
@pytest.mark.parametrize("source", ["allowed", "unknown"])
async def test_review_target_keeps_quote_source_and_author_bio_separate_from_body(env, chat, source):
    runtime, worker, model, audit = await combined(env, chat=chat)
    fields = group_quote()
    if source == "allowed":
        async with env[1].transaction() as session:
            group = await session.get(Group, -1001)
            group.settings = {**group.settings, "telegram_allowed_links": ["https://t.me/qinglan_test/214"]}
    else:
        fields["external_reply"] = {"origin": {"type": "hidden_user", "date": 1793023177,
                                               "sender_user_name": "匿名原作者"}}
    profiles(env[2], {42: "星河交流 https://example.test"})
    text = "柴郡喵 这家价格合适吗"
    try:
        await runtime.events.message(Message.model_validate(user_message(121, text, **fields)))
        if chat:
            assert await runtime.chat.run_one()
            assert len(model.calls) == 1 and not audit.calls
            target = model.calls[0][1]["messages"][-1]
        else:
            assert await worker.run_one()
            assert len(audit.calls) == 1 and not model.calls
            target = audit.calls[0][0]
        assert target["text"] == text and target["links"] == []
        assert "星河交流" in target["bio"]
        assert target["quote"] == fields["quote"]
        assert target["external_reply"] == fields["external_reply"]
        assert not await records(env[1], Violation)
    finally:
        await runtime.stop()


async def test_quote_accompanying_media_without_caption_still_enters_independent_review(env):
    worker, audit = await reviewer(env, lambda _: False)
    incoming = user_message(122, "", quote=group_quote()["quote"], photo=[{"file_id": "photo"}],
                            external_reply={"origin": group_quote()["external_reply"]["origin"]})
    await env[3].message(incoming)
    assert await worker.run_one()
    target = audit.calls[0][0]
    assert target["text"] == "" and target["quote"] == incoming["quote"]
    assert "file_id" not in json.dumps(target)


async def test_whitelisted_member_can_chat_without_advertising_review(env):
    from purrai.models import Whitelist
    runtime, worker, model, audit = await combined(env)
    async with env[1].transaction() as session:
        session.add(Whitelist(group_id=-1001, user_id=42, verification=True, moderation=True))
    try:
        await runtime.events.message(Message.model_validate(user_message(160, "柴郡喵，今天收入很不错")))
        assert await runtime.chat.run_one()
        assert len(model.calls) == 1 and not audit.calls
        assert "目标已放行。本次只判断是否接话" in model.calls[0][0]
        assert not await worker.run_one()
        assert not await records(env[1], Violation)
    finally:
        await runtime.stop()


@pytest.mark.parametrize("advertisement", [False, True])
async def test_one_request_receives_name_bio_body_and_returns_verdict_and_optional_reply(env, client, advertisement):
    await configure(client)
    runtime, worker, model, audit = await combined(env)
    profiles(env[2], {42: "青岚软件咨询 https://example.test"})
    text = "柴郡喵，青岚软件能整理数据并自动生成表格"
    model.result = ChatReply("测试回复", is_advertisement=advertisement, decision_reason="判断正文是否在宣传产品")
    incoming = user_message(101, text)
    incoming["from"]["first_name"] = "青岚软件"
    try:
        await runtime.events.message(Message.model_validate(incoming))
        review, = await records(env[1], AdvertisementReview)
        assert review.message.get("_chat_turn_id")
        assert not await worker.run_one() and not audit.calls
        assert await runtime.chat.run_one()
        assert len(model.calls) == 1 and not audit.calls
        target = next(row for row in model.calls[0][1]["messages"] if row["id"] == 101)
        assert target["name"] == "青岚软件" and target["bio"].startswith("青岚软件咨询") and target["text"] == text.replace("，", ",")
        review, = await records(env[1], AdvertisementReview)
        assert review.state == ("advertisement" if advertisement else "clean")
        await flush(env[3], env[1])
        replies = [data for method, data in env[2].calls if method == "send_message"]
        assert bool(replies) == (not advertisement)
        assert bool(await records(env[1], Violation)) == advertisement
        assert not await worker.run_one() and not audit.calls
    finally:
        await runtime.stop()


async def test_high_contribution_uses_one_pure_chat_request_without_advertising_prompt(env, client):
    await configure(client)
    await contribution(env, 500)
    runtime, worker, model, audit = await combined(env)
    try:
        await runtime.events.message(Message.model_validate(user_message(102, "柴郡喵，我们聊聊这个合作项目")))
        assert await runtime.chat.run_one()
        assert len(model.calls) == 1 and not audit.calls
        assert "本次只判断是否接话" in model.calls[0][0]
        assert "keyword_hints" not in model.calls[0][1]
        assert not await worker.run_one()
        review, = await records(env[1], AdvertisementReview)
        assert review.state == "exempt" and review.result["source"] == "points"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("chat, text", [(False, "今天聊点什么"), (True, "没有叫到机器人的普通讨论")])
async def test_messages_without_chat_request_keep_independent_auditing(env, chat, text):
    runtime, worker, model, audit = await combined(env, chat=chat)
    try:
        await runtime.events.message(Message.model_validate(user_message(103, text)))
        assert await worker.run_one()
        assert len(audit.calls) == 1 and not model.calls
        assert not await runtime.chat.run_one()
    finally:
        await runtime.stop()


async def test_combined_delivery_retry_reuses_the_original_model_response(env):
    runtime, worker, model, audit = await combined(env)
    env[2].fail["send_message"] = 1
    try:
        await runtime.events.message(Message.model_validate(user_message(104, "柴郡喵，我们下周一起出去玩吧")))
        assert await runtime.chat.run_one()
        async with env[1].transaction() as session:
            turn = await session.scalar(select(ChatTurn))
            assert json.loads(turn.response)["combined_review"]
            turn.state, turn.available_at = "pending", 0
            from purrai.chat_state import session_state, store_state
            row, state = await session_state(session, -1001, 0)
            state["blocked_until"] = 0
            store_state(session, row, -1001, 0, state)
        assert await runtime.chat.run_one()
        assert len(model.calls) == 1 and not audit.calls
    finally:
        await runtime.stop()


@pytest.mark.parametrize("advertisement", [True, False])
async def test_proactive_cooldown_does_not_delay_review_or_accelerate_chat(env, advertisement):
    runtime, worker, model, audit = await combined(env)
    audit.decide = lambda _: advertisement
    profiles(env[2], {42: "青岚工作室的简介"})
    async with env[1].transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "chat_proactive": True, "chat_interval": 90}
        session.add(Meta(key="chat_attention:-1001", value=json.dumps({"last_reply": now() - 66})))
    try:
        incoming = user_message(170, "在这里留下一条记录")
        incoming["from"]["first_name"] = "青岚工作室"
        await runtime.events.message(Message.model_validate(incoming))
        turn, = await records(env[1], ChatTurn)
        assert not turn.direct and turn.state == "pending"
        # No chat worker or clock advance should be needed to claim the verdict.
        assert await worker.run_one()
        review, = await records(env[1], AdvertisementReview)
        assert review.state == ("advertisement" if advertisement else "clean")
        target, = audit.calls[0]
        assert (target["name"], target["bio"], target["text"]) == ("青岚工作室", "青岚工作室的简介", incoming["text"])
        assert not await runtime.chat.run_one() and not model.calls
        if advertisement:
            await drain(env[3])
            assert [data["message_id"] for method, data in env[2].calls if method == "delete_message"] == [170]
            assert not any(method == "send_message" for method, _ in env[2].calls)
        else:
            async with env[1].transaction() as session:
                attention = await session.get(Meta, "chat_attention:-1001")
                attention.value = json.dumps({"last_reply": now() - 100})
            await due(runtime.chat)
            assert await runtime.chat.run_one()
            assert len(model.calls) == 1 and "keyword_hints" not in model.calls[0][1]
            assert model.calls[0][1]["messages"][-1]["advertisement_reviewed"]
        assert not await worker.run_one() and len(audit.calls) == 1
    finally:
        await runtime.stop()


async def test_followup_ready_before_ordinary_chat_can_share_its_ad_verdict(env):
    runtime, worker, model, audit = await combined(env)
    async with env[1].transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "chat_proactive": True, "chat_followup_interval": 5}
    try:
        await runtime.events.message(Message.model_validate(user_message(180, "柴郡喵，周末有哪些活动")))
        assert await runtime.chat.run_one()
        await age_reply(runtime.chat, seconds=6)
        await runtime.events.message(Message.model_validate(user_message(181, "还能推荐几个地方吗")))
        assert not await worker.run_one() and not audit.calls
        assert await runtime.chat.run_one()
        assert [call[1]["reply_to"] for call in model.calls] == [180, 181]
    finally:
        await runtime.stop()


async def test_chat_deferred_after_routing_releases_review_before_retry(env):
    runtime, worker, model, audit = await combined(env)
    try:
        await runtime.events.message(Message.model_validate(user_message(171, "柴郡喵，今天准备吃点什么")))
        review, = await records(env[1], AdvertisementReview)
        assert review.message.get("_chat_turn_id")
        async with env[1].transaction() as session:
            session.add(Meta(key="chat_session:-1001:0", value=json.dumps({"blocked_until": now() + 60})))
        assert not await runtime.chat.run_one()
        assert await worker.run_one()
        assert len(audit.calls) == 1 and not model.calls
        review, = await records(env[1], AdvertisementReview)
        assert review.state == "clean" and "_chat_turn_id" not in review.message
    finally:
        await runtime.stop()


async def test_profile_refresh_cannot_restore_pending_chat_routing(env, monkeypatch):
    from purrai import advertisement_intake
    from purrai.advertisement_routing import finish_routing

    worker, audit = await reviewer(env, lambda _: False)
    incoming = user_message(172, "今天聊点新内容")
    await env[3].message(incoming, chat_routing=True)
    review, = await records(env[1], AdvertisementReview)
    original = advertisement_intake.attach

    async def finish_during_lookup(*args, **kwargs):
        await finish_routing(env[1], incoming, env[2])
        await original(*args, **kwargs)

    monkeypatch.setattr(advertisement_intake, "attach", finish_during_lookup)
    await worker.local(review.id)
    assert await worker.run_one()
    assert len(audit.calls) == 1


async def test_chat_failure_returns_unfinished_verdict_to_independent_queue(env):
    runtime, worker, model, audit = await combined(env)
    model.result = ChatModelError("模拟模型错误", retryable=False)
    try:
        await runtime.events.message(Message.model_validate(user_message(105, "柴郡喵，今天计划是什么")))
        assert await runtime.chat.run_one()
        assert await worker.run_one()
        assert len(audit.calls) == len(model.calls) == 1
        review, = await records(env[1], AdvertisementReview)
        assert review.state == "clean"
    finally:
        await runtime.stop()


async def test_independent_worker_cannot_claim_message_before_chat_routing_finishes(env, monkeypatch):
    runtime, worker, model, audit = await combined(env)
    original = runtime.chat.observe

    async def while_routing(*args, **kwargs):
        assert not await worker.run_one()
        assert not audit.calls
        return await original(*args, **kwargs)

    monkeypatch.setattr(runtime.chat, "observe", while_routing)
    try:
        await runtime.events.message(Message.model_validate(user_message(107, "柴郡喵，今天一起看看这个话题")))
        assert await runtime.chat.run_one()
        assert len(model.calls) == 1 and not audit.calls
    finally:
        await runtime.stop()


async def test_crash_before_chat_routing_finishes_restores_independent_review(env):
    from purrai.advertisement_routing import recover_routing
    from purrai.models import now
    worker, audit = await reviewer(env, lambda _: False)
    await env[3].message(user_message(108, "这条用于模拟事件处理中断"), chat_routing=True)
    assert not await worker.run_one()
    async with env[1].transaction() as session:
        await recover_routing(session, startup_before=now())
    assert await worker.run_one()
    assert len(audit.calls) == 1


async def test_edit_during_combined_request_does_not_punish_or_reply_to_old_content(env):
    runtime, worker, model, audit = await combined(env)
    model.result = ChatReply(is_advertisement=True)
    model.release = asyncio.Event()
    incoming = user_message(106, "柴郡喵，测试旧版本内容")
    try:
        await runtime.events.message(Message.model_validate(incoming))
        task = asyncio.create_task(runtime.chat.run_one())
        await asyncio.wait_for(model.started.wait(), 5)
        assert not await worker.run_one() and not audit.calls
        await env[3].message({**incoming, "text": "现在已经改成普通内容", "edit_date": incoming["date"] + 1}, edited=True, update_id=2)
        model.release.set()
        await task
        await drain(env[3])
        assert not await records(env[1], Violation)
        assert not any(method == "send_message" for method, _ in env[2].calls)
    finally:
        model.release.set()
        await runtime.stop()
