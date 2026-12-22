"""Cleanup of the owner's own messages, comments and reactions.

The caller builds a plan, the owner picks chats, and only then apply_in_batches (or apply_plan
for one batch) runs. delete_own() is the single place that calls delete_messages; a static test
enforces that.
"""

from __future__ import annotations

import asyncio
import dataclasses
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable, NamedTuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from telethon import errors, utils
from telethon.tl import functions, types

from . import guards, i18n
from .errors import ConfigError
from .journal import Journal
from .net import SESSION_LOST_ERRORS, flood_retry, linked_chat

Sleep = Callable[[float], Awaitable[None]]
ShouldStop = Callable[[], bool]
# Called with the number of items just handled: a chunk of messages, or one reaction.
Progress = Callable[[int], None]


def _never() -> bool:
    return False


PLAN_TTL = timedelta(minutes=15)
# A plan the daily check sends: the owner may see it hours later, and nothing goes without their ticks.
OFFER_TTL = timedelta(hours=12)
DELETE_CHUNK = 100


class PlanExpired(Exception):
    """The plan is older than PLAN_TTL when deletion was about to start."""


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    older_than_days: int = Field(default=2, ge=0)
    # Kept only so that old policy files still load: private chats are never cleaned.
    include_dms: bool = False
    include_comments: bool = True
    include_reactions: bool = True
    reactions_window_days: int = Field(default=90, ge=1)
    # The next searches read again the messages that were at most this old at the last check of the chat:
    # a reaction can be put later on a message that was already read.
    reactions_recheck_days: int = Field(default=14, ge=0)
    reactions_scan_cap: int = Field(default=20000, ge=100)  # new messages read in one chat by one search
    include: list[int] = Field(default_factory=list)
    exclude: list[int] = Field(default_factory=list)
    # Test mode: when not empty, nothing outside these chat ids is ever touched.
    only: list[int] = Field(default_factory=list)
    # Per-run limits keep a first cleanup of years of history from becoming a burst of requests:
    # the rest is picked up by the next runs.
    # Batch sizes: apply_in_batches goes through everything confirmed, this many at a time.
    max_messages_per_run: int = Field(default=1000, ge=1)
    max_reactions_per_run: int = Field(default=300, ge=0)
    pause_s: float = Field(default=4.0, ge=0)  # between delete requests (a chunk of up to 100 or one reaction)

    @model_validator(mode="after")
    def _zero_only_in_test_mode(self) -> "Policy":
        if self.include_dms:
            raise ValueError("include_dms: private chats are never cleaned, remove the line or set it to false")
        if self.older_than_days == 0 and not self.only:
            raise ValueError("older_than_days: 0 is allowed only together with the 'only' test list")
        return self

    @property
    def searches_reactions(self) -> bool:
        """A zero reaction batch means reactions stay: they are not even searched, so none is confirmed in vain."""
        return self.include_reactions and self.max_reactions_per_run > 0

    def effective_retention(self, bot_choice: int) -> int:
        """In test mode the policy value wins over the retention the owner picked."""
        return self.older_than_days if self.only else bot_choice


def load_policy(path: Path) -> Policy:
    if not path.exists():
        return Policy()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return Policy(**data)
    except (yaml.YAMLError, TypeError, ValidationError) as exc:
        raise ConfigError(f"{path} is invalid: {exc}") from None


# --- selection ---------------------------------------------------------------


def skip_reason(entity, me_id: int, policy: Policy) -> str | None:
    """None if the chat is a cleanup target, otherwise the reason it is skipped."""
    if guards.is_saved_messages(entity, me_id) or guards.is_service_chat(entity) or guards.is_secret_chat(entity):
        return "forbidden"
    chat_id = guards.peer_id(entity)
    if policy.only and chat_id not in policy.only:
        return "not_in_only"
    if chat_id in policy.exclude:
        return "excluded"
    kind = guards.chat_kind(entity)
    if kind in ("dm", "bot", "monoforum"):
        return "dm"
    if kind == "other":
        return "unsupported"
    included = chat_id in policy.include
    if kind == "broadcast" and not included:
        return "broadcast"
    if guards.is_creator(entity) and not included:
        return "creator"
    return None


# --- plan --------------------------------------------------------------------


@dataclass
class ScanStats:
    """How long the search took and where the time went. Counts only, no titles or texts."""

    dialogs: int = 0
    chats: int = 0
    own_found: int = 0
    history_read: int = 0  # messages read by the reaction scan
    flood_waits: int = 0  # waits Telegram asked for that reached tgsweep (short ones Telethon sleeps itself)
    flood_wait_s: float = 0.0
    seconds_dialogs: float = 0.0
    seconds_messages: float = 0.0
    seconds_reactions: float = 0.0

    @property
    def seconds(self) -> float:
        return self.seconds_dialogs + self.seconds_messages + self.seconds_reactions

    def as_log(self) -> str:
        return (
            f"{self.seconds:.0f}s: dialogs {self.dialogs} ({self.seconds_dialogs:.0f}s), "
            f"own messages {self.own_found} in {self.chats} chats ({self.seconds_messages:.0f}s), "
            f"reaction scan read {self.history_read} ({self.seconds_reactions:.0f}s), "
            f"flood waits {self.flood_waits} ({self.flood_wait_s:.0f}s)"
        )


