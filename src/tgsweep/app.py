"""The laptop run: pick how old, pick chats, confirm by typing the count, delete, report.

Everything the user sees goes through a UI object, so tests drive the whole run with a script.
Nothing is deleted before the typed confirmation, and only in the chats the user ticked.
"""

from __future__ import annotations

import asyncio
import math
import signal
import threading
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Protocol

from . import cleanup, i18n
from .cleanup import ApplyProgress, ApplyReport, Plan, Policy, ScanProgress, Target
from .home import Home, shown_path
from .i18n import plural, t
from .journal import Journal
from .net import Sleep
from .reactions import ChatReactions, CutSearch

# (text key, retention in days); 0 means every message, today's included.
RETENTION_CHOICES: list[tuple[str, int]] = [
    ("retention_all", 0),
    ("retention_1", 1),
    ("retention_2", 2),
    ("retention_7", 7),
    ("retention_30", 30),
]

# How far back reactions are searched: (text key, days); 0 means messages of any age.
NO_REACTIONS = -1
DEFAULT_DEPTH = 90
DEPTH_CHOICES: list[tuple[str, int]] = [
    ("depth_7", 7),
    ("depth_90", DEFAULT_DEPTH),
    ("depth_365", 365),
    ("depth_all", 0),
    ("depth_none", NO_REACTIONS),
]

# Why a chat was left alone -> text key.
SKIP_NOTES = {
    "dm": "skip_dm",
    "creator": "skip_creator",
    "broadcast": "skip_broadcast",
    "unsupported": "skip_unsupported",
}


def retention_choices() -> list[tuple[str, int]]:
    return [(t(key), days) for key, days in RETENTION_CHOICES]


def depth_choices(retention: int) -> list[tuple[str, int]]:
    """Without the depths that hold no message old enough to be deleted."""
    return [(t(key), days) for key, days in DEPTH_CHOICES if days <= 0 or days > retention]


def skip_note(reason: str) -> str:
    return t(SKIP_NOTES[reason])


class UI(Protocol):
    """say/ask/ask_secret are plain terminal I/O for sign-in; the questions of the run are async."""

    def say(self, text: str) -> None: ...

    def ask(self, prompt: str) -> str: ...

    def ask_secret(self, prompt: str) -> str: ...

    def transient(self) -> AbstractContextManager[Any]:
        """A block of lines that is erased when it closes or is shown anew: show(text), clear(), colors."""

    def progress(self, text: str | None) -> None:
        """A status line that keeps replacing itself while the search or the deletion runs; None removes it."""

    async def choose(self, question: str, choices: list[tuple[str, int]], default: int | None = None) -> int | None:
        """The value of the chosen item, None when the user backs out. default: the value Enter alone takes."""

    async def pick(self, question: str, rows: list[str]) -> list[int] | None:
        """Indexes of the ticked rows, none ticked at the start. None when the user backs out."""

    async def type_in(self, prompt: str) -> str | None:
        """A typed line, None when the user backs out."""

    async def yes_no(self, question: str, default: bool) -> bool: ...


def counts(messages: int, comments: int, reactions: int) -> str:
    parts = []
    if messages:
        parts.append(plural(messages, "message"))
    if comments:
        parts.append(plural(comments, "comment"))
    if reactions:
        parts.append(plural(reactions, "reaction"))
    return ", ".join(parts) or t("nothing")


def target_counts(target: Target) -> tuple[int, int, int]:
    n = len(target.message_ids)
    return (0, n, len(target.reaction_ids)) if target.kind == "comments" else (n, 0, len(target.reaction_ids))


def shown_title(target: Target) -> str:
    if target.kind == "comments":
        return t("title_comments_on_posts", title=target.title)
    if target.kind == "posts":
        return t("title_reactions_to_posts", title=target.title)
    return target.title


def row(target: Target) -> str:
    return f"{shown_title(target)}: {counts(*target_counts(target))}"


def duration(seconds: float) -> str:
    seconds = max(0, round(seconds))
    if seconds < 60:
        return t("seconds", seconds=seconds)
    minutes = round(seconds / 60)
    if minutes < 60:
        return t("minutes", minutes=minutes)
    hours, rest = divmod(minutes, 60)
    return t("hours_minutes", hours=hours, rest=rest) if rest else t("hours", hours=hours)


