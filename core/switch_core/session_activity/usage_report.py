"""What an agent's session in a room has used, as `!usage` answers it.

Read from the turn rows its host reported: how full the provider's context
was as the last turn ended, the compactions the session made, and how much
it has worked. Nothing is kept for it beyond those rows, so what the rows'
retention has pruned is not counted.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from switch_core.bridges.collaboration.session.renderers import (
    format_duration,
    turn_state,
)
from switch_core.db.models import AgentSessionActivityItem
from switch_core.db.stores.session_activity_store import AgentSessionActivityStore
from switch_core.session_activity.bridge_turns import turn_view
from switch_core.sessions.contract import TURN_ENDED

NO_TURNS = "I haven't worked in this room yet, so there is nothing to report."

_COMPACTED_BY = {
    "auto": "by my provider",
    "manual": "on request",
    "early": "early, past my compaction threshold",
}


async def usage_report(
    session: AsyncSession, agent_id: str, room_id: str, now: datetime
) -> str:
    """The agent's own account of its session in `room_id`: the session its
    latest turn there ran in."""
    store = AgentSessionActivityStore()
    newest = await store.newest_turn_in_room(session, agent_id, room_id)
    if newest is None:
        return NO_TURNS
    turns = await store.turns_of_session(session, agent_id, newest.session_id)
    last = turns[-1]
    last_rows = await store.turn(session, agent_id, last.session_id, last.turn_id)
    return describe_usage(turns, last_rows, now)


def describe_usage(
    turns: list[AgentSessionActivityItem],
    last_rows: list[AgentSessionActivityItem],
    now: datetime,
) -> str:
    """`turns` are one session's turn rows, oldest first; `last_rows` every row
    of the newest of them."""
    lines = [_context_line(turns, now), _compaction_line(turns, now)]
    session_line = (
        f"**This session:** {len(turns)} {_plural(len(turns), 'turn')}, "
        f"the first {_ago(turns[0].created_at, now)}."
    )
    view = turn_view(last_rows)
    if view is not None:
        if view.ended:
            state = turn_state(
                view.items,
                view.turn,
                tool_detail=True,
                elapsed_seconds=view.elapsed_seconds(now),
            )
            session_line += f" Last turn, {_ago(view.row.updated_at, now)}: {state}"
        elif view.turn.status == "running":
            elapsed = view.elapsed_seconds(now) or 0
            session_line += f" Working now, for {format_duration(elapsed)} so far."
        else:
            session_line += " A turn is queued."
    lines.append(session_line)
    return "\n".join(line for line in lines if line)


def _context_line(turns: list[AgentSessionActivityItem], now: datetime) -> str:
    measured = next(
        (
            turn
            for turn in reversed(turns)
            if turn.status in TURN_ENDED and turn.context_used_tokens is not None
        ),
        None,
    )
    if measured is None or measured.context_used_tokens is None:
        return "**Context:** my provider hasn't said how full it is."
    used = token_count(measured.context_used_tokens)
    window = measured.context_window_tokens
    when = f"as my turn {_ago(measured.updated_at, now)} left it"
    if not window:
        return f"**Context:** {used} tokens, {when}."
    percent = round(100 * measured.context_used_tokens / window)
    return (
        f"**Context:** {used} of {token_count(window)} tokens ({percent}% full), "
        f"{when}."
    )


def _compaction_line(turns: list[AgentSessionActivityItem], now: datetime) -> str:
    made = [
        (turn, compaction) for turn in turns for compaction in turn.compactions or []
    ]
    if not made:
        return "**Compacted:** not yet in this session."
    turn, latest = made[-1]
    line = (
        f"**Compacted:** last {_ago(turn.updated_at, now)}, "
        f"{_COMPACTED_BY.get(latest['trigger'], latest['trigger'])}"
    )
    before, after = latest.get("tokens_before"), latest.get("tokens_after")
    if before is not None and after is not None:
        line += f" ({token_count(before)} → {token_count(after)})"
    line += "."
    if len(made) > 1:
        line += f" {len(made)} times in this session."
    return line


def token_count(tokens: int) -> str:
    """A token count as a reader skims it: 950, 12k, 1.2M."""
    if tokens < 1000:
        return str(tokens)
    if tokens < 999_500:
        return f"{round(tokens / 1000)}k"
    return f"{tokens / 1_000_000:.1f}".removesuffix(".0") + "M"


def _ago(when: datetime, now: datetime) -> str:
    seconds = max((now - when).total_seconds(), 0)
    if seconds < 60:
        return "just now"
    for unit, size in (("day", 86_400), ("hour", 3_600), ("minute", 60)):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {_plural(count, unit)} ago"
    raise AssertionError("unreachable")


def _plural(count: int, noun: str) -> str:
    return noun if count == 1 else f"{noun}s"