@dataclass
class ScanProgress:
    """What the search is doing right now, for a status line."""

    phase: str  # dialogs, messages, reactions, waiting
    chat: int = 0  # 1-based index of the chat being scanned
    chats: int = 0
    title: str = ""
    read: int = 0  # dialogs listed, or messages read in this chat and phase
    found: int = 0  # own messages found so far, all chats
    wait_s: float = 0.0


@dataclass
class Target:
    entity: object
    chat_id: int
    title: str
    kind: str  # dm, bot, group, megagroup, broadcast, comments
    message_ids: list[int] = field(default_factory=list)
    reaction_ids: list[int] = field(default_factory=list)
    reaction_scan_to: int | None = None
    # The cap ended the reaction scan at a message of this date, and messages after it were not checked.
    reactions_capped_at: datetime | None = None
    # A reaction in this chat could not be removed earlier in this deletion: the scan position stays
    # where it was, so the next search finds that reaction again. Carried over when a stopped run goes on.
    scan_held: bool = False


@dataclass
class Plan:
    plan_id: str
    created_at: datetime
    retention_days: int
    cutoff: datetime
    targets: list[Target]
    skipped: list[tuple[int, str, str]] = field(default_factory=list)
    deferred_messages: int = 0  # over the per-run limit, left for the next runs
    deferred_reactions: int = 0
    # Where the reaction search looked, for the owner to know what it left out.
    resumed_chats: int = 0  # chats read from their saved position, not the whole window
    quiet_discussions: int = 0  # discussions with none of my comments: reactions there are not searched
    refused_discussions: int = 0  # discussions whose history Telegram refused
    ttl: timedelta = PLAN_TTL
    stats: ScanStats = field(default_factory=lambda: ScanStats())

    @property
    def expires_at(self) -> datetime:
        return self.created_at + self.ttl

    def expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    @property
    def messages(self) -> int:
        return sum(len(t.message_ids) for t in self.targets if t.kind != "comments")

    @property
    def comments(self) -> int:
        return sum(len(t.message_ids) for t in self.targets if t.kind == "comments")

    @property
    def reactions(self) -> int:
        return sum(len(t.reaction_ids) for t in self.targets)

    @property
    def total(self) -> int:
        return self.messages + self.comments + self.reactions


async def collect_own_ids(
    client, entity, cutoff: datetime, *, sleep: Sleep, by_out: bool = False, max_retries: int = 10,
    on_read: Callable[[int], None] | None = None,
) -> list[int]:
    """Ids of my regular messages older than cutoff. After FloodWait the search resumes below the oldest id seen.

    Only ids are kept, so a chat with a hundred thousand of my messages fits in a small memory limit.
    Channel posts carry no sender, so for a channel (by_out) the whole older history is read and
    only posts with the outgoing flag are kept instead of asking the server to filter by sender.
    """
    ids: set[int] = set()
    last: int | None = None
    attempt = 0
    while True:
        kwargs: dict = {"offset_date": cutoff}
        if not by_out:
            kwargs["from_user"] = "me"
        if last is not None:
            kwargs["offset_id"] = last
        try:
            async for msg in client.iter_messages(entity, **kwargs):
                last = msg.id if last is None else min(last, msg.id)
                if isinstance(msg, types.Message) and msg.date < cutoff and (msg.out or not by_out):
                    ids.add(msg.id)
                    if on_read is not None:
                        on_read(len(ids))
            return sorted(ids)
        except errors.FloodWaitError as exc:
            attempt += 1
            if attempt > max_retries:
                raise
            await sleep(exc.seconds + 1)


def _has_my_reaction(reactions) -> bool:
    return bool(reactions and any(rc.chosen_order is not None for rc in (reactions.results or [])))


class ScanPosition(NamedTuple):
    """How far the reactions of a chat are checked: up to this message, as of the search on this date."""

    msg_id: int
    checked_on: datetime | None = None  # None: not known, then the date of the message itself stands for it


@dataclass
class ReactionScan:
    """What the reaction scan of one chat found and how far it got."""

    ids: list[int]  # messages with my reaction, oldest first
    # Everything up to this message is checked. Before the saved position only when the scan did not reach
    # it: then neither the position nor the date of the check moves (see advance).
    checked_to: int | None
    resumed: bool  # started from the saved position, not from the window
    capped_at: datetime | None  # date of the last message read when the cap left older-than-cutoff ones unread