def scan_line(p: ScanProgress) -> str:
    """What the search is doing, in one line. The chat title goes last: a narrow screen cuts it, not the numbers."""
    if p.phase == "dialogs":
        return t("scan_dialogs", read=p.read)
    if p.phase == "waiting":
        doing = t("waiting", duration=duration(p.wait_s))
    elif p.phase == "reactions":
        doing = t("scan_reactions", read=p.read)
    else:
        doing = t("scan_messages", found=p.found)
    return t("scan_chat", chat=p.chat, chats=p.chats, doing=doing, title=p.title)


def apply_line(p: ApplyProgress) -> str:
    """What the deletion is doing, in one line, the chat title last."""
    percent = p.done * 100 // p.total if p.total else 100
    line = t("deleting", done=p.done, total=p.total, percent=percent)
    if p.wait_s:
        line += " · " + t("waiting", duration=duration(p.wait_s))
    if p.chat:
        line += f" · {p.chat}"
    return line


def estimate_minutes(targets: list[Target], pause_s: float, chunk: int = cleanup.DELETE_CHUNK) -> int:
    requests = sum(math.ceil(len(x.message_ids) / chunk) + len(x.reaction_ids) for x in targets)
    return max(1, math.ceil(requests * pause_s / 60))


class Stopper:
    """Ctrl+C during deletion asks to stop after the current request; a second Ctrl+C stops at once."""

    def __init__(self) -> None:
        self.requested = False
        self._note: asyncio.Handle | None = None

    def __call__(self) -> bool:
        return self.requested

    @contextmanager
    def armed(self, say: Callable[[str], None]) -> Iterator[None]:
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        previous = signal.getsignal(signal.SIGINT)

        def handler(signum, frame):
            if self.requested:
                raise KeyboardInterrupt
            self.requested = True
            # The handler may interrupt a write to the terminal (the status line redraws all the time),
            # and writing from inside it would then fail as a reentrant call: say it from the loop instead.
            try:
                self._note = asyncio.get_running_loop().call_soon_threadsafe(say, t("stop_note"))
            except RuntimeError:
                say(t("stop_note"))

        signal.signal(signal.SIGINT, handler)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, previous)
            # Deletion is over: a note still waiting would land inside the next question.
            if self._note is not None:
                self._note.cancel()
                self._note = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _ask_about_reactions(ui: UI, policy: Policy, retention: int) -> Policy | None:
    """The policy with the answers of the user in it, None when they back out."""
    if not policy.searches_reactions:
        return policy
    depth = await ui.choose(t("which_depth"), depth_choices(retention), default=DEFAULT_DEPTH)
    if depth is None:
        return None
    if depth == NO_REACTIONS:
        return policy.model_copy(update={"include_reactions": False})
    # Not yes_no: there Ctrl+C is an answer, and here it ends the run.
    posts = await ui.choose(t("ask_posts"), [(t("answer_no"), 0), (t("answer_yes"), 1)], default=0)
    if posts is None:
        return None
    return policy.model_copy(update={"reactions_window_days": depth, "reactions_on_posts": bool(posts)})


async def sweep(
    client,
    ui: UI,
    home: Home,
    *,
    policy: Policy | None = None,
    now: Callable[[], datetime] = _utcnow,
    sleep: Sleep = asyncio.sleep,
    stopper: Stopper | None = None,
) -> int:
    """One interactive run. Returns the process exit code."""
    policy = policy or Policy()
    stopper = stopper or Stopper()
    me = await client.get_me()
    if me is None or me.bot:
        ui.say(t("not_personal"))
        return 1
    ui.say(t("account", name=_name(me)))

    retention = await ui.choose(t("which_messages"), retention_choices())
    answered = None if retention is None else await _ask_about_reactions(ui, policy, retention)
    if retention is None or answered is None:
        ui.say(t("nothing_deleted"))
        return 0
    switched_off = policy.searches_reactions and not answered.searches_reactions
    policy = answered

    reaction_state, cut = home.load_state()
    started = now()
    goes_on_from = None
    if policy.searches_reactions:  # without them this run has nothing to do with a search cut short
        if cut is not None and cut.goes_on(started, policy.reactions_window_days, retention):
            goes_on_from = cut.began  # stays the first start, however many times the search is cut
            ui.say(t("going_on"))
        else:
            cut = CutSearch(started, policy.reactions_window_days, retention)
    ui.say(t("searching") if policy.searches_reactions else t("searching_messages"))

    def remember() -> None:
        """A search cut short (Ctrl+C, a lost connection) keeps what it has read, and that it was cut."""
        # A file that is busy for a moment must not end an hour of search: the next save writes everything
        # again, and after the search a file that still cannot be written is an error.
        with suppress(OSError):
            home.save_state(reaction_state, cut)

    try:
        plan = await cleanup.build_plan(
            client, me.id, policy, retention_days=retention, now=started, reaction_state=reaction_state,
            goes_on_from=goes_on_from, save_state=remember, sleep=sleep, progress=lambda p: ui.progress(scan_line(p)),
        )
    finally:
        ui.progress(None)
    if policy.searches_reactions:
        cut = None  # this search has come to its end
    home.save_state(reaction_state, cut)
    ui.say(t("search_took", duration=duration(plan.stats.seconds), chats=plural(plan.stats.chats, "chat")))
    _say_skipped(ui, plan)
    if policy.searches_reactions:
        ui.say("\n".join(reaction_notes(plan, policy)))
    elif switched_off:
        ui.say(t("reactions_off"))

    found = [target for target in plan.targets if target.message_ids or target.reaction_ids]
    if not found:
        if retention == 0:
            ui.say(t("nothing_found"))
        else:
            ui.say(t("nothing_older", days=plural(retention, "day_older")))
        return 0

    return await _pick_and_delete(
        client, ui, home, plan, found, policy, me_id=me.id, reaction_state=reaction_state,
        save_state=lambda: home.save_state(reaction_state, cut), sleep=sleep, stopper=stopper,
    )


