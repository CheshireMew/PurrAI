"""File messages use editable structure conditions and the existing penalty queue."""
import copy
from uuid import uuid4

import pytest
from sqlalchemy import select

from conftest import drain, message
from purrai.business_validation import validate_document
from purrai.models import Action, Group, RuleHit, Violation, Whitelist
from purrai.public_policy import published
from purrai.telegram import SEND_PERMISSIONS


def structure(document):
    return next(stage for stage in document["stages"] if stage["id"] == "message_structure")


def upload_rule(document):
    return next(rule for rule in structure(document)["rules"] if rule["id"] == "uploaded_document")


async def save(client, document):
    current = (await client.get("/api/settings/business-policy")).json()
    response = await client.put("/api/settings/business-policy", headers={"If-Match": current["version"]},
        json={"document": document, "request_id": uuid4().hex})
    assert response.status_code == 200, response.text
    return response.json()


async def configure(client):
    document = (await client.get("/api/settings/business-policy")).json()["document"]
    document["stages"].append(copy.deepcopy(structure(published()["business_rules"])))
    await save(client, document)
    return document


def document_message(identifier=10, filename="任意附件.zip", *, user_id=42):
    file = {"file_id": "offline-file", "file_unique_id": "offline-unique"}
    if filename is not None:
        file["file_name"] = filename
    incoming = message(identifier, "", user_id, document=file)
    incoming.pop("text")
    return incoming


@pytest.mark.parametrize("filename", ["12月份行情抄底分析.zip", "arbitrary.bin", "report.pdf", "photo.jpg", None])
async def test_upload_deletes_message_and_permanently_mutes_for_any_filename(env, client, filename):
    _, db, tg, service = env
    await configure(client)
    incoming = document_message(filename=filename)
    await service.message(incoming)
    await service.message(incoming)
    await drain(service)
    assert [args["message_id"] for method, args in tg.calls if method == "delete_message"] == [10]
    restrictions = [args for method, args in tg.calls if method == "restrict_chat_member"]
    assert len(restrictions) == 1 and restrictions[0]["until_date"] == 0
    assert restrictions[0]["user_id"] == 42
    assert all(restrictions[0]["permissions"][key] is False for key in SEND_PERMISSIONS)
    assert not any(method in ("ban_chat_member", "get_file") for method, _ in tg.calls)
    async with db.sessions() as session:
        violation = await session.scalar(select(Violation))
        assert violation.rule_mute and violation.message_violation and not violation.profile_violation
        assert any(item["action"] == "mute" for item in violation.reason_details.values())
        assert await session.scalar(select(RuleHit.rule_id).where(RuleHit.rule_id == "uploaded_document"))


@pytest.mark.parametrize("container", ["rich_message", "poll_media", "poll_explanation", "poll_option"])
async def test_own_embedded_files_use_the_same_rule(env, client, container):
    await configure(client)
    incoming = document_message()
    file = incoming.pop("document")
    if container == "rich_message":
        incoming["rich_message"] = {"blocks": [{"type": "document", "document": file}]}
    else:
        incoming["poll"] = {"question": "选择一项", "options": [{"text": "选项"}]}
        if container == "poll_option":
            incoming["poll"]["options"][0]["media"] = {"document": file}
        else:
            field = "media" if container == "poll_media" else "explanation_media"
            incoming["poll"][field] = {"document": file}
    await env[3].message(incoming)
    await drain(env[3])
    assert any(method == "delete_message" and args["message_id"] == 10 for method, args in env[2].calls)
    assert env[2].members[(-1001, 42)]["until_date"] == 0
    assert env[2].members[(-1001, 42)]["status"] == "restricted"


@pytest.mark.parametrize("content", [
    {}, {"photo": [{"file_id": "photo"}]}, {"video": {"file_id": "video"}},
    {"animation": {"file_id": "animation"}}, {"audio": {"file_id": "audio"}},
    {"animation": {"file_id": "animation"}, "document": {"file_id": "animation", "file_name": "clip.gif"}},
    {"sticker": {"file_id": "sticker"}}, {"reply_to_message": document_message()},
    {"external_reply": document_message()}, {"pinned_message": document_message()},
])
async def test_text_other_media_and_references_to_files_do_not_match(env, client, content):
    await configure(client)
    await env[3].message(message(11, "讨论附件安全", **content))
    await drain(env[3])
    async with env[1].sessions() as session:
        assert not await session.scalar(select(Violation))
    assert not any(method in ("delete_message", "restrict_chat_member", "ban_chat_member") for method, _ in env[2].calls)


