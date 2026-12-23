"""Choose one owner for a message's advertising verdict and optional chat reply."""
from sqlalchemy import select

from purrai.chat_participation import followup_ids
from purrai.chat_state import proactive_timing, session_state
from purrai.models import AdvertisementReview, ChatMessage, ChatTurn, Group, now
from purrai.schemas import GroupSettings


def shared_review(review, message_id):
    return bool(review and review.message_id == message_id and review.state in ("pending", "requesting")
                and review.message.get("_chat_turn_id"))


async def chat_can_start(session, turn, telegram):
    if turn.available_at > now():
        return False
    _, state = await session_state(session, turn.group_id, turn.topic_id)
    if state.get("blocked_until", 0) > now():
        return False
    if turn.direct:
        return True
    group = await session.get(Group, turn.group_id)
    if not group:
        return False
    cfg = GroupSettings.model_validate(group.settings)
    if not cfg.chat_enabled or not cfg.chat_proactive:
        return False
    _, _, ordinary_at, followup_at = await proactive_timing(session, turn.group_id, cfg)
    timestamp = now()
    if timestamp < min(ordinary_at, followup_at):
        return False
    if timestamp >= max(ordinary_at, followup_at):
        return True
    target = await session.scalar(select(ChatMessage).where(
        ChatMessage.group_id == turn.group_id, ChatMessage.message_id == turn.message_id,
    ))
    if not target:
        return False
    followup = bool(await followup_ids(session, [target], cfg, telegram))
    return (followup_at if followup else ordinary_at) <= timestamp


async def finish_routing(db, message, telegram):
    async with db.transaction() as session:
        reviews = (await session.scalars(select(AdvertisementReview).where(
            AdvertisementReview.group_id == message["chat"]["id"],
            AdvertisementReview.message_id == message["message_id"], AdvertisementReview.state == "pending",
        ))).all()
        for review in reviews:
            if not review.message.get("_chat_routing"):
                continue
            payload = {key: value for key, value in review.message.items() if key != "_chat_routing"}
            turn = await session.scalar(select(ChatTurn).where(
                ChatTurn.group_id == review.group_id, ChatTurn.message_id == review.message_id,
                ChatTurn.state == "pending", ChatTurn.review_only.is_(False),
            ))
            if turn and await chat_can_start(session, turn, telegram):
                payload["_chat_turn_id"] = turn.id
            review.message = payload


async def recover_routing(session, *, startup_before=None):
    rows = (await session.scalars(select(AdvertisementReview).where(
        AdvertisementReview.state.in_(("pending", "requesting")),
        AdvertisementReview.message["_chat_turn_id"].as_integer().is_not(None)
        | AdvertisementReview.message["_chat_routing"].as_boolean().is_(True),
    ))).all()
    for review in rows:
        if review.message.get("_chat_routing"):
            if startup_before is None or review.created_at >= startup_before:
                continue
        turn = await session.get(ChatTurn, review.message.get("_chat_turn_id")) if review.message.get("_chat_turn_id") else None
        if turn and turn.state in ("generating", "sending"):
            continue
        if turn and turn.state == "pending":
            if turn.available_at <= now():
                continue
            # Chat pacing or a retry was scheduled after routing. Keep the local
            # evidence and the review's own retry time, and relinquish only ownership.
            review.message = {key: value for key, value in review.message.items() if key != "_chat_turn_id"}
            continue
        review.message = {key: value for key, value in review.message.items() if key not in ("_chat_routing", "_chat_turn_id")}
        review.state, review.available_at, review.local_after = "pending", now(), 0
