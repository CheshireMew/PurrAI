"""Observation ends only after both tenure and valid text participation."""

from purrai.media_gate import text_count_before
from purrai.models import now


async def under_observation(session, group, member, message):
    entered = (member.passed_at or member.joined_at) if member else 0
    if not entered:
        return False
    minimum = group.settings.get("newcomer_messages", 3)
    if now() - entered < group.settings["newcomer_seconds"]:
        return True
    return bool(minimum and await text_count_before(session, message, minimum) < minimum)
