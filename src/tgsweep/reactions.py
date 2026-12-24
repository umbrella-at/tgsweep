"""The search for my reactions in one chat, and what is remembered about the chat between searches.

Telegram cannot search for my reactions, so the history itself is read, from new messages to old ones.
What was read is remembered as stretches of message numbers, and the next search jumps over them. A reaction
can be put later on a message already read, so what was read while it was fresh is kept apart and read again.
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
GOES_ON_WITHIN = timedelta(days=1)  # a search cut short longer ago than this is not gone on with


def _merged(stretches: list[tuple]) -> list[tuple]:
    """In order, those that touch as one. What stands after the two numbers must be the same in both."""
    merged: list[tuple] = []
    for lo, hi, *on in sorted(stretches):
        if merged and lo <= merged[-1][1] + 1 and list(merged[-1][2:]) == on:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi), *on)
        else:
            merged.append((lo, hi, *on))
    return merged


@dataclass
class ChatReactions:
    """What the searches so far know about one chat. Numbers and dates only: this is what state.json holds."""

    read: list[tuple[int, int]] = field(default_factory=list)  # first and last message of what is never read again
    # Read while the messages were younger than the days of re-reading, and the date of that search: due once more.
    fresh: list[tuple[int, int, datetime]] = field(default_factory=list)
    found: set[int] = field(default_factory=set)  # messages with my reaction, not removed yet
    searched_on: datetime | None = None  # the last search that went through this chat to its end
    capped_at: datetime | None = None  # where the limit stopped that search, None when it did not

    def remember(self, first: int, last: int, on: datetime | None) -> None:
        """Messages first to last are read: for good, or with a date as fresh ones. An earlier date gives way."""
        around = [[(lo, min(hi, first - 1), was), (max(lo, last + 1), hi, was)] for lo, hi, was in self.fresh]
        self.fresh = [(lo, hi, was) for sides in around for lo, hi, was in sides if lo <= hi]
        if on is None:
            self.read = _merged([*self.read, (first, last)])
        else:
            self.fresh = _merged([*self.fresh, (first, last, on)])

    def not_due(self, msg_id: int, since: datetime | None) -> tuple[int, datetime | None] | None:
        """The stretch with this message, when it is to be jumped over: its first message and its date, if any.

        That is what was read for good and, with `since`, also the fresh ones read since then.
        """
        for lo, hi in self.read:
            if lo <= msg_id <= hi:
                return lo, None
        for lo, hi, on in self.fresh:
            if lo <= msg_id <= hi and since is not None and on >= since:
                return lo, on
        return None

    def is_fresh(self, msg_id: int) -> bool:
        return any(lo <= msg_id <= hi for lo, hi, _ in self.fresh)

    def as_json(self) -> dict[str, Any]:
        return {
            "read": [list(stretch) for stretch in self.read],
            "fresh": [[lo, hi, on.isoformat()] for lo, hi, on in self.fresh],
            "found": sorted(self.found),
            "searched": _text(self.searched_on),
            "capped": _text(self.capped_at),
        }

    @classmethod
    def from_json(cls, data: Any) -> ChatReactions | None:
        """None for anything as_json did not write: the chat is then searched like a new one."""
        try:
            read = [(lo, hi) for lo, hi in data["read"]]
            fresh = [(lo, hi, moment(on)) for lo, hi, on in data["fresh"]]
            found = set(data["found"])
            searched_on, capped_at = (None if data[key] is None else moment(data[key]) for key in ("searched", "capped"))
        except (KeyError, TypeError, ValueError):
            return None
        stretches = [stretch[:2] for stretch in [*read, *fresh]]
        if any(type(n) is not int for n in [*found, *(n for stretch in stretches for n in stretch)]):
            return None
        if any(lo > hi for lo, hi in stretches):
            return None
        return cls(_merged(read), _merged(fresh), found, searched_on, capped_at)


def moment(text: str) -> datetime:
    """A date as it stands in state.json. ValueError without a time zone: it could not be compared."""
    date = datetime.fromisoformat(text)
    if date.tzinfo is None:
        raise ValueError(text)
    return date


def _text(date: datetime | None) -> str | None:
    return None if date is None else date.isoformat()


@dataclass(frozen=True)
class CutSearch:
    """A search that has not come to its end: when it began and what it was asked for."""

    began: datetime
    depth: int  # Policy.reactions_window_days
    retention: int

    def goes_on(self, now: datetime, depth: int, retention: int) -> bool:
        """A search for the same within a day does not read again what this one has read."""
        return timedelta(0) <= now - self.began < GOES_ON_WITHIN and (depth, retention) == (self.depth, self.retention)

    def as_json(self) -> dict[str, Any]:
        return {"began": self.began.isoformat(), "depth": self.depth, "retention": self.retention}

    @classmethod
    def from_json(cls, data: Any) -> CutSearch | None:
        """None for anything as_json did not write: the next search is then one of its own."""
        try:
            return cls(moment(data["began"]), data["depth"], data["retention"])
        except (KeyError, TypeError, ValueError):
            return None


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
    goes_on_from: datetime | None = None,
    save: Callable[[], None] = lambda: None,
    sleep: Sleep = asyncio.sleep,
    max_retries: int = 10,
    on_read: Callable[[int], None] | None = None,
) -> ReactionScan:
    """Find messages older than cutoff, and not older than window_start (None: of any age), with my reaction.

    Reads what `known` does not have as read for good. A message younger than `recheck` is remembered as
    fresh, so a later search reads it once more. `cap` limits the messages read, except for the fresh ones
    that are still that young. `goes_on_from` is the start of the search cut short that this one finishes:
    what was read since then is not read again. `known` changes on the way: after every `save_every`
    messages the part read is added to it and `save` is called, so a search cut short goes on from there.
    A FloodWait goes on from the last message handled.
    """
    if goes_on_from is None:
        resumed = bool(known.read or known.fresh)
    else:  # the part read before the cut is no earlier check of the chat
        resumed = known.searched_on is not None
        if resumed and known.searched_on >= goes_on_from:
            ids = await _found_earlier(client, entity, known, known.found, cutoff, window_start, sleep=sleep)
            save()
            return ReactionScan(sorted(ids), False, known.capped_at)
    settled = now - recheck  # what is older than this is read for the last time
    fresh_found: set[int] = set()  # found by this search
    mine: list[int] = []  # the same, but only since the last save
    short: list[int] = []
    stretches: list[tuple[int, int, datetime | None]] = []  # read since the last save, newest first
    last: int | None = None  # the last message handled, or the start of the stretch jumped over
    last_date: datetime | None = None
    capped_at: datetime | None = None
    read = new = part = attempt = 0

    def handled(msg_id: int, first: int, on: datetime | None) -> None:
        """Everything from the last message handled down to `first` is done; no message stands above msg_id."""
        nonlocal last
        top = msg_id if last is None else last - 1
        if stretches and stretches[-1][0] == last and stretches[-1][2] == on:
            stretches[-1] = (first, stretches[-1][1], on)
        else:
            stretches.append((first, top, on))
        last = first

    async def keep_part() -> None:
        nonlocal part
        found = {*mine, *await _mine_among(client, entity, short, sleep=sleep)}
        fresh_found.update(found)
        known.found |= found
        for first, top, on in stretches:
            known.remember(first, top, on)
        mine.clear()
        short.clear()
        stretches.clear()
        part = 0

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
                    break
                jump = known.not_due(msg.id, goes_on_from)
                if jump is not None:
                    handled(msg.id, *jump)
                    last_date = None
                    go_on = True
                    break
                still_fresh = msg.date >= settled
                if not (still_fresh and known.is_fresh(msg.id)):
                    if cap is not None and new >= cap:
                        capped_at = last_date or msg.date
                        break
                    new += 1
                handled(msg.id, msg.id, now if still_fresh else None)
                last_date = msg.date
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
    known.searched_on, known.capped_at = now, capped_at
    save()
    earlier = await _found_earlier(client, entity, known, known.found - fresh_found, cutoff, window_start, sleep=sleep)
    save()
    return ReactionScan(sorted(fresh_found | earlier), resumed, capped_at)


async def _found_earlier(
    client, entity, known: ChatReactions, ids: set[int], cutoff: datetime, window_start: datetime | None, *, sleep: Sleep
) -> set[int]:
    """Those of the chosen age among reactions found before. One that is gone by now, or its message, is forgotten."""
    there = await _still_there(client, entity, sorted(ids), sleep=sleep)
    known.found -= ids - there.keys()
    return {i for i, date in there.items() if date < cutoff and (window_start is None or date >= window_start)}
