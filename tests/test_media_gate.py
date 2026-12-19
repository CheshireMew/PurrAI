import time

import pytest
from sqlalchemy import select

from conftest import drain, join, message
from purrai.models import Action, ArchivedMessage, Group, Inbox, Member, MemberText, Rule, Violation, Whitelist
from purrai.runtime import Runtime
from purrai.service import Service
from purrai.media_gate import text_digest, text_count_before


@pytest.fixture(autouse=True)
async def observed_newcomer(env):
    async with env[1].transaction() as session:
        session.add(Member(group_id=-1001, user_id=42, joined_at=time.time() - 60,
                           join_observed=True, passed_at=time.time()))


@pytest.mark.parametrize("extra", [
    {"text": "https://example.com"}, {"text": "t.me/example"},
    {"entities": [{"type": "text_link", "offset": 0, "length": 4, "url": "https://example.com"}]},
    {"entities": [{"type": "url", "offset": 0, "length": 4}]},
    {"entities": [{"type": "mention", "offset": 0, "length": 4}]},
    {"link_preview_options": {"url": "https://example.com"}},
    {"forward_origin": {"type": "user"}}, {"forward_date": 1},
    {"forward_from": {"id": 88}}, {"forward_from_chat": {"id": -88}},
    {"forward_sender_name": "原作者"}, {"via_bot": {"id": 88}},
    {"document": {"file_id": "d"}}, {"photo": [{"file_id": "p"}]},
])
def test_links_and_all_forward_formats_never_receive_text_credit(extra):
    assert not text_digest({**message(1, "普通文字"), **extra})


async def test_legacy_link_credit_and_history_marker_do_not_unlock_observation(env):
    from purrai.models import Meta
    _, db, tg, svc = env
    async with db.transaction() as session:
        for index in range(3):
            session.add(MemberText(group_id=-1001, user_id=42, message_id=index + 1,
                                   digest=f"legacy-link-{index}", credit_version=0))
        session.add(Meta(key="text-history:-1001:42", value="100"))
    async with db.transaction() as session:
        assert await text_count_before(session, message(10, "正文"), 3) == 0
    await speak(svc, start=11)
    async with db.transaction() as session:
        assert await text_count_before(session, message(20, "正文"), 3) == 3


async def test_text_later_confirmed_as_violation_loses_credit(env):
    _, db, tg, svc = env
    await speak(svc)
    async with db.transaction() as session:
        session.add(Violation(group_id=-1001, user_id=42, message_id=1, reasons=["审核确认为违规"]))
        await session.flush()
        assert await text_count_before(session, message(10, "正文"), 3) == 2


def photo(identifier, caption="", user_id=42):
    payload = message(identifier, "", user_id=user_id)
    payload.pop("text")
    payload.update(photo=[{"file_id": "photo", "file_unique_id": "p", "width": 100, "height": 100}])
    if caption:
        payload["caption"] = caption
    return payload


async def speak(service, user_id=42, start=1, *, spacing=0):
    instant = int(time.time())
    for identifier, text in enumerate(("大家好", "今天天气不错", "想了解一下这个话题"), start):
        await service.message(message(identifier, text, user_id=user_id, date=instant - (start + 2 - identifier) * spacing))


def deleted(telegram):
    return [args["message_id"] for method, args in telegram.calls if method == "delete_message"]


def assert_only_deletion(telegram):
    assert not any(
        method in ("restrict_chat_member", "ban_chat_member", "send_message", "send_photo")
        for method, _ in telegram.calls
    )


@pytest.mark.parametrize(
    "media",
    [
        {"photo": [{"file_id": "p"}]},
        {"sticker": {"file_id": "s"}},
        {"animation": {"file_id": "a"}},
        {"video": {"file_id": "v"}},
        {"video_note": {"file_id": "n"}},
        {"document": {"file_id": "d", "mime_type": "image/png"}},
        {"document": {"file_id": "v", "mime_type": "video/mp4"}},
        {"text": "😂👍"},
        {"text": "1️⃣"},
        {
            "text": "cat",
            "entities": [{"type": "custom_emoji", "offset": 0, "length": 3, "custom_emoji_id": "1"}],
        },
    ],
)
async def test_unqualified_media_is_deleted_without_member_penalty(env, media):
    _, database, telegram, service = env
    incoming = message(20, "")
    incoming.update(media)
    if "text" not in media:
        incoming.pop("text")
    await service.message(incoming)
    await service.message(incoming)
    await drain(service)
    assert deleted(telegram) == [20]
    assert_only_deletion(telegram)
    async with database.sessions() as session:
        violation = (await session.scalars(select(Violation))).one()
        assert not violation.warning_active and not violation.profile_violation
        assert [row.kind for row in await session.scalars(select(Action))] == ["delete"]


