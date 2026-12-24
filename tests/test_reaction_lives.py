"""Random lives of an account: no reaction is lost, whatever the order of searches, limits and breakdowns.

Messages arrive in two groups, a channel and its discussion, reactions are put on messages younger than
two weeks, and the program runs with random answers, ticks and limits; some runs break off in the middle.
Two rules hold in every life:
- a run that was not cut short and had no limit leaves no reaction of the ages it was asked about, except
  when it only finished a search cut short on the same day: then the next run finds what came in between;
- after the last run, over all time, there are no reactions left at all, and my own channel post is there.
"""

from __future__ import annotations

import random
from datetime import timedelta

import pytest

from fake import ME, NOW, FakeClient
from test_laptop import no_sleep
from test_reaction_depth import ALL_TIME, OTHER, QUARTER, WEEK, YEAR, Answers, left, react
from tgsweep.app import sweep
from tgsweep.cleanup import Policy
from tgsweep.home import Home

pytestmark = pytest.mark.anyio

LIVES = 300
NEWS = 500


class Trouble(Exception):
    """The connection is gone."""


class ShakyClient(FakeClient):
    """Breaks off after so many messages of the reaction search or after so many removed reactions."""

    reads_left: int | None = None
    sends_left: int | None = None

    async def iter_messages(self, entity, limit=None, **kw):
        async for msg in super().iter_messages(entity, limit, **kw):
            if kw.get("from_user") is None and self.reads_left is not None:
                self.reads_left -= 1
                if self.reads_left < 0:
                    raise Trouble
            yield msg

    async def __call__(self, request):
        if type(request).__name__ == "SendReactionRequest" and self.sends_left is not None:
            self.sends_left -= 1
            if self.sends_left < 0:
                raise Trouble
        return await super().__call__(request)


async def life(seed: int, folder) -> int:
    rnd = random.Random(seed)
    home = Home(folder / str(seed))
    home.ensure()
    client = ShakyClient()
    news = client.add_channel(NEWS, "News", broadcast=True)
    talk = client.add_channel(600, "Talk", dialog=False)
    client.link(news, talk)
    chats = [client.add_channel(100, "G1"), client.add_group(200, "G2"), news, talk]
    client.add_message(talk, ME, "my comment", date=NOW - timedelta(days=1))
    my_post = client.add_message(news, ME, "my post", date=NOW - timedelta(days=1), out=True).id
    save_every = rnd.choice([1, 3, 10, 5000])
    written: dict[tuple[int, int], float] = {}  # (chat, message) -> the day it was written
    liked: set[tuple[int, int]] = set()
    day = 0.0
    cut_on = -10.0  # the day of the last run that was cut short

    def carrying() -> dict[tuple[int, int], float]:
        return {(c.id, i): written[c.id, i] for c in chats for i in left(client, c)}

    async def run(*, retention=0, depth=ALL_TIME, posts=True, pick=None, cap=1000, per_run=300) -> bool:
        policy = Policy().model_copy(update={
            "reactions_scan_cap": cap, "reactions_save_every": save_every, "max_reactions_per_run": per_run,
        })
        ui = Answers(retention=retention, depth=depth, posts=posts, pick=pick)
        when = NOW + timedelta(days=day)
        try:
            return await sweep(client, ui, home, policy=policy, now=lambda: when, sleep=no_sleep) == 0
        except Trouble:
            return False
        finally:
            client.reads_left = client.sends_left = None

    for _ in range(rnd.randint(10, 60)):
        day += rnd.choice([0.01, 0.3, 1, 3, 8, 20, 60])
        event = rnd.random()
        if event < 0.5:
            chat = rnd.choice(chats)
            for _ in range(rnd.randint(1, 8)):
                msg = client.add_message(chat, OTHER, "m", date=NOW + timedelta(days=day))
                written[chat.id, msg.id] = day
                day += rnd.choice([0, 0.01, 0.5])
        elif event < 0.7:
            young = [k for k, born in written.items() if day - born < 14 and k not in liked]
            if young:
                key = rnd.choice(young)
                react(client, next(c for c in chats if c.id == key[0]), key[1])
                liked.add(key)
        elif event < 0.75 and written:
            key = rnd.choice(list(written))
            if key not in liked:
                client.chat_of(next(c for c in chats if c.id == key[0])).messages.pop(key[1])
                written.pop(key)
        else:
            if rnd.random() < 0.5:
                client.reads_left = rnd.choice([None, rnd.randint(0, 40)])
                client.sends_left = rnd.choice([None, rnd.randint(0, 2)])
            retention = rnd.choice([0, 0, 1, 2, 7, 30])
            depth = rnd.choice([d for d in (WEEK, QUARTER, YEAR, ALL_TIME) if d != WEEK or retention < WEEK])
            posts = rnd.random() < 0.7
            pick = rnd.choice([None, lambda rows: [], lambda rows: [i for i in range(len(rows)) if rnd.random() < 0.5]])
            cap = rnd.choice([3, 7, 1000])
            whole = await run(retention=retention, depth=depth, posts=posts, pick=pick, cap=cap,
                              per_run=rnd.choice([1, 2, 300]))
            goes_on = day - cut_on < 1
            if not whole:
                cut_on = day
            if whole and not goes_on and pick is None and (cap == 1000 or depth in (YEAR, ALL_TIME)):
                oldest = float("inf") if depth == ALL_TIME else depth
                missed = {k: born for k, born in carrying().items()
                          if retention < day - born < oldest and (posts or k[0] != NEWS)}
                assert not missed, f"seed {seed}, day {day:.2f}, retention {retention}, depth {depth}: {missed}"
    day += 1.1
    assert await run()
    assert not carrying(), f"seed {seed}, the last run: {carrying()}"
    assert my_post in client.ids_in(news), f"seed {seed}: my own post was deleted"
    return len(liked)


async def test_no_life_loses_a_reaction(tmp_path):
    reactions = 0
    for seed in range(LIVES):
        reactions += await life(seed, tmp_path)
    assert reactions > 800  # the lives are busy enough to mean something
