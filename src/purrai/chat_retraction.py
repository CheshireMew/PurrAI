"""Durable reply receipts and retraction when the direct target is deleted."""

import json

from sqlalchemy import func, or_, select

from purrai.models import Action, ArchivedMessage, ChatMessage, ChatTurn, now

# Telegram only permits deleting messages sent less than 48 hours ago. Allow
# the existing two-minute generation lifetime before forgetting a turn.
RECEIPT_RETENTION = 48 * 3600 + 120


def receipt(turn):
    try:
        value = json.loads(turn.response)
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def finish_receipt(turn):
    value = receipt(turn)
    turn.response = json.dumps({key: value[key] for key in ("sent_message_ids", "source_ids", "checkable_source_ids") if key in value})


async def source_deleted(session, group_id, message_id):
    return bool(await session.scalar(select(or_(
        select(ArchivedMessage.id).where(
            ArchivedMessage.group_id == group_id, ArchivedMessage.message_id == message_id,
            ArchivedMessage.deletion_state.in_(("deleted", "already_absent")),
        ).exists(),
        select(Action.id).where(
            Action.group_id == group_id, Action.kind == "delete", Action.state == "succeeded",
            Action.target_message_id == message_id,
            or_(Action.payload["chat_id"].as_integer().is_(None), Action.payload["chat_id"].as_integer() == group_id),
        ).exists(),
    ))))


async def retract_replies(session, group_id, message_id):
    turns = (await session.scalars(select(ChatTurn).where(
        ChatTurn.group_id == group_id, ChatTurn.sent_message_id.is_not(None),
        ChatTurn.created_at >= now() - RECEIPT_RETENTION,
        ChatTurn.message_id == message_id,
    ))).all()
    for turn in turns:
        await retract_turn(session, turn)


async def retract_turn(session, turn):
    from purrai.action_queue import enqueue

    saved = receipt(turn)
    # Legacy releases kept only the last receipt. Recover the preceding text
    # without expanding every other reply to the same deleted source again.
    identifiers = set(saved.get("sent_message_ids", [])) | {turn.sent_message_id}
    identifiers.update(await session.scalars(select(ChatMessage.message_id).where(
        ChatMessage.group_id == turn.group_id, ChatMessage.is_bot.is_(True),
        ChatMessage.reply_to_id == turn.message_id,
    )))
    for identifier in sorted(identifiers):
        action = await enqueue(session, "delete", f"cleanup:chat-reply:{turn.group_id}:{identifier}", turn.group_id,
                               payload={"message_id": identifier, "chat_turn_id": turn.id}, priority=0,
                               reason="原消息已确认删除，同步撤回机器人回复")
        if action.state == "cancelled":
            # A legacy indirect retraction may have been cancelled before the
            # direct target was deleted. Its receipt can now be used again.
            from purrai.deletion_tracking import track_deletion
            action.state, action.error, action.available_at, action.attempts = "pending", "", now(), 0
            await track_deletion(session, action)
    turn.state, turn.error = "retracting", "原消息已删除，正在撤回已发送回复"
    saved["sent_message_ids"] = sorted(identifiers)
    turn.response = json.dumps(saved)
    finish_receipt(turn)
    await retraction_result(session, turn.id)


async def retract_if_deleted(session, turn):
    # Old receipts can contain the message quoted by the person we replied to.
    # That earlier quote is context, not the target of our own Telegram reply.
    if await source_deleted(session, turn.group_id, turn.message_id):
        await retract_turn(session, turn)
        return True
    return False


async def prepare_retraction(session, action):
    turn = await session.get(ChatTurn, action.payload["chat_turn_id"])
    if turn and turn.group_id == action.group_id and await source_deleted(session, turn.group_id, turn.message_id):
        return True
    action.state, action.error = "cancelled", "直接被回复的消息未确认删除，取消关联撤回"
    if turn and turn.group_id == action.group_id and turn.state in ("retracting", "retraction_failed"):
        turn.state, turn.error = "done", ""
    return False


async def recover_retractions(db, batch_size=100):
    # Bound each writer transaction, while draining the entire startup snapshot.
    cutoff, cursor = now() - RECEIPT_RETENTION, 0
    async with db.sessions() as session:
        highwater = await session.scalar(select(func.max(ChatTurn.id))) or 0
    while cursor < highwater:
        async with db.transaction() as session:
            turns = (await session.scalars(select(ChatTurn).where(
                ChatTurn.id > cursor, ChatTurn.id <= highwater,
                ChatTurn.sent_message_id.is_not(None), ChatTurn.created_at >= cutoff,
            ).order_by(ChatTurn.id).limit(batch_size))).all()
            if not turns:
                return
            for turn in turns:
                await retract_if_deleted(session, turn)
            cursor = turns[-1].id


async def retraction_result(session, turn_id):
    turn = await session.get(ChatTurn, turn_id)
    if not turn or turn.state not in ("retracting", "retracted", "retraction_failed"):
        return
    identifiers = receipt(turn).get("sent_message_ids", [])
    if not identifiers:
        return
    keys = [f"cleanup:chat-reply:{turn.group_id}:{identifier}" for identifier in identifiers]
    actions = (await session.scalars(select(Action).where(Action.dedupe_key.in_(keys)))).all()
    if len(actions) == len(keys) and all(action.state == "succeeded" for action in actions):
        turn.state, turn.error = "retracted", "原消息已删除，关联回复已撤回"
    elif any(action.state in ("failed", "cancelled") for action in actions):
        turn.state, turn.error = "retraction_failed", "原消息已删除，部分回复撤回失败；请检查对应删除任务"


async def remember_receipt(session, turn, message_id, *, checkable_source_ids=()):
    saved = receipt(turn)
    saved["sent_message_ids"] = sorted(set(saved.get("sent_message_ids", [])) | {message_id})
    saved["source_ids"] = [turn.message_id]
    saved["checkable_source_ids"] = sorted(set(saved.get("checkable_source_ids", [])) | set(checkable_source_ids))
    turn.response = json.dumps(saved)
    await retract_if_deleted(session, turn)