@pytest.mark.parametrize("media", [
    {"photo": [{"file_id": "p"}]}, {"video": {"file_id": "v"}},
    {"video_note": {"file_id": "n"}}, {"document": {"file_id": "v", "mime_type": "video/mp4"}},
])
async def test_third_distinct_text_unlocks_media_and_caption_does_not_count(env, media):
    _, database, telegram, service = env
    def incoming(identifier, caption=""):
        payload = message(identifier, "")
        payload.pop("text")
        return {**payload, **media, **({"caption": caption} if caption else {})}
    # Earning media access does not exempt the fourth send from burst detection.
    await service.message(message(1, "第一句", date=int(time.time()) - 15))
    await service.message(incoming(2, "第二句媒体说明"))
    await service.message(message(3, "第二句"))
    await service.message(incoming(4))
    await drain(service)
    await service.message(message(5, "第三句"))
    await service.message(incoming(6, "这条媒体可以发送"))
    await drain(service)
    assert deleted(telegram) == [2, 4]
    assert_only_deletion(telegram)
    async with database.sessions() as session:
        assert len((await session.scalars(select(MemberText))).all()) == 3


async def test_same_text_punctuation_edits_commands_and_emoji_do_not_inflate_credit(env):
    _, database, telegram, service = env
    first = int(time.time()) - 15
    await service.message(message(1, "你好", date=first))
    await service.message(message(2, "你 好！！"))
    await service.message(message(1, "编辑的第二句", date=first, edit_date=first + 15), edited=True)
    await service.message(message(3, "/help"))
    await service.message(message(4, "😂"))
    await service.message(message(5, "???"))
    await service.message(photo(6))
    await drain(service)
    assert deleted(telegram) == [4, 6]
    async with database.sessions() as session:
        assert len((await session.scalars(select(MemberText))).all()) == 1


async def test_text_credit_survives_restart_and_rejoin_but_is_group_local(env):
    settings, database, telegram, service = env
    await speak(service)
    restarted = Service(database, telegram, settings)
    await restarted.member_event(join(old="member", new="left"))
    async with database.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "verification_enabled": False}
        session.add(Group(approved=True, id=-1002, title="其他群", settings=group.settings, enabled=True))
        session.add(Member(group_id=-1002, user_id=42, joined_at=time.time() - 60, join_observed=True))
    await restarted.member_event(join(date=time.time() + 1))
    await restarted.message(photo(20))
    incoming = photo(20)
    incoming["chat"] = {"id": -1002, "type": "supergroup"}
    await restarted.message(incoming)
    await drain(restarted)
    assert [
        (args["chat_id"], args["message_id"]) for method, args in telegram.calls if method == "delete_message"
    ] == [(-1002, 20)]


async def test_archive_disabled_still_tracks_text_and_caption_deleted_whole(env):
    _, database, telegram, service = env
    async with database.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "archive_enabled": False}
    await service.message({**photo(1, "说明文字一起删"), "date": int(time.time()) - 30})
    await drain(service)
    await speak(service, start=2, spacing=10)
    await service.message(photo(10))
    await drain(service)
    assert deleted(telegram) == [1]
    assert_only_deletion(telegram)
    async with database.sessions() as session:
        assert not (await session.scalars(select(ArchivedMessage))).all()
        assert len((await session.scalars(select(MemberText))).all()) == 3


async def test_profile_violation_overrides_delete_only_media_gate(env):
    _, database, telegram, service = env
    async with database.transaction() as session:
        session.add(Rule(group_id=-1001, kind="keyword", value="广告", scope="name"))
        session.add(Rule(group_id=-1001, kind="keyword", value="广告", scope="message"))
    incoming = photo(1, "广告说明")
    incoming["from"]["first_name"] = "广告昵称"
    await service.message(incoming)
    await drain(service)
    assert deleted(telegram) == [1]
    assert telegram.members[(-1001, 42)]["until_date"] == 0
    assert not telegram.members[(-1001, 42)]["can_send_messages"]
    async with database.sessions() as session:
        archived = (await session.scalars(select(ArchivedMessage))).one()
        assert archived.caption == "广告说明" and archived.deletion_state == "deleted"