@dataclass
class LeftRun:
    """What a --left run leaves for the end of the program.

    export_unconfirmed: Telegram still waits for the export to be confirmed. The confirmation belongs to
    this sign-in, so signing out now would throw it away: the sign-out question then defaults to no.
    """

    export_unconfirmed: bool = False


async def sweep_left(
    client,
    ui: UI,
    home: Home,
    *,
    policy: Policy | None = None,
    now: Callable[[], datetime] = _utcnow,
    sleep: Sleep = asyncio.sleep,
    stopper: Stopper | None = None,
    run: LeftRun | None = None,
) -> int:
    """`tgsweep --left`: your messages in the groups you left, of any age. Returns the process exit code.

    Telegram gives the list of those groups only through a data export request, so the run asks
    first and says how Telegram may want the request confirmed. When it does, the run says where to
    press Allow and asks again in the same session: the confirmation is tied to this sign-in.
    Public groups are cleaned without joining them again; private ones are only counted: Telegram
    lets you delete there once you are back.
    """
    run = run if run is not None else LeftRun()
    policy = policy or Policy()
    stopper = stopper or Stopper()
    me = await client.get_me()
    if me is None or me.bot:
        ui.say(t("not_personal"))
        return 1
    ui.say(t("account", name=_name(me)))
    ui.say(t("left_export_note"))
    if not await ui.yes_no(t("left_ask_export"), default=False):
        ui.say(t("nothing_deleted"))
        return 0

    ui.say(t("left_searching"))
    told = False
    while True:
        try:
            scan = await cleanup.find_left_groups(
                client, me.id, now=now(), sleep=sleep, progress=lambda p: ui.progress(left_scan_line(p)),
            )
            break
        except cleanup.ExportNotReady as exc:
            ui.progress(None)
            # Telegram waits for Allow on the phone: say where once, then only that it has not come yet.
            ui.say(t("left_export_not_yet") if told else t("left_export_confirm"))
            told = True
            if not await ui.yes_no(t("left_ask_again"), default=True):
                ui.say(t("left_export_later", duration=duration(exc.seconds)))
                run.export_unconfirmed = True
                return 0
        finally:
            ui.progress(None)
    ui.say(t("left_groups", count=scan.groups))
    if scan.created:
        ui.say(t("left_skipped_creator", count=scan.created))
    if scan.unreadable:
        ui.say(t("left_unreadable", groups=plural(scan.unreadable, "group_in")))
    if scan.closed:
        ui.say("\n".join([t("left_closed")] + [f"  {row(target)}" for target in scan.closed]))

    found = scan.plan.targets
    if not found:
        ui.say(t("left_nothing_open"))
        return 0
    return await _pick_and_delete(
        client, ui, home, scan.plan, found, policy, me_id=me.id, reaction_state={}, save_state=lambda: None,
        sleep=sleep, stopper=stopper,
    )


def left_scan_line(p: ScanProgress) -> str:
    """The search in the groups you left: the same line as the main search, with groups instead of chats."""
    if p.phase == "dialogs":
        return t("left_scan_list", read=p.read)
    return scan_line(p)


