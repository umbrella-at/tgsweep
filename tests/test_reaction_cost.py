"""How much history the searches read on a big account: a search never costs more than it should.

The model is the account of the author at 1/100: 38 groups, 7,260 messages a day, ten groups hold 91% of
them. One message here stands for a hundred, so the limit of 20,000 is 200, and 890 messages read are about
ten minutes of a real search.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from fake import NOW, FakeClient
from test_laptop import no_sleep
from test_reaction_depth import ALL_TIME, OTHER, QUARTER, WEEK, Answers, cut_after, leave, react, reads
from tgsweep.app import sweep
from tgsweep.cleanup import Policy
from tgsweep.home import Home

pytestmark = pytest.mark.anyio

A_DAY = [20, 15, 10, 7, 5, 3, 2.5, 1.5, 1.1, 0.9] + [0.235] * 28  # messages of each group
LIMITS = {"reactions_scan_cap": 200, "reactions_save_every": 50}
FIRST = 2310  # what a first search of 90 days reads here, give or take the edges of the days
AFTER_A_CUT = 270  # a cut may cost one more limit in the group it hit, and the part that was not saved
GOES_ON = "Продолжаю прерванный поиск: прочитанное заново не читаю."


@pytest.fixture
def laptop(tmp_path):
    h = Home(tmp_path / "tgsweep-home")
    h.ensure()
    return h


class Account:
    def __init__(self, home):
        self.home, self.client = home, FakeClient()
        self.groups = [self.client.add_channel(100 + n, f"G{n}") for n in range(len(A_DAY))]
        self.lived_to = -100.0
        self.live(0)
        self.seen = reads(self.client)

    def live(self, day: float) -> None:
        """People go on writing in the groups up to this day."""
        for group, rate in zip(self.groups, A_DAY):
            at = self.lived_to + 0.5 / rate
            while at < day:
                self.client.add_message(group, OTHER, "m", date=NOW + timedelta(days=at))
                at += 1 / rate
        self.lived_to = day

    async def search(self, day: float = 0.0, *, cut: int | None = None, pick=leave, **answers) -> tuple[int, str]:
        """How many messages the search read, and what the program said."""
        self.seen.clear()
        mend = cut_after(self.client, cut) if cut is not None else None
        ui = Answers(pick=pick, **answers)
        run = sweep(self.client, ui, self.home, policy=Policy(**LIMITS), now=lambda: NOW + timedelta(days=day), sleep=no_sleep)
        if mend is None:
            assert await run == 0
        else:
            with pytest.raises(KeyboardInterrupt):
                await run
            mend()
        return len(self.seen), ui.text


async def test_the_model_is_as_big_as_it_says(laptop):
    read, said = await Account(laptop).search()
    assert abs(read - FIRST) < 40
    assert said.count("\n  G") == 7  # seven groups have more than one search reads


@pytest.mark.parametrize("cut", [300, 500, 1200, 2100])
async def test_a_search_cut_short_and_the_one_that_goes_on_cost_as_much_as_one(laptop, cut):
    account = Account(laptop)
    await account.search(cut=cut)
    read, said = await account.search(0.01)
    assert cut + read < FIRST + AFTER_A_CUT and GOES_ON in said
    assert said.count("\n  G") in (6, 7)  # groups finished before the cut are named too; the one it hit may be done now
    assert GOES_ON not in (await account.search(0.02))[1]


async def test_a_search_cut_short_twice_goes_on_twice(laptop):
    account = Account(laptop)
    await account.search(cut=700)
    await account.search(0.1, cut=700)
    read, said = await account.search(0.2)
    assert 1400 + read < FIRST + 2 * AFTER_A_CUT and GOES_ON in said


async def test_a_busy_group_cut_in_the_middle_is_not_read_twice(laptop):
    """Everything in it is younger than two weeks, so without the memory of the cut all of it would be due again."""
    account = Account(laptop)
    busy = account.client.add_channel(99, "Busy")
    account.client.dialog_ids.insert(0, account.client.dialog_ids.pop())
    for n in range(3000):
        account.client.add_message(busy, OTHER, "m", date=NOW - timedelta(days=10 - n / 300))
    whole = (await Account(Home(laptop.root / "other")).search(depth=ALL_TIME))[0] + 3000
    await account.search(depth=ALL_TIME, cut=2000)
    read, _ = await account.search(0.1, depth=ALL_TIME)
    assert 2000 + read <= whole + LIMITS["reactions_save_every"]


async def test_a_search_without_reactions_in_between_does_not_end_the_cut_one(laptop):
    account = Account(laptop)
    await account.search(cut=1200)
    read, said = await account.search(0.1, depth=-1)
    assert read == 0 and GOES_ON not in said
    read, said = await account.search(0.2)
    assert 1200 + read < FIRST + AFTER_A_CUT and GOES_ON in said


@pytest.mark.parametrize("day, answers", [(1.1, {}), (0.1, {"depth": WEEK}), (0.1, {"retention": 1})])
async def test_a_later_or_another_search_is_a_search_of_its_own(laptop, day, answers):
    account = Account(laptop)
    await account.search(cut=1200)
    assert GOES_ON not in (await account.search(day, **answers))[1]


async def test_a_reaction_put_between_the_two_parts_is_found_by_the_next_search(laptop):
    account = Account(laptop)
    busy = account.groups[0]
    await account.search(cut=1200)
    react(account.client, busy, max(account.client.ids_in(busy)))
    _, said = await account.search(0.1)
    assert GOES_ON in said and "G0: 1 реакция" not in said
    ui = Answers()
    await sweep(account.client, ui, laptop, policy=Policy(**LIMITS), now=lambda: NOW + timedelta(days=0.2), sleep=no_sleep)
    assert ui.rows == ["G0: 1 реакция"]


async def test_after_weeks_of_short_searches_a_long_one_is_not_endless(laptop):
    account = Account(laptop)
    await account.search()
    for week in range(1, 13):
        account.live(week * 7)
        assert (await account.search(week * 7, depth=WEEK))[0] < 600
    assert (await account.search(84.1, depth=QUARTER))[0] < FIRST * 1.45
    assert (await account.search(84.2, depth=QUARTER))[0] < FIRST


async def test_after_a_long_break_the_searches_get_shorter_again(laptop):
    account = Account(laptop)
    await account.search()
    account.live(100)
    cost = [(await account.search(100 + n / 10))[0] for n in range(3)]
    assert cost[0] < FIRST * 1.05 and cost[0] > cost[1] > cost[2]