async def test_admin_whitelist_and_disabled_group_are_exempt(env):
    _, database, telegram, service = env
    telegram.members[(-1001, 43)] = {"status": "administrator"}
    async with database.transaction() as session:
        session.add(Whitelist(group_id=-1001, user_id=44, moderation=True))
    for identifier, user_id in enumerate((1, 43, 44), 1):
        await service.message(photo(identifier, user_id=user_id))
    async with database.transaction() as session:
        (await session.get(Group, -1001)).enabled = False
    await service.message(photo(10))
    await drain(service)
    assert not deleted(telegram)


async def test_media_threshold_can_be_changed_or_disabled(env):
    _, database, telegram, service = env
    async with database.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "media_min_text_messages": 1}
    await service.message(photo(1))
    await drain(service)
    await service.message(message(2, "第一句"))
    await service.message(photo(3))
    async with database.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "media_min_text_messages": 0}
    await service.message(photo(4, user_id=45))
    await drain(service)
    assert deleted(telegram) == [1]


async def test_bad_text_and_long_single_message_do_not_make_three_contributions(env):
    _, database, telegram, service = env
    async with database.transaction() as session:
        session.add(Rule(group_id=-1001, kind="keyword", value="广告"))
    await service.message(message(1, "广告"))
    await service.message(message(2, "第一句。第二句。第三句。"))
    await service.message(photo(3))
    await drain(service)
    assert deleted(telegram) == [1, 3]
    async with database.sessions() as session:
        assert len((await session.scalars(select(MemberText))).all()) == 1


async def test_history_counts_only_processed_originals_before_media(env):
    _, database, telegram, service = env
    runtime = Runtime(database, telegram, service)
    updates = []
    for identifier, text in enumerate(("旧第一句", "旧第二句", "旧第三句"), 1):
        incoming = message(identifier, text)
        incoming["from"].update(is_bot=False, first_name="旧群友")
        updates.append({"update_id": identifier, "message": incoming})
    await runtime.persist(updates)
    async with database.transaction() as session:
        for identifier in (1, 2, 3):
            (await session.get(Inbox, identifier)).state = "done"
    await service.message(photo(10))
    await drain(service)
    assert not deleted(telegram)
    async with database.sessions() as session:
        assert len((await session.scalars(select(MemberText))).all()) == 3


async def test_future_archived_or_unprocessed_text_does_not_unlock_earlier_media(env):
    _, database, telegram, service = env
    runtime = Runtime(database, telegram, service)
    updates = []
    for identifier in (1, 2, 11, 12, 13):
        incoming = message(identifier, f"尚未完成处理的消息{identifier}")
        incoming["from"].update(is_bot=False, first_name="测试")
        updates.append({"update_id": identifier, "message": incoming})
    await runtime.persist(updates)
    async with database.transaction() as session:
        for identifier in (11, 12, 13):
            (await session.get(Inbox, identifier)).state = "done"
    await service.message(photo(10))
    await drain(service)
    assert deleted(telegram) == [10]


async def test_history_with_violations_and_captions_does_not_grant_credit(env):
    _, database, telegram, service = env
    runtime = Runtime(database, telegram, service)
    updates = []
    for identifier in (1, 2, 3):
        incoming = message(identifier, f"历史广告{identifier}")
        incoming["from"].update(is_bot=False, first_name="测试")
        updates.append({"update_id": identifier, "message": incoming})
    incoming = photo(4, "历史图片说明")
    incoming["from"].update(is_bot=False, first_name="测试")
    updates.append({"update_id": 4, "message": incoming})
    await runtime.persist(updates)
    async with database.transaction() as session:
        for identifier in (1, 2, 3, 4):
            (await session.get(Inbox, identifier)).state = "done"
        for identifier in (1, 2, 3):
            session.add(
                Violation(
                    group_id=-1001,
                    user_id=42,
                    message_id=identifier,
                    reasons=["历史广告"],
                    warning_active=False,
                )
            )
    await service.message(photo(10))
    await drain(service)
    assert deleted(telegram) == [10]
    async with database.sessions() as session:
        assert not (await session.scalars(select(MemberText))).all()


async def test_setting_via_bot_changes_actual_media_gate(env):
    from test_bot_admin import click, deliver, open_group, private

    _, database, telegram, service = env
    runtime = Runtime(database, telegram, service)
    await open_group(runtime, telegram)
    await click(runtime, telegram, "防广告设置")
    await click(runtime, telegram, "发图及表情前独立文字条数")
    await deliver(runtime, {"message": private("1")})
    async with database.sessions() as session:
        assert (await session.get(Group, -1001)).settings["media_min_text_messages"] == 1
    await service.message(message(1000, "一句有效文字"))
    await service.message(photo(1001))
    await drain(service)
    assert not deleted(telegram)


