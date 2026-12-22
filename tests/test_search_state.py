"""What a search leaves behind, and what the next one reads again."""

from __future__ import annotations

from datetime import timedelta

import pytest

from fake import ME, NOW, FakeClient
from test_laptop import ScriptedUI, no_sleep
from test_reaction_limits import add, discussion, mine_on, react, search
from tgsweep.app import sweep
from tgsweep.cleanup import Policy
from tgsweep.home import Home

pytestmark = pytest.mark.anyio


@pytest.fixture
def laptop(tmp_path):
    h = Home(tmp_path / "tgsweep-home")
    h.ensure()
    return h


def reads(client) -> list[tuple[int, int]]:
    """Every message the reaction search is given, as (chat id, message id): it asks for no sender."""
    plain, seen = client.iter_messages, []

    async def counted(entity, limit=None, **kw):
        async for msg in plain(entity, limit, **kw):
            if kw.get("from_user") is None:
                seen.append((entity.id, msg.id))
            yield msg

    client.iter_messages = counted
    return seen


async def run(client, home, *, day=0.0, retention=0, pick=None, **policy) -> ScriptedUI:
    """One whole run of the program `day` days after NOW."""
    ui = ScriptedUI(retention=retention, pick=pick)
    when = NOW + timedelta(days=day)
    assert await sweep(client, ui, home, policy=Policy(**policy), now=lambda: when, sleep=no_sleep) == 0
    return ui


# --- what is read again ----------------------------------------------------------


async def test_a_chat_that_lags_behind_is_not_read_again(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "Busy")
    ids = add(client, chat, *[80 - n * 0.1 for n in range(500)])  # 80 to 30 days old
    await run(client, laptop, reactions_scan_cap=100)
    seen = reads(client)
    await run(client, laptop, day=1, reactions_scan_cap=100)
    # Nothing the last check read was fresh, so only messages before that part are read. One message shows
    # where the part begins, and one over the cap may be given out before the search stops.
    assert [i for _, i in seen][1:101] == ids[300:400][::-1]
    assert len(seen) <= 102


async def test_the_days_are_counted_from_the_last_check_not_from_the_last_message():
    client, state = FakeClient(), {}
    add(client, client.add_channel(100, "Slow"), 20, 13, 10)
    await search(client, state)
    # 20 days old at the last check: not read; 13 and 10: read again
    assert (await search(client, state, now=NOW + timedelta(days=1))).stats.history_read == 2


async def test_a_late_reaction_is_found_after_a_long_break(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "Slow")
    ids = add(client, chat, 40, 3)
    await run(client, laptop)
    react(client, chat, ids[1])
    ui = await run(client, laptop, day=60)
    assert ui.rows == ["Slow: 1 реакция"]
    assert not mine_on(client, chat, ids[1])


async def test_a_search_of_older_messages_leaves_the_fresh_ones_for_the_next_check(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 12, 5, 1)
    await run(client, laptop)
    react(client, chat, ids[1])
    await run(client, laptop, day=20, retention=30)  # reads the first message only, the rest is too fresh for it
    ui = await run(client, laptop, day=21)
    assert ui.rows == ["G: 1 реакция"]


async def test_a_reaction_left_in_place_is_offered_again(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 10, 2)
    await run(client, laptop)
    react(client, chat, ids[0])
    for day in (1, 9, 40):
        ui = await run(client, laptop, day=day, pick=lambda rows: [])
        assert ui.rows == ["G: 1 реакция"], day


# --- a search cut short ------------------------------------------------------------


@pytest.mark.parametrize("error", [KeyboardInterrupt, ConnectionError])
async def test_a_search_cut_short_keeps_the_chats_it_finished(laptop, error):
    client = FakeClient()
    chats = [client.add_channel(100 + n, f"G{n}") for n in range(4)]
    ids = [add(client, chat, *range(60, 50, -1), 5) for chat in chats]
    react(client, chats[1], ids[1][0])
    plain = client.iter_messages

    async def cut(entity, limit=None, **kw):
        async for msg in plain(entity, limit, **kw):
            if kw.get("from_user") is None and entity is chats[3]:
                raise error
            yield msg

    client.iter_messages = cut
    with pytest.raises(error):
        await sweep(client, ScriptedUI(), laptop, now=lambda: NOW, sleep=no_sleep)
    client.iter_messages = plain
    seen = reads(client)
    ui = await run(client, laptop, day=1)
    again = {n: [i for c, i in seen if c == chat.id] for n, chat in enumerate(chats)}
    # In a finished chat: the fresh message, and the first of the old ones, which are then jumped over.
    assert again == {n: ids[n][:-3:-1] for n in range(3)} | {3: ids[3][::-1]}
    assert ui.rows == ["G1: 1 реакция"]  # found by the cut search, offered by the next one


async def test_a_cut_search_brings_the_next_one_back_to_a_reaction_in_a_discussion(laptop):
    client = FakeClient()
    group, liked = discussion(client, 1, comment=True)
    last = client.add_channel(100, "Last")
    add(client, last, 5)
    plain = client.iter_messages

    async def cut(entity, limit=None, **kw):
        async for msg in plain(entity, limit, **kw):
            if kw.get("from_user") is None and entity is last:
                raise KeyboardInterrupt
            yield msg

    client.iter_messages = cut
    with pytest.raises(KeyboardInterrupt):
        await sweep(client, ScriptedUI(), laptop, now=lambda: NOW, sleep=no_sleep)
    client.iter_messages = plain
    mine = [m.id for m in client.chat_of(group).messages.values() if m.sender_id == ME]
    for i in mine:  # removed by hand meanwhile
        client.chat_of(group).messages.pop(i)
    await run(client, laptop, day=1)
    assert not mine_on(client, group, liked)
