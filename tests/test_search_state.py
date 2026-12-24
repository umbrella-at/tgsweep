"""What a search leaves behind, and what the next one reads again."""

from __future__ import annotations

from datetime import timedelta

import pytest
from telethon.tl import functions

from fake import ME, NOW, FakeClient
from test_laptop import ScriptedUI, no_sleep
from test_reaction_depth import NONE, Answers, cut_after
from test_reaction_limits import RECHECKED, add, ago, discussion, mine_on, react, search
from tgsweep.app import sweep
from tgsweep.cleanup import Policy
from tgsweep.home import Home
from tgsweep.i18n import set_lang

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
    # Nothing the last search read was fresh, so only messages before that part are read. One message shows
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


# --- going on with a search cut short ------------------------------------------------

GOING_ON = {
    "ru": "Продолжаю прерванный поиск: прочитанное заново не читаю. Реакцию, поставленную на такое сообщение после "
    "остановки, найдёт следующий поиск.",
    "en": "Going on with the search that was cut short: what it read is not read again. A reaction put on such a "
    "message after it stopped is found by the next search.",
}
SEARCHING = {"ru": "Ищу ваши сообщения", "en": "Looking for your messages"}


async def cut_search(client, home, after: int, *, day=0.0, **policy) -> None:
    """A run stopped with Ctrl+C after so many messages of the reaction search."""
    mend = cut_after(client, after)
    with pytest.raises(KeyboardInterrupt):
        await run(client, home, day=day, **policy)
    mend()


def two_groups() -> tuple[FakeClient, list, list[list[int]]]:
    client = FakeClient()
    chats = [client.add_channel(100 + n, f"G{n}") for n in range(2)]
    return client, chats, [add(client, chat, *range(20, 0, -1)) for chat in chats]


@pytest.mark.parametrize("lang", ["ru", "en"])
async def test_the_search_that_goes_on_says_so_before_it_starts(laptop, lang):
    set_lang(lang)
    client, _, _ = two_groups()
    await cut_search(client, laptop, 30)
    lines = (await run(client, laptop, day=0.5)).text.splitlines()
    assert lines[lines.index(GOING_ON[lang]) + 1].startswith(SEARCHING[lang])
    assert GOING_ON[lang] not in (await run(client, laptop, day=0.6)).text


async def test_the_day_is_counted_from_the_first_start(laptop):
    client, _, _ = two_groups()
    await cut_search(client, laptop, 25)
    await cut_search(client, laptop, 5, day=0.6, reactions_save_every=1)
    assert laptop.load_state()[1].began == NOW
    assert GOING_ON["ru"] not in (await run(client, laptop, day=1.2)).text


async def test_a_clock_set_back_starts_a_search_of_its_own(laptop):
    client, _, _ = two_groups()
    await cut_search(client, laptop, 25)
    assert GOING_ON["ru"] not in (await run(client, laptop, day=-0.5)).text


async def test_reactions_found_before_the_cut_are_checked_and_offered(laptop):
    client, chats, ids = two_groups()
    for msg_id in ids[0][:2]:
        react(client, chats[0], msg_id)
    await cut_search(client, laptop, 25)
    client.chat_of(chats[0]).messages[ids[0][1]].reactions = None  # taken back in Telegram meanwhile
    seen = reads(client)
    ui = await run(client, laptop, day=0.1, pick=lambda rows: [])
    assert ui.rows == ["G0: 1 реакция"] and {chat for chat, _ in seen} == {101}
    assert laptop.load_state()[0][str(-1000000000100)].found == {ids[0][0]}


async def test_only_an_earlier_search_counts_as_a_check_of_the_chat(laptop):
    """The part read before the cut is this very search, and nothing of it is read again."""
    client, chats, _ = two_groups()
    await cut_search(client, laptop, 25, reactions_save_every=1)
    assert RECHECKED not in (await run(client, laptop, day=0.1)).text
    await cut_search(client, laptop, 5, day=2)
    assert RECHECKED in (await run(client, laptop, day=2.1)).text


async def test_the_limit_of_a_chat_finished_before_the_cut_is_named_with_its_date(laptop):
    client = FakeClient()
    busy, last = client.add_channel(100, "Busy"), client.add_channel(101, "Last")
    add(client, busy, *(60 - n / 10 for n in range(300)))
    add(client, last, 5, 4)
    await cut_search(client, laptop, 102, reactions_scan_cap=100)
    seen = reads(client)
    ui = await run(client, laptop, day=0.1, reactions_scan_cap=100)
    assert {chat for chat, _ in seen} == {101}
    date = ago(days=60 - 200 / 10)  # the oldest of the hundred that were read
    assert f"\n  Busy: {date:%d.%m.%Y}\n" in ui.text


async def test_a_run_without_reactions_deletes_and_the_cut_search_still_goes_on(laptop):
    client, chats, _ = two_groups()
    await cut_search(client, laptop, 30)
    mine = client.add_message(chats[0], ME, "mine", date=NOW).id
    ui = Answers(depth=NONE)
    assert await sweep(client, ui, laptop, now=lambda: NOW + timedelta(days=0.1), sleep=no_sleep) == 0
    assert mine not in client.ids_in(chats[0]) and GOING_ON["ru"] not in ui.text
    assert GOING_ON["ru"] in (await run(client, laptop, day=0.2)).text


async def test_a_deletion_cut_short_is_not_a_search_cut_short(laptop):
    client, chats, ids = two_groups()
    react(client, chats[0], ids[0][0])

    client.request_errors[functions.messages.SendReactionRequest] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        await run(client, laptop)
    client.request_errors.clear()
    ui = await run(client, laptop, day=0.1)
    assert ui.rows == ["G0: 1 реакция"] and GOING_ON["ru"] not in ui.text
