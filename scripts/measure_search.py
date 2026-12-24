"""Where the time of a search goes, on a real account: `uv run python scripts/measure_search.py`.

The usual sign-in, then one search of 90 days without channel posts, the default of the program. Nothing is
deleted and nothing is saved, so the run changes neither the account nor the next search. Prints numbers
only: no titles, names or texts.
"""

from __future__ import annotations

import copy
import logging
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

from tgsweep import app, cleanup, cli
from tgsweep.cleanup import Policy


class SilentWaits(logging.Handler):
    """Telethon sleeps through waits of up to a minute itself and only logs them."""

    def __init__(self):
        super().__init__(logging.INFO)
        self.count, self.seconds = Counter(), Counter()

    def emit(self, record):
        if m := re.search(r"Sleeping.* for (\d+)s.* on (\w+)", record.getMessage()):
            self.count[m[2]] += 1
            self.seconds[m[2]] += int(m[1])


class Counting:
    """The client as it is, plus a count of the messages the reaction search was given: read before or new.

    One message of every stretch that is jumped over counts as read before: it is how the search finds it.
    """

    def __init__(self, client, known):
        self._client, self._known, self.again, self.new = client, copy.deepcopy(known), 0, 0

    def __getattr__(self, name):
        return getattr(self._client, name)

    def __call__(self, request):
        return self._client(request)

    async def iter_messages(self, *args, **kwargs):
        async for msg in self._client.iter_messages(*args, **kwargs):
            if self._known.is_fresh(msg.id) or self._known.not_due(msg.id, None):
                self.again += 1
            else:
                self.new += 1
            yield msg


async def measure(client, ui, home, *, stopper=None) -> int:
    waits, chats, links = SilentWaits(), [], defaultdict(list)
    log = logging.getLogger("telethon")
    handlers, level = log.handlers[:], log.level
    log.handlers[:] = [waits]  # not the program's own handler: it would print every line
    log.setLevel(logging.INFO)
    real_link, real_scan = cleanup.linked_chat, cleanup.scan_reactions

    async def timed_link(client, entity, **kw):
        began = time.monotonic()
        full, linked = await real_link(client, entity, **kw)
        answer = "refused" if full is None else "linked" if full.full_chat.linked_chat_id else "none"
        links[(bool(getattr(entity, "has_link", False)), answer)].append(time.monotonic() - began)
        return full, linked

    async def timed_scan(client, entity, known, **kw):
        began, counting = time.monotonic(), Counting(client, known)
        scan = await real_scan(counting, entity, known, **kw)
        capped = scan.capped_at is not None
        chats.append((time.monotonic() - began, counting.again, counting.new, scan.resumed, capped))
        return scan

    cleanup.linked_chat, cleanup.scan_reactions = timed_link, timed_scan
    try:
        plan = await cleanup.build_plan(
            client, (await client.get_me()).id, Policy(), retention_days=0, now=datetime.now(timezone.utc),
            reaction_state=home.load_state()[0], progress=lambda p: ui.progress(app.scan_line(p)),
        )
    finally:
        ui.progress(None)
        cleanup.linked_chat, cleanup.scan_reactions = real_link, real_scan
        log.handlers[:] = handlers
        log.setLevel(level)
    lines = [plan.stats.as_log(), "", "channels: has_link flag, linked_chat_id in the full info, requests, seconds"]
    lines += [f"  {flag!s:5} {answer:8} {len(s):5} {sum(s):7.0f}" for (flag, answer), s in sorted(links.items())]
    lines += ["", "waits Telethon slept through itself: request, times, seconds"]
    lines += [f"  {name} {waits.count[name]} {waits.seconds[name]}" for name in waits.count] or ["  none"]
    again, new = sum(c[1] for c in chats), sum(c[2] for c in chats)
    lines += ["", f"reaction scan: {len(chats)} chats, read again {again}, new {new}"]
    lines += ["  seconds, read again, new, read before, stopped at the cap"]
    lines += ["  {:7.0f} {:7} {:7} {!s:5} {!s:5}".format(*c) for c in sorted(chats, reverse=True)[:25]]
    ui.say("\n".join(lines))
    return 0


if __name__ == "__main__":
    cli.sweep = measure
    raise SystemExit(cli.main([]))