async def test_file_condition_can_be_combined_with_arbitrary_words_then_changed_and_disabled(env, client):
    document = await configure(client)
    rule = upload_rule(document)
    rule.update(id="editable-file-rule", title="任意结构条件", reason="任意说明", action="delete",
                condition={"op": "all", "items": [{"op": "truthy", "input": "has_document"},
                    {"op": "match", "input": "text", "pattern": "琥珀雪桥", "mode": "search"}]})
    await save(client, document)

    async def preview(word, has_document=True):
        result = await client.post("/api/settings/business-policy/preview", json={"group_id": -1001,
            "document": document, "text": word, "has_document": has_document})
        assert result.status_code == 200, result.text
        return result.json()

    assert (await preview("琥珀雪桥"))["before"]["delete_message"]
    assert not (await preview("琥珀雪桥", False))["after"]["delete_message"]
    rule["condition"]["items"][1]["pattern"] = "紫杉星河"
    assert (await preview("琥珀雪桥"))["changed"]
    await save(client, document)
    assert not (await preview("琥珀雪桥"))["before"]["delete_message"]
    assert (await preview("紫杉星河"))["before"]["delete_message"]
    incoming = document_message()
    incoming["caption"] = "紫杉星河"
    await env[3].message(incoming)
    await drain(env[3])
    assert any(method == "delete_message" and args["message_id"] == 10 for method, args in env[2].calls)
    rule["enabled"] = False
    await save(client, document)
    assert not (await preview("紫杉星河"))["before"]["delete_message"]
    await env[3].message({**incoming, "message_id": 11})
    await drain(env[3])
    assert not any(method == "delete_message" and args["message_id"] == 11 for method, args in env[2].calls)


@pytest.mark.parametrize("change", ["disable", "condition", "delete_only"])
async def test_pending_file_penalties_recheck_current_policy(env, client, change):
    document = await configure(client)
    await env[3].message(document_message())
    rule = upload_rule(document)
    if change == "disable":
        rule["enabled"] = False
    elif change == "condition":
        rule["condition"] = {"op": "not", "item": {"op": "truthy", "input": "has_document"}}
    else:
        rule["action"] = "delete"
    await save(client, document)
    await drain(env[3])
    assert not any(method == "restrict_chat_member" for method, _ in env[2].calls)
    assert any(method == "delete_message" for method, _ in env[2].calls) is (change == "delete_only")
    async with env[1].sessions() as session:
        queued = (await session.scalars(select(Action).where(Action.kind == "rule_mute"))).all()
        assert queued and all(action.state == "cancelled" for action in queued)


@pytest.mark.parametrize("archive", [True, False])
async def test_edit_removing_file_cancels_queued_delete_and_mute(env, client, archive):
    await configure(client)
    async with env[1].transaction() as session:
        group = await session.get(Group, -1001)
        group.settings = {**group.settings, "archive_enabled": archive}
    incoming = document_message()
    await env[3].message(incoming, update_id=1)
    updated = {**incoming, "text": "已移除附件", "edit_date": incoming["date"] + 1}
    updated.pop("document")
    await env[3].message(updated, edited=True, update_id=2)
    await drain(env[3])
    assert not any(method in ("delete_message", "restrict_chat_member") for method, _ in env[2].calls)


@pytest.mark.parametrize("exemption", ["administrator", "whitelist"])
async def test_files_keep_existing_administrator_and_whitelist_exemptions(env, client, exemption):
    await configure(client)
    if exemption == "administrator":
        env[2].members[(-1001, 42)] = {"status": "administrator"}
    else:
        async with env[1].transaction() as session:
            session.add(Whitelist(group_id=-1001, user_id=42, moderation=True, verification=True))
    await env[3].message(document_message())
    await drain(env[3])
    assert not any(method in ("delete_message", "restrict_chat_member", "ban_chat_member") for method, _ in env[2].calls)


async def test_saved_empty_structure_rules_are_not_reseeded_from_public_configuration(env, client):
    document = await configure(client)
    structure(document)["rules"] = []
    await save(client, document)
    await env[3].message(document_message())
    await drain(env[3])
    assert not any(method in ("delete_message", "restrict_chat_member", "ban_chat_member") for method, _ in env[2].calls)


@pytest.mark.parametrize("condition", [
    {"op": "match", "input": "has_document", "pattern": "任意文字", "mode": "search"},
    {"op": "range", "input": "has_document", "minimum": 1},
])
def test_file_presence_is_a_boolean_not_a_text_or_numeric_field(condition):
    document = copy.deepcopy(published()["business_rules"])
    upload_rule(document)["condition"] = condition
    with pytest.raises(ValueError, match="字段"):
        validate_document(document)