async def _pick_and_delete(
    client,
    ui: UI,
    home: Home,
    plan: Plan,
    found: list[Target],
    policy: Policy,
    *,
    me_id: int,
    reaction_state: dict[str, ChatReactions],
    save_state: Callable[[], None],
    sleep: Sleep,
    stopper: Stopper,
) -> int:
    """The owner ticks chats and types the count; only then the deletion runs, and the report follows."""
    found = cleanup.older_part_next(found)  # the rows and the targets in one order: the ticks come back as numbers
    if cleanup.older_part_listed(found):
        ui.say(t("earlier_note"))
    question = t("pick_chats_reactions") if any(target.reaction_ids for target in found) else t("pick_chats")
    picked = await ui.pick(question, [row(target) for target in found])
    if not picked:
        ui.say(t("none_picked"))
        return 0
    chosen = [found[i] for i in sorted(set(picked))]
    m, c, r = (sum(x) for x in zip(*(target_counts(target) for target in chosen)))
    total = m + c + r
    ui.say(t(
        "will_delete",
        counts=counts(m, c, r),
        chats=plural(len(chosen), "chat_in"),
        minutes=plural(estimate_minutes(chosen, policy.pause_s), "minute"),
    ))
    typed = await ui.type_in(t("confirm_number", total=total))
    if (typed or "").strip() != str(total):
        ui.say(t("number_mismatch"))
        return 0

    journal = Journal(home.journal_file)
    with stopper.armed(ui.say):
        try:
            outcome = await cleanup.apply_in_batches(
                client, plan, chosen, policy, me_id=me_id, journal=journal, reaction_state=reaction_state,
                save_state=save_state, sleep=sleep, should_stop=stopper,
                progress=lambda p: ui.progress(apply_line(p)),
            )
        finally:
            ui.progress(None)
    _say_report(ui, outcome.report, home)
    return 0


def _say_skipped(ui: UI, plan: Plan) -> None:
    by_reason: dict[str, int] = {}
    for _, _, reason in plan.skipped:
        by_reason[reason] = by_reason.get(reason, 0) + 1
    lines = [f"  {skip_note(r)}: {n}" for r, n in by_reason.items() if r in SKIP_NOTES]
    if lines:
        ui.say(t("skipped_header") + "\n" + "\n".join(lines))


def reaction_notes(plan: Plan, policy: Policy) -> list[str]:
    """Where the reaction search looked and where it stopped: nothing is left out without a word."""
    if policy.reactions_window_days:
        lines = [t("reactions_window", days=plural(policy.reactions_window_days, "day"))]
    else:
        lines = [t("reactions_all_time")]
    if policy.searches_posts:
        lines.append(t("reactions_posts"))
    if plan.resumed_chats:
        lines.append(t("reactions_rechecked", days=plural(policy.reactions_recheck_days, "day")))
    if plan.quiet_discussions:
        lines.append(t("reactions_quiet", count=plan.quiet_discussions))
    if plan.refused_discussions:
        lines.append(t("reactions_refused", count=plan.refused_discussions))
    if plan.refused_channels:
        lines.append(t("reactions_refused_channels", count=plan.refused_channels))
    capped = [f"  {shown_title(x)}: {i18n.date(x.reactions_capped_at)}" for x in plan.targets if x.reactions_capped_at]
    if capped:
        lines.append(t("reactions_capped", cap=i18n.number(policy.reactions_scan_cap)))
        lines += capped
        lines.append(t("reactions_capped_next"))
    return lines


def _say_report(ui: UI, report: ApplyReport, home: Home) -> None:
    lines = [t("report_done", messages=report.messages, comments=report.comments, reactions=report.reactions)]
    missing, refused, failed = report.missing, report.refused, report.failed
    if missing:
        lines.append(t("report_missing", missing=missing))
    if refused:
        lines.append(t("report_refused", refused=refused))
    if failed:
        lines.append(t("report_failed", failed=failed))
    if report.stopped:
        lines.append(t("report_stopped"))
    lines.append(t("report_journal", path=shown_path(home.journal_file)))
    ui.say("\n".join(lines))


def _name(me) -> str:
    name = " ".join(p for p in (getattr(me, "first_name", None), getattr(me, "last_name", None)) if p)
    username = getattr(me, "username", None)
    return f"{name} (@{username})" if username else name or str(me.id)