@pytest.mark.parametrize("known,age,restricted", [
    (True, 0, True), (True, 15 * 86400 - 1, True),
    (True, 15 * 86400, False), (True, 30 * 86400, False),
    (False, 60, False), (False, 30 * 86400, False), (True, -60, False),
])
async def test_media_gate_applies_only_to_reliably_observed_recent_joins(env, monkeypatch, known, age, restricted):
    _, db, tg, svc = env
    at = time.time()
    monkeypatch.setattr("purrai.moderation.now", lambda: at)
    monkeypatch.setattr("purrai.media_gate.now", lambda: at)
    async with db.transaction() as session:
        member = await session.get(Member, (-1001, 42))
        member.joined_at, member.join_observed = at - age, known
    await svc.message(photo(10))
    await drain(svc)
    assert deleted(tg) == ([10] if restricted else [])


async def test_no_membership_record_exempts_media_but_advertising_is_still_deleted(env):
    _, db, tg, svc = env
    async with db.transaction() as session:
        session.add(Rule(group_id=-1001, kind="keyword", value="广告"))
    await svc.message(photo(1, user_id=45))
    await svc.message(photo(2, "广告", user_id=45))
    await drain(svc)
    assert deleted(tg) == [2]
    async with db.sessions() as session:
        assert await session.get(Member, (-1001, 45)) is None


async def test_observed_entry_starts_tenure_even_without_captcha_and_survives_restart(env):
    settings, db, tg, svc = env
    async with db.transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "verification_enabled": False}
    await svc.member_event(join(user_id=45), event_id=50)
    restarted = Service(db, tg, settings)
    await restarted.message(photo(1, user_id=45))
    await drain(restarted)
    assert deleted(tg) == [1]
    async with db.sessions() as session:
        assert (await session.get(Member, (-1001, 45))).join_observed


@pytest.mark.parametrize("change", ["texts", "age", "unknown", "disabled", "threshold", "rejoin", "legacy"])
async def test_queued_media_deletion_rechecks_current_eligibility(env, change):
    _, db, tg, svc = env
    await svc.message(photo(10))
    async with db.transaction() as session:
        action = await session.scalar(select(Action).where(Action.kind == "delete"))
        assert action and action.state == "pending"
        member = await session.get(Member, (-1001, 42))
        group = await session.get(Group, -1001)
        if change == "age":
            member.joined_at = time.time() - 15 * 86400
        elif change in ("unknown", "legacy"):
            member.join_observed = False
        elif change == "disabled":
            group.settings = {**group.settings, "media_min_text_messages": 0}
        elif change == "threshold":
            group.settings = {**group.settings, "media_min_text_messages": 1}
        elif change == "rejoin":
            member.generation = "new-entry"
        if change == "legacy":
            action.payload = {key: value for key, value in action.payload.items()
                              if key not in ("media_gate", "generation")}
    if change == "texts":
        await speak(svc, start=11)
    elif change == "threshold":
        await svc.message(message(11, "有效文字"))
    await drain(svc)
    assert not deleted(tg)
    async with db.sessions() as session:
        assert (await session.scalar(select(Action).where(Action.kind == "delete"))).state == "cancelled"


async def test_queued_media_exemption_does_not_cancel_an_advertising_violation(env):
    _, db, tg, svc = env
    async with db.transaction() as session:
        session.add(Rule(group_id=-1001, kind="keyword", value="广告"))
        (await session.get(Member, (-1001, 42))).join_observed = False
    await svc.message({**photo(10, "广告"), "date": int(time.time()) - 15})
    await speak(svc, start=11)
    await drain(svc)
    assert deleted(tg) == [10]


async def test_media_eligibility_is_rechecked_after_slow_telegram_role_lookup(env, monkeypatch):
    _, db, tg, svc = env
    await svc.message(photo(10))
    original = tg.call

    async def changed(method, **kwargs):
        if method == "get_chat_member" and kwargs.get("user_id") == 42:
            async with db.transaction() as session:
                (await session.get(Member, (-1001, 42))).joined_at = time.time() - 15 * 86400
        return await original(method, **kwargs)

    monkeypatch.setattr(tg, "call", changed)
    await drain(svc)
    assert not deleted(tg)