async def _date_at(client, entity, position: int, *, sleep: Sleep, max_retries: int) -> datetime | None:
    """The date of the message at this position, or of the nearest one before it when that one is gone."""

    async def read() -> datetime | None:
        async for msg in client.iter_messages(entity, limit=1, offset_id=position + 1):
            return msg.date
        return None

    return await flood_retry(read, sleep=sleep, max_retries=max_retries)


async def scan_reactions(
    client,
    entity,
    *,
    position: int | None,
    checked_on: datetime | None,
    recheck: timedelta,
    window_start: datetime,
    cutoff: datetime,
    cap: int,
    sleep: Sleep,
    max_retries: int = 10,
    on_read: Callable[[int], None] | None = None,
) -> ReactionScan:
    """Find messages older than cutoff that carry my reaction.

    Streams the history in ascending order and keeps only ids; after FloodWait it resumes from the last id seen.
    position is the last message an earlier scan checked, checked_on the date of that scan. Messages that were
    at most `recheck` old then are read again. When the position itself was older, the scan starts right
    after it: a later start would leave a gap nobody has read. Only messages after the position count towards
    the cap, or a busy chat would spend it on the part read again and never move on.
    """
    start: dict = {"offset_date": window_start}
    if position is not None:
        start = {"min_id": position}
        reached = await _date_at(client, entity, position, sleep=sleep, max_retries=max_retries)
        if reached is not None:
            since = (checked_on or reached) - recheck
            if since <= reached:
                start = {"offset_date": since}
    mine: set[int] = set()
    need_full: list[int] = []
    last: int | None = None
    last_date: datetime | None = None
    capped_at: datetime | None = None
    reached_position = True
    read = new = 0
    attempt = 0
    while True:
        try:
            async for msg in client.iter_messages(entity, reverse=True, **(start if last is None else {"min_id": last})):
                if msg.date >= cutoff:
                    reached_position = position is None or msg.id > position
                    break
                if position is None or msg.id > position:
                    if new >= cap:
                        capped_at = last_date
                        break
                    new += 1
                read += 1
                last, last_date = msg.id, msg.date
                if on_read is not None:
                    on_read(read)
                reactions = getattr(msg, "reactions", None)
                if _has_my_reaction(reactions):
                    mine.add(msg.id)
                elif reactions is not None and getattr(reactions, "min", False) and reactions.results:
                    need_full.append(msg.id)
            break
        except errors.FloodWaitError as exc:
            attempt += 1
            if attempt > max_retries:
                raise
            await sleep(exc.seconds + 1)
    for n in range(0, len(need_full), 100):
        chunk = need_full[n : n + 100]
        result = await flood_retry(
            lambda: client(functions.messages.GetMessagesReactionsRequest(peer=entity, id=chunk)), sleep=sleep
        )
        for upd in getattr(result, "updates", []) or []:
            if isinstance(upd, types.UpdateMessageReactions) and _has_my_reaction(upd.reactions):
                mine.add(upd.msg_id)
    if position is not None and reached_position:
        last = max(last or position, position)  # the message at the position may be gone, or nothing is new
    return ReactionScan(sorted(mine), last, resumed=position is not None, capped_at=capped_at)


