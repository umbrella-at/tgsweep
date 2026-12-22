"""The search for my reactions in one chat, and what is remembered about the chat between searches.

Telegram cannot search for my reactions, so the history itself is read, from new messages to old ones.
What was read is remembered as stretches of message numbers, and the next search jumps over them. A reaction
can be put later on a message already read, so messages that were fresh at the last check are read again.
Reactions found and not removed yet are remembered too: the next search offers them without reading the
history again.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from telethon import errors
from telethon.tl import functions, types

from .net import flood_retry

Sleep = Callable[[float], Awaitable[None]]
REQUEST_CHUNK = 100  # messages in one request by number


@dataclass
class ChatReactions:
    """What the searches so far know about one chat. Numbers and dates only: this is what state.json holds.

    checked_on: every message in `read` that was older than the days of re-reading on this date has been
    looked at for the last time. The younger ones are read again by the next search.
    """

    read: list[tuple[int, int]] = field(default_factory=list)  # first and last message of each stretch, in order
    checked_on: datetime | None = None  # None: nothing was read yet
    found: set[int] = field(default_factory=set)  # messages with my reaction, not removed yet

    def add_read(self, first: int, last: int) -> None:
        """Stretches that touch become one."""
        merged: list[tuple[int, int]] = []
        for lo, hi in sorted([*self.read, (first, last)]):
            if merged and lo <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
            else:
                merged.append((lo, hi))
        self.read = merged

    def start_of_read(self, msg_id: int) -> int | None:
        """The first message of the stretch this message is in, None when it was not read yet."""
        return next((lo for lo, hi in self.read if lo <= msg_id <= hi), None)

    def as_json(self) -> dict[str, Any]:
        return {
            "read": [list(stretch) for stretch in self.read],
            "checked": self.checked_on.isoformat() if self.checked_on else None,
            "found": sorted(self.found),
        }

    @classmethod
    def from_json(cls, data: Any) -> ChatReactions | None:
        """None for anything as_json did not write: the chat is then searched like a new one."""
        try:
            stretches = [(lo, hi) for lo, hi in data["read"]]
            found = set(data["found"])
            checked_on = None if data["checked"] is None else datetime.fromisoformat(data["checked"])
        except (KeyError, TypeError, ValueError):
            return None
        if any(type(n) is not int for n in [*found, *(n for stretch in stretches for n in stretch)]):
            return None
        if checked_on is None and stretches or checked_on is not None and checked_on.tzinfo is None:
            return None
        known = cls(checked_on=checked_on, found=found)
        for lo, hi in stretches:
            if lo > hi:
                return None
            known.add_read(lo, hi)
        return known


@dataclass
class ReactionScan:
    """What the search of one chat has to offer and where it stopped."""

    ids: list[int]  # messages of the chosen age with my reaction, oldest first
    resumed: bool  # an earlier search had read a part of this chat
    capped_at: datetime | None  # the limit ended the search: reactions are checked only from this date on


def has_my_reaction(reactions) -> bool:
    """A paid reaction does not count: Telegram does not give Stars back, so it cannot be removed."""
    return any(
        rc.chosen_order is not None and not isinstance(rc.reaction, types.ReactionPaid)
        for rc in (getattr(reactions, "results", None) or [])
    )


def is_short_form(reactions) -> bool:
    """Telegram may leave out whose the reactions are (min): then they are asked for separately."""
    return bool(getattr(reactions, "min", False) and reactions.results)


async def _mine_among(client, entity, ids: list[int], *, sleep: Sleep) -> set[int]:
    """Which of the messages given in the short form carry my reaction."""
    mine: set[int] = set()
    for n in range(0, len(ids), REQUEST_CHUNK):
        chunk = ids[n : n + REQUEST_CHUNK]
        result = await flood_retry(
            lambda: client(functions.messages.GetMessagesReactionsRequest(peer=entity, id=chunk)), sleep=sleep
        )
        for upd in getattr(result, "updates", []) or []:
            if isinstance(upd, types.UpdateMessageReactions) and has_my_reaction(upd.reactions):
                mine.add(upd.msg_id)
    return mine


async def _still_there(client, entity, ids: list[int], *, sleep: Sleep) -> dict[int, datetime]:
    """The messages, of those found earlier, that still carry my reaction, with their dates."""
    dates: dict[int, datetime] = {}
    for n in range(0, len(ids), REQUEST_CHUNK):
        chunk = ids[n : n + REQUEST_CHUNK]
        fetched = await flood_retry(lambda: client.get_messages(entity, ids=chunk), sleep=sleep)
        messages = [m for m in fetched if m is not None and not isinstance(m, types.MessageEmpty)]
        short = [m.id for m in messages if is_short_form(getattr(m, "reactions", None))]
        mine = await _mine_among(client, entity, short, sleep=sleep)
        mine |= {m.id for m in messages if has_my_reaction(getattr(m, "reactions", None))}
        dates |= {m.id: m.date for m in messages if m.id in mine}
    return dates


async def scan_reactions(
    client,
    entity,
    known: ChatReactions,
    *,
    now: datetime,
    cutoff: datetime,
    window_start: datetime | None,
    recheck: timedelta,
    cap: int | None,
    save_every: int,
    save: Callable[[], None] = lambda: None,
    sleep: Sleep = asyncio.sleep,
    max_retries: int = 10,
    on_read: Callable[[int], None] | None = None,
) -> ReactionScan:
    """Find messages older than cutoff, and not older than window_start (None: of any age), with my reaction.

    Reads what `known` does not have as read, and again what was at most `recheck` old at its last check.
    The rest is jumped over. `cap` limits the messages read for the first time. `known` changes on the way:
    after every `save_every` messages the part read is added to it and `save` is called, so a search cut
    short goes on from there. A FloodWait goes on from the last message handled.
    """
    resumed = bool(known.read)
    # Not later than cutoff + recheck: messages fresher than cutoff are not read now, and with a later
    # date the next search would take them for checked.
    checked_now = min(now, cutoff + recheck)
    if known.checked_on is None:
        known.checked_on = checked_now
    settled = known.checked_on - recheck  # what was read and is older than this is not read again
    fresh: set[int] = set()  # found by this search
    mine: list[int] = []  # the same, but only since the last save
    short: list[int] = []
    top: int | None = None  # the newest message of the part not saved yet
    last: int | None = None  # the last message handled, or the start of the stretch jumped over
    last_date: datetime | None = None
    ended_at: datetime | None = None  # date of the first message left unread, None at the end of the history
    capped_at: datetime | None = None
    read = new = part = attempt = 0

    async def keep_part() -> None:
        nonlocal top, part
        found = {*mine, *await _mine_among(client, entity, short, sleep=sleep)}
        fresh.update(found)
        known.found |= found
        if last is not None:
            known.add_read(last, top)
        mine.clear()
        short.clear()
        top, part = last, 0  # the next part starts where this one ended, so the two stretches touch

    while True:
        go_on = False  # the walk was left on purpose and starts again after `last`
        try:
            async for msg in client.iter_messages(
                entity, **({"offset_date": cutoff} if last is None else {"offset_id": last})
            ):
                attempt = 0  # the waits are counted in a row: a long history may ask for many
                if msg.date >= cutoff:
                    continue
                if window_start is not None and msg.date < window_start:
                    ended_at = msg.date
                    break
                start = known.start_of_read(msg.id)
                if start is not None and msg.date < settled:
                    top, last, last_date = start if top is None else top, start, None
                    go_on = True
                    break
                if start is None:
                    if cap is not None and new >= cap:
                        ended_at, capped_at = msg.date, last_date or msg.date
                        break
                    new += 1
                top, last, last_date = msg.id if top is None else top, msg.id, msg.date
                reactions = getattr(msg, "reactions", None)
                if has_my_reaction(reactions):
                    mine.append(msg.id)
                elif is_short_form(reactions):
                    short.append(msg.id)
                read += 1
                part += 1
                if on_read is not None:
                    on_read(read)
                if part >= save_every:
                    go_on = True
                    break
        except errors.FloodWaitError as exc:
            attempt += 1
            if attempt > max_retries:
                raise
            await sleep(exc.seconds + 1)
            continue
        if not go_on:
            break
        if part >= save_every:  # not inside the walk: its waits are counted apart from the waits of the walk
            await keep_part()
            save()
    await keep_part()
    # The date moves only when everything that waited for another look got it. Otherwise (the window or the
    # cap came first) a later date would leave the rest of it out of the next search.
    if ended_at is None or ended_at < settled:
        known.checked_on = max(known.checked_on, checked_now)
    save()

    ids = set(fresh)
    earlier = sorted(known.found - fresh)
    if earlier:  # the reaction may be gone by now, and so may the message
        there = await _still_there(client, entity, earlier, sleep=sleep)
        known.found -= set(earlier) - set(there)
        ids |= {i for i, date in there.items() if date < cutoff and (window_start is None or date >= window_start)}
        save()
    return ReactionScan(sorted(ids), resumed, capped_at)