async def build_plan(
    client,
    me_id: int,
    policy: Policy,
    *,
    retention_days: int,
    now: datetime,
    reaction_state: dict[str, ScanPosition],
    sleep: Sleep = asyncio.sleep,
    progress: Callable[[ScanProgress], None] | None = None,
    on_checked: Callable[[Target], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Plan:
    """progress gets a ScanProgress on every step of the search; the plan carries ScanStats.

    on_checked gets every chat as soon as its reactions are checked: a search cut short later keeps it.
    """
    cutoff = now - timedelta(days=retention_days)
    window_start = now - timedelta(days=policy.reactions_window_days)
    targets: dict[int, Target] = {}
    skipped: list[tuple[int, str, str]] = []
    stats = ScanStats()
    resumed_chats = quiet_discussions = refused_discussions = 0
    current = ScanProgress("dialogs")

    def tell(**changes) -> None:
        nonlocal current
        current = dataclasses.replace(current, **changes)
        if progress is not None:
            progress(current)

    async def waited(seconds: float) -> None:
        """Every FloodWait that reaches tgsweep sleeps through here: counted, and shown while it lasts."""
        stats.flood_waits += 1
        stats.flood_wait_s += seconds
        phase = current.phase
        tell(phase="waiting", wait_s=seconds)
        await sleep(seconds)
        tell(phase=phase, wait_s=0.0)

    started = clock()
    tell()
    async for dialog in client.iter_dialogs():
        stats.dialogs += 1
        tell(read=stats.dialogs)
        entity = dialog.entity
        chat_id = guards.peer_id(entity)
        kind = guards.chat_kind(entity)
        reason = skip_reason(entity, me_id, policy)
        # The discussion group decides for itself through skip_reason, including the 'only' list.
        wanted = policy.include_comments and reason not in ("excluded", "forbidden")
        if kind == "broadcast" and wanted and guards.may_have_discussion(entity):
            _, linked = await linked_chat(client, entity, sleep=waited)
            if linked is not None:
                linked_id = guards.peer_id(linked)
                linked_reason = skip_reason(linked, me_id, policy)
                if linked_reason is None and linked_id not in targets:
                    targets[linked_id] = Target(linked, linked_id, guards.display_title(entity), "comments")
                elif linked_reason is not None:
                    skipped.append((linked_id, guards.display_title(linked), linked_reason))
        if reason is not None:
            skipped.append((chat_id, guards.display_title(entity), reason))
            continue
        existing = targets.get(chat_id)
        if existing is not None:
            existing.kind = kind
            existing.title = guards.display_title(entity)
        else:
            targets[chat_id] = Target(entity, chat_id, guards.display_title(entity), kind)

    stats.seconds_dialogs = clock() - started
    stats.chats = len(targets)
    for index, target in enumerate(targets.values(), start=1):
        tell(phase="messages", chat=index, chats=len(targets), title=target.title, read=0)
        began = clock()
        found_before = stats.own_found
        target.message_ids = await collect_own_ids(
            client, target.entity, cutoff, sleep=waited, by_out=target.kind == "broadcast",
            on_read=lambda n: tell(read=n, found=found_before + n),
        )
        stats.own_found += len(target.message_ids)
        stats.seconds_messages += clock() - began
        # Not "broadcast": reactions on channel posts are not searched.
        if policy.searches_reactions and target.kind in ("group", "megagroup", "dm", "bot", "monoforum", "comments"):
            saved = reaction_state.get(str(target.chat_id))
            # Reading every discussion would add close to an hour with dozens of channels.
            if target.kind == "comments" and not target.message_ids and saved is None:
                quiet_discussions += 1
                continue
            tell(phase="reactions", read=0, found=stats.own_found)
            began = clock()
            read_before = stats.history_read

            def on_scanned(n: int) -> None:
                stats.history_read = read_before + n
                tell(read=n)

            try:
                scan = await scan_reactions(
                    client,
                    target.entity,
                    position=saved.msg_id if saved else None,
                    checked_on=saved.checked_on if saved else None,
                    recheck=timedelta(days=policy.reactions_recheck_days),
                    window_start=window_start,
                    cutoff=cutoff,
                    cap=policy.reactions_scan_cap,
                    sleep=waited,
                    on_read=on_scanned,
                )
            except (errors.FloodWaitError, *SESSION_LOST_ERRORS):
                raise
            except errors.RPCError:
                if target.kind != "comments":
                    raise
                refused_discussions += 1  # its comments stay in the plan
            else:
                target.reaction_ids, target.reaction_scan_to = scan.ids, scan.checked_to
                target.reactions_capped_at = scan.capped_at
                resumed_chats += scan.resumed
                if on_checked is not None:
                    on_checked(target)
            stats.seconds_reactions += clock() - began

    # No per-run limit here: the owner picks chats first, and the limit applies to the picked ones (narrowed).
    return Plan(
        plan_id=secrets.token_urlsafe(8),
        created_at=now,
        retention_days=retention_days,
        cutoff=cutoff,
        targets=[t for t in targets.values() if t.message_ids or t.reaction_ids or t.reaction_scan_to],
        skipped=skipped,
        resumed_chats=resumed_chats,
        quiet_discussions=quiet_discussions,
        refused_discussions=refused_discussions,
        stats=stats,
    )


# --- groups you left ---------------------------------------------------------


class ExportNotReady(Exception):
    """Telegram wants the export request confirmed in the app first, or a wait of `seconds`."""

    def __init__(self, seconds: int):
        super().__init__(seconds)
        self.seconds = seconds


@dataclass
class LeftScan:
    """Own messages in the groups this account left. Ids only, like every other search."""

    plan: Plan  # public groups: own messages are deleted there without joining again
    closed: list[Target] = field(default_factory=list)  # private groups: Telegram refuses until you are back
    groups: int = 0  # groups in Telegram's list of chats you left; channels are not counted
    unreadable: int = 0  # groups whose search Telegram refused
    created: int = 0  # groups you created yourself: skipped, as in the main run


def is_public(entity) -> bool:
    """A group with a public link: Telegram lets a former member delete their own messages there."""
    return bool(getattr(entity, "username", None) or getattr(entity, "usernames", None))


async def find_left_groups(
    client,
    me_id: int,
    *,
    now: datetime,
    sleep: Sleep = asyncio.sleep,
    progress: Callable[[ScanProgress], None] | None = None,
) -> LeftScan:
    """Find my regular messages, of any age, in the groups this account left.

    Telegram lists the chats you left (channels.getLeftChannels) only inside a data export
    (takeout) session, and Telegram may want such a request confirmed in the app before
    it opens one. The session only reads: the list and the search in each group.
    It is finished here, also when the search fails, before the owner picks anything; the
    deletion runs on the ordinary session through delete_own, without joining the group.
    Channels and anything else in the list are never opened: only groups that pass
    guards.assert_readable. Service messages ("joined the group") are not collected.
    Raises ExportNotReady when Telegram wants the export confirmed first.
    """
    current = ScanProgress("dialogs")

    def tell(**changes) -> None:
        nonlocal current
        current = dataclasses.replace(current, **changes)
        if progress is not None:
            progress(current)

    async def waited(seconds: float) -> None:
        phase = current.phase
        tell(phase="waiting", wait_s=seconds)
        await sleep(seconds)
        tell(phase=phase, wait_s=0.0)

    # An earlier run could not finish its export session (the network dropped while closing it):
    # Telethon keeps its id in the session file and refuses to open a new one until it is finished.
    if client.session.takeout_id is not None:
        await client.end_takeout(success=False)
    scan = LeftScan(Plan(secrets.token_urlsafe(8), now, 0, now, []))
    tell()
    try:
        async with client.takeout(finalize=True, megagroups=True, channels=True) as export:
            listed: dict[int, object] = {}
            while True:
                offset = len(listed)
                result = await flood_retry(
                    lambda: export(functions.channels.GetLeftChannelsRequest(offset=offset)), sleep=waited
                )
                fresh = [c for c in result.chats if c.id not in listed]
                if not fresh:
                    break
                for chat in fresh:
                    listed[chat.id] = chat
                tell(read=len(listed))
            groups = [c for c in listed.values() if guards.chat_kind(c) == "megagroup"]
            for index, entity in enumerate(groups, start=1):
                guards.assert_readable(entity, me_id)
                scan.groups += 1
                # Your own group is skipped whole, as in the main run: never searched, never emptied.
                if guards.is_creator(entity):
                    scan.created += 1
                    continue
                target = Target(entity, guards.peer_id(entity), guards.display_title(entity), "megagroup")
                found_before = sum(len(t.message_ids) for t in scan.plan.targets + scan.closed)
                tell(phase="messages", chat=index, chats=len(groups), title=target.title, read=0, found=found_before)
                try:
                    target.message_ids = await collect_own_ids(
                        export, entity, now, sleep=waited, on_read=lambda n: tell(read=n, found=found_before + n),
                    )
                except SESSION_LOST_ERRORS:
                    raise
                except errors.FloodWaitError:
                    raise
                except errors.RPCError:
                    scan.unreadable += 1
                    continue
                if target.message_ids:
                    (scan.plan.targets if is_public(entity) else scan.closed).append(target)
    except errors.TakeoutInitDelayError as exc:
        raise ExportNotReady(exc.seconds) from None
    return scan


def advance(reaction_state: dict[str, ScanPosition], chat_id: int, position: int, checked_on: datetime) -> None:
    """Save a scan position and the date of the search that confirmed it.

    The position never moves back: the messages up to it have been checked already. The date never moves
    without it: one before the saved position means that the part read again was not finished (the cutoff came
    first) or still holds a reaction, and a later date would leave that part out of the next search.
    """
    saved = reaction_state.get(str(chat_id))
    if saved is None or position >= saved.msg_id:
        reaction_state[str(chat_id)] = ScanPosition(position, checked_on)


def keep_empty_scan(target: Target, reaction_state: dict[str, ScanPosition], checked_on: datetime) -> None:
    """A chat whose reaction scan found nothing keeps its position, ticked or not: the next search starts there.

    A chat where reactions were found keeps its old position until they are removed. A discussion without
    one gets a position just before the first reaction found: my comments there go first, and when the run
    ends before the reactions do, only a saved position brings the next search back to this discussion.
    """
    if target.reaction_scan_to and not target.reaction_ids:
        advance(reaction_state, target.chat_id, target.reaction_scan_to, checked_on)
    elif target.reaction_ids and target.kind == "comments":
        reaction_state.setdefault(str(target.chat_id), ScanPosition(target.reaction_ids[0] - 1, checked_on))


def keep_empty_scans(plan: Plan, reaction_state: dict[str, ScanPosition]) -> None:
    for t in plan.targets:
        keep_empty_scan(t, reaction_state, plan.created_at)


def narrowed(plan: Plan, targets: list[Target], policy: Policy) -> Plan:
    """The plan for these targets only, trimmed to the per-run limits.

    Targets are copied, so trimming never shortens the plan the owner is still looking at.
    """
    copies = [dataclasses.replace(t, message_ids=list(t.message_ids), reaction_ids=list(t.reaction_ids)) for t in targets]
    deferred_m, deferred_r = cap_targets(copies, policy.max_messages_per_run, policy.max_reactions_per_run)
    return dataclasses.replace(plan, targets=copies, deferred_messages=deferred_m, deferred_reactions=deferred_r)


def cap_targets(targets: list[Target], max_messages: int, max_reactions: int) -> tuple[int, int]:
    """Trim the plan to the per-run limits, oldest first in each chat. Returns what was left for later runs.

    Messages are collected again on every run, so trimming them is enough. Reactions are found by a scan
    that remembers its position: when some are left out, the position is set to just before the first
    one left out, so the next run finds them again. One left out before the saved position is in the part
    every scan reads again, so the saved position stays (advance) and the next run still finds it.
    """
    room, deferred_m = max_messages, 0
    for t in targets:
        keep = t.message_ids[:room]
        deferred_m += len(t.message_ids) - len(keep)
        t.message_ids = keep
        room -= len(keep)
    room, deferred_r = max_reactions, 0
    for t in targets:
        if len(t.reaction_ids) > room:
            first_left_out = t.reaction_ids[room]
            deferred_r += len(t.reaction_ids) - room
            t.reaction_ids = t.reaction_ids[:room]
            t.reaction_scan_to = first_left_out - 1
        room -= len(t.reaction_ids)
    return deferred_m, deferred_r


# --- deletion ----------------------------------------------------------------


@dataclass
class DeleteReport:
    deleted: list[int] = field(default_factory=list)
    refused: list[int] = field(default_factory=list)
    missing: list[int] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)
    stopped: bool = False


async def delete_own(
    client,
    entity,
    ids,
    *,
    me_id: int,
    journal: Journal,
    sleep: Sleep = asyncio.sleep,
    chunk_size: int = DELETE_CHUNK,
    pause: float = 1.0,
    run_id: str | None = None,
    should_stop: ShouldStop = _never,
    progress: Progress | None = None,
    wait: Sleep | None = None,
) -> DeleteReport:
    """Delete only my own regular messages in this exact chat.

    Every id is fetched again from this chat. In private chats and basic groups
    message ids are global for the account and DeleteMessagesRequest carries no
    peer, so a message that does not belong to this chat is refused even if
    Telegram returned it. Service messages (joins, pins, forum topics) are refused.
    Each id is journaled as 'deleting' before the request, so a crash leaves a trace.
    sleep makes the pause between requests, wait sleeps through FloodWait (sleep when not given).
    """
    guards.assert_readable(entity, me_id)  # groups and channels only: never private chats
    wait = wait or sleep
    chat_id = utils.get_peer_id(entity)
    unique = list(dict.fromkeys(int(i) for i in ids))
    report = DeleteReport()

    def note(msg_id: int, result: str, error: str | None = None, date=None) -> None:
        journal.write(
            chat_id=chat_id,
            msg_id=msg_id,
            date=date.isoformat() if date else None,
            action="delete",
            result=result,
            error=error,
            run_id=run_id,
        )

    for start in range(0, len(unique), chunk_size):
        if should_stop():
            report.stopped = True
            break
        chunk = unique[start : start + chunk_size]
        try:
            fetched = await flood_retry(lambda: client.get_messages(entity, ids=chunk), sleep=wait)
        except SESSION_LOST_ERRORS:
            raise
        except errors.RPCError as exc:
            # The chat itself is out of reach (left, banned, made private): the rest of it fails, other chats go on.
            for msg_id in unique[start:]:
                report.failed.append(msg_id)
                note(msg_id, "failed", exc.__class__.__name__)
            if progress is not None:
                progress(len(unique) - start)
            break
        # Match by id: Telegram may omit invalid ids, so positions are not reliable.
        by_id = {m.id: m for m in fetched if m is not None and not isinstance(m, types.MessageEmpty)}
        own: list[int] = []
        dates: dict[int, datetime] = {}
        for msg_id in chunk:
            msg = by_id.get(msg_id)
            if msg is None:
                report.missing.append(msg_id)
                note(msg_id, "missing")
                continue
            if msg.peer_id is None or utils.get_peer_id(msg.peer_id) != chat_id:
                report.refused.append(msg_id)
                note(msg_id, "refused", "other_chat")
                continue
            if not isinstance(msg, types.Message):
                report.refused.append(msg_id)
                note(msg_id, "refused", "service", msg.date)
                continue
            if not (msg.out or msg.sender_id == me_id):
                report.refused.append(msg_id)
                note(msg_id, "refused", "not_own", msg.date)
                continue
            own.append(msg_id)
            dates[msg_id] = msg.date
        if own:
            for msg_id in own:
                note(msg_id, "deleting", None, dates[msg_id])
            try:
                await flood_retry(lambda: client.delete_messages(entity, own, revoke=True), sleep=wait)
            except SESSION_LOST_ERRORS:
                raise
            except errors.RPCError as exc:
                for msg_id in own:
                    report.failed.append(msg_id)
                    note(msg_id, "failed", exc.__class__.__name__, dates[msg_id])
            else:
                for msg_id in own:
                    report.deleted.append(msg_id)
                    note(msg_id, "deleted", None, dates[msg_id])
        if progress is not None:
            progress(len(chunk))
        if start + chunk_size < len(unique):
            await sleep(pause)
    return report


# --- apply -------------------------------------------------------------------


@dataclass
class ChatResult:
    chat_id: int
    title: str
    kind: str
    deleted: int = 0
    refused: int = 0
    missing: int = 0
    failed: int = 0
    unreacted: int = 0
    unreact_failed: int = 0


@dataclass
class ApplyReport:
    plan_id: str
    chats: list[ChatResult] = field(default_factory=list)
    stopped: bool = False

    @property
    def messages(self) -> int:
        return sum(c.deleted for c in self.chats if c.kind != "comments")

    @property
    def comments(self) -> int:
        return sum(c.deleted for c in self.chats if c.kind == "comments")

    @property
    def reactions(self) -> int:
        return sum(c.unreacted for c in self.chats)

    @property
    def refused(self) -> int:
        return sum(c.refused for c in self.chats)

    @property
    def missing(self) -> int:
        return sum(c.missing for c in self.chats)

    @property
    def failed(self) -> int:
        return sum(c.failed + c.unreact_failed for c in self.chats)

    def as_dict(self) -> dict:
        return {
            "plan_id": self.plan_id,
            "messages": self.messages,
            "comments": self.comments,
            "reactions": self.reactions,
            "refused": self.refused,
            "missing": self.missing,
            "failed": self.failed,
            "stopped": self.stopped,
        }


async def remove_my_reaction(client, entity, msg_id: int, *, sleep: Sleep) -> None:
    """An empty reaction list removes only my own reactions on the message."""
    await flood_retry(
        lambda: client(functions.messages.SendReactionRequest(peer=entity, msg_id=msg_id, reaction=[])), sleep=sleep
    )


async def apply_plan(
    client,
    plan: Plan,
    *,
    me_id: int,
    journal: Journal,
    reaction_state: dict[str, ScanPosition],
    sleep: Sleep = asyncio.sleep,
    pause: float = 1.0,
    should_stop: ShouldStop = _never,
    progress: Callable[[Target, int], None] | None = None,
    wait: Sleep | None = None,
) -> ApplyReport:
    """One batch. Session loss propagates; a stop request ends the run between requests and keeps the report.

    progress(target, n) follows every handled chunk of messages and every reaction. The report has one
    row per target in plan order, up to the target where a stop came.
    """
    report = ApplyReport(plan.plan_id)
    wait = wait or sleep

    def handled(target: Target) -> Progress | None:
        return None if progress is None else (lambda n: progress(target, n))

    for target in plan.targets:
        guards.assert_readable(target.entity, me_id)  # reactions too: a private chat is never touched
    for target in plan.targets:
        if should_stop():
            report.stopped = True
            break
        result = ChatResult(target.chat_id, target.title, target.kind)
        report.chats.append(result)
        if target.message_ids:
            rep = await delete_own(
                client,
                target.entity,
                target.message_ids,
                me_id=me_id,
                journal=journal,
                sleep=sleep,
                pause=pause,
                run_id=plan.plan_id,
                should_stop=should_stop,
                progress=handled(target),
                wait=wait,
            )
            result.deleted, result.refused = len(rep.deleted), len(rep.refused)
            result.missing, result.failed = len(rep.missing), len(rep.failed)
            if rep.stopped:
                report.stopped = True
                break
        for msg_id in target.reaction_ids:
            if should_stop():
                report.stopped = True
                break
            try:
                await remove_my_reaction(client, target.entity, msg_id, sleep=wait)
            except SESSION_LOST_ERRORS:
                raise
            except errors.RPCError as exc:
                result.unreact_failed += 1
                journal.write(
                    chat_id=target.chat_id, msg_id=msg_id, action="unreact", result="failed",
                    error=exc.__class__.__name__, run_id=plan.plan_id,
                )
            else:
                result.unreacted += 1
                journal.write(chat_id=target.chat_id, msg_id=msg_id, action="unreact", result="done", run_id=plan.plan_id)
            if progress is not None:
                progress(target, 1)
            await sleep(pause)
        if report.stopped:
            break
        # Move the scan position only when every reaction was removed, otherwise they would be lost for good.
        if target.reaction_scan_to and result.unreact_failed == 0 and not target.scan_held:
            advance(reaction_state, target.chat_id, target.reaction_scan_to, plan.created_at)
    return report


@dataclass
class ApplyProgress:
    """Where the deletion is, for a status line. Messages, comments and reactions count alike."""

    done: int
    total: int
    chat: str = ""
    wait_s: float = 0.0  # Telegram asked to wait this long and tgsweep is waiting now


@dataclass
class BatchOutcome:
    report: ApplyReport  # every batch together, one row per chat
    remaining: list[Target]  # confirmed but not reached because of a stop, oldest ids first

    @property
    def left(self) -> int:
        return work(self.remaining)


def work(targets: list[Target]) -> int:
    return sum(len(t.message_ids) + len(t.reaction_ids) for t in targets)


def merge_reports(plan_id: str, reports: list[ApplyReport]) -> ApplyReport:
    merged = ApplyReport(plan_id, stopped=any(r.stopped for r in reports))
    rows: dict[int, ChatResult] = {}
    for report in reports:
        for c in report.chats:
            row = rows.get(c.chat_id)
            if row is None:
                rows[c.chat_id] = row = ChatResult(c.chat_id, c.title, c.kind)
                merged.chats.append(row)
            row.deleted += c.deleted
            row.refused += c.refused
            row.missing += c.missing
            row.failed += c.failed
            row.unreacted += c.unreacted
            row.unreact_failed += c.unreact_failed
    return merged


async def apply_in_batches(
    client,
    plan: Plan,
    chosen: list[Target],
    policy: Policy,
    *,
    me_id: int,
    journal: Journal,
    reaction_state: dict[str, ScanPosition],
    save_state: Callable[[], None] = lambda: None,
    sleep: Sleep = asyncio.sleep,
    pause: float | None = None,
    should_stop: ShouldStop = _never,
    progress: Callable[[ApplyProgress], None] | None = None,
) -> BatchOutcome:
    """Everything confirmed in one go: the per-run limits only cut it into batches, which follow each other.

    apply_plan moves a chat's reaction scan position when its batch removed every reaction. A later
    batch of the same chat would then move it past a reaction that failed earlier, so a chat with a
    failure is held (Target.scan_held) for the rest of this run and for a run that goes on with
    `remaining`: its position stays where it was, and the next search finds that reaction again.
    A position moved by an earlier batch is safe: reaction ids are sorted, and a cut batch moves it only
    to just before the first reaction left out (cap_targets).
    save_state runs after every batch, also when one fails, so the positions on disk follow the deletions.
    """
    pause = policy.pause_s if pause is None else pause
    remaining = [
        dataclasses.replace(t, message_ids=list(dict.fromkeys(t.message_ids)), reaction_ids=list(dict.fromkeys(t.reaction_ids)))
        for t in chosen
    ]
    current = ApplyProgress(0, work(remaining))
    failed: set[str] = set()
    reports: list[ApplyReport] = []

    def tell(**changes) -> None:
        nonlocal current
        current = dataclasses.replace(current, **changes)
        if progress is not None:
            progress(current)

    def on_handled(target: Target, n: int) -> None:
        title = i18n.t("title_comments", title=target.title) if target.kind == "comments" else target.title
        tell(done=current.done + n, chat=title)

    async def waited(seconds: float) -> None:
        tell(wait_s=seconds)
        try:
            await sleep(seconds)
        finally:
            tell(wait_s=0.0)

    tell()
    while remaining:
        batch = narrowed(plan, remaining, policy)
        report = None
        try:
            report = await apply_plan(
                client, batch, me_id=me_id, journal=journal, reaction_state=reaction_state, sleep=sleep,
                pause=pause, should_stop=should_stop, progress=on_handled, wait=waited,
            )
        finally:
            if report is not None:
                failed.update(str(c.chat_id) for c in report.chats if c.unreact_failed)
            save_state()
        reports.append(report)
        handled_now = 0
        for i, rest in enumerate(remaining):
            row = report.chats[i] if i < len(report.chats) else None
            if row is None:
                continue
            messages = row.deleted + row.refused + row.missing + row.failed
            reactions = row.unreacted + row.unreact_failed
            rest.message_ids = rest.message_ids[messages:]
            rest.reaction_ids = rest.reaction_ids[reactions:]
            handled_now += messages + reactions
        for rest in remaining:
            if str(rest.chat_id) in failed:
                rest.scan_held = True
        remaining = [t for t in remaining if t.message_ids or t.reaction_ids]
        if report.stopped or handled_now == 0:  # a zero limit would otherwise loop for ever
            break
    return BatchOutcome(merge_reports(plan.plan_id, reports), remaining)
