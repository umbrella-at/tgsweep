"""Where the reaction search looks and where it stops: nothing is left out without a word (issue #12)."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from telethon import errors, utils

from fake import ME, NOW, FakeClient
from test_laptop import ScriptedUI, no_sleep, run_sweep
from tgsweep.cleanup import Policy, build_plan, keep_empty_scans
from tgsweep.home import Home
from tgsweep.i18n import set_lang

pytestmark = pytest.mark.anyio

OTHER = 4000
WINDOW = "Реакции ищу в сообщениях за последние 90 дней, более старые не проверяю."
RECHECKED = "В чатах, которые уже проверялись, читаю новые сообщения и 14 дней до прошлой проверки."
QUIET = "Обсуждения каналов, где ваших комментариев не нашлось (реакции там не ищу): 3"
CLOSED = "Обсуждения каналов, где Telegram не дал проверить реакции: 1"
CAPPED = "За один поиск читаю в чате до 100 новых сообщений. Здесь их больше, реакции проверены только до даты:"
CAPPED_NEXT = "Следующий поиск пойдёт дальше, если снять найденные в этих чатах реакции."
CHANNELS = "каналы (свои посты и реакции на посты убирайте в самом Telegram, комментарии к постам ищу отдельно): 1"


@pytest.fixture
def laptop(tmp_path):
    h = Home(tmp_path / "tgsweep-home")
    h.ensure()
    return h


def ago(**kw):
    return NOW - timedelta(**kw)


def add(client, chat, *days, sender=OTHER, **kw) -> list[int]:
    """One message for every age in days, the oldest first."""
    return [client.add_message(chat, sender, "m", date=ago(days=d), **kw).id for d in days]


def react(client, chat, msg_id: int) -> None:
    """I put a reaction on a message that is already in the chat."""
    donor = client.add_message(chat, OTHER, "donor", my_reaction=True)
    client.chat_of(chat).messages.pop(donor.id)
    msg = client.chat_of(chat).messages[msg_id]
    msg.reactions, msg._fake_my_reaction = donor.reactions, True


def mine_on(client, chat, msg_id: int) -> bool:
    return client.chat_of(chat).messages[msg_id].reactions.results[0].chosen_order is not None


def history_reads(client, chat) -> int:
    pid = utils.get_peer_id(chat)
    return sum(1 for name, c in client.calls if name == "iter_messages" and c["entity"] == pid and c["reverse"])


async def search(client, state, *, retention=0, now=NOW, **policy):
    plan = await build_plan(client, ME, Policy(**policy), retention_days=retention, now=now,
                            reaction_state=state, sleep=no_sleep)
    keep_empty_scans(plan, state)
    return plan


def found(plan) -> list[int]:
    return [i for t in plan.targets for i in t.reaction_ids]


def discussion(client, n: int, *, comment: bool):
    """A channel I read and its discussion group I never joined: the group and a comment with my reaction."""
    channel = client.add_channel(500 + n, f"News {n}", broadcast=True)
    group = client.add_channel(600 + n, f"News {n} chat", dialog=False)
    client.link(channel, group)
    if comment:
        add(client, group, 20, sender=ME)
    return group, add(client, group, 19, my_reaction=True)[0]


# --- a reaction put after the message was read ---------------------------------


async def test_a_reaction_put_later_on_a_read_message_is_found():
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 5, 4, 1)
    assert found(await search(client, state)) == []
    react(client, chat, ids[0])
    assert found(await search(client, state, now=NOW + timedelta(days=1))) == [ids[0]]


async def test_the_next_search_reads_two_weeks_back_not_the_whole_window():
    client, state = FakeClient(), {}
    add(client, client.add_channel(100, "G"), *range(80, 0, -1))
    assert (await search(client, state)).stats.history_read == 80
    assert 14 <= (await search(client, state)).stats.history_read <= 16


async def test_a_long_break_leaves_no_gap():
    """The last search was 120 days ago: everything since then is read, not only the last 90 days."""
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "G")
    add(client, chat, 121)
    await search(client, state, now=ago(days=120))
    liked = add(client, chat, 100, my_reaction=True)
    assert found(await search(client, state)) == liked


async def test_a_search_for_older_messages_does_not_move_the_position_back():
    client, state = FakeClient(), {}
    add(client, client.add_channel(100, "G"), 40, 10, 1)
    await search(client, state)
    before = json.dumps(state, default=str)
    await search(client, state, retention=7)
    assert json.dumps(state, default=str) == before


async def test_flood_wait_inside_the_reread_part_loses_nothing():
    client, state, waited = FakeClient(), {}, []
    chat = client.add_channel(100, "G")
    ids = add(client, chat, *range(10, 0, -1))
    await search(client, state)
    react(client, chat, ids[1])
    react(client, chat, ids[8])
    plain = client.iter_messages

    async def flaky(entity, limit=None, **kw):
        n = 0
        async for msg in plain(entity, limit, **kw):
            if kw.get("reverse") and n == 5 and not waited:
                waited.append(True)
                raise errors.FloodWaitError(request=None, capture=3)
            n += 1
            yield msg

    client.iter_messages = flaky
    assert found(await search(client, state)) == [ids[1], ids[8]]
    assert waited


async def test_positions_saved_by_older_versions_are_not_used(laptop):
    """0.4.0 moved past reactions put later: the first search of this version reads the window again."""
    client = FakeClient()
    chat = client.add_channel(100, "G")
    liked = add(client, chat, 60, my_reaction=True)[0]
    last = add(client, chat, 1)[0]
    old = {"reaction_scan": {str(utils.get_peer_id(chat)): last}}
    laptop.state_file.write_text(json.dumps(old), encoding="utf-8")
    first, second = ScriptedUI(retention=0), ScriptedUI(retention=0)
    await run_sweep(client, first, laptop)
    assert first.rows == ["G: 1 реакция"] and not mine_on(client, chat, liked)
    await run_sweep(client, second, laptop)
    assert RECHECKED in second.text and RECHECKED not in first.text  # its own positions are used


# --- the cap on one chat -------------------------------------------------------


async def test_a_busy_chat_is_read_to_the_end_over_several_searches():
    """Two weeks hold more messages than the cap: reading them again must not eat the cap."""
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "Busy")
    ids = add(client, chat, *(5 - i / 1000 for i in range(250)))
    react(client, chat, ids[240])
    runs = [found(await search(client, state, reactions_scan_cap=100)) for _ in range(3)]
    assert runs == [[], [], [ids[240]]]


@pytest.mark.parametrize("lang, date", [("ru", "%d.%m.%Y"), ("en", "%Y-%m-%d")])
async def test_the_run_names_the_chat_and_the_date_where_it_stopped(laptop, lang, date):
    set_lang(lang)
    client = FakeClient()
    ages = [80 - i / 24 for i in range(150)]
    add(client, client.add_channel(100, "Busy"), *ages)
    # Exactly the cap, and one message too fresh for this search: nothing is left out here.
    add(client, client.add_channel(101, "Calm"), *ages[:100], 0.1)
    ui = ScriptedUI(retention=1)
    await run_sweep(client, ui, laptop, policy=Policy(reactions_scan_cap=100))
    lines = ui.text.splitlines()
    stopped = f"  Busy: {ago(days=ages[99]).strftime(date)}"
    assert stopped in lines and not any(line.startswith("  Calm") for line in lines)
    if lang == "ru":
        at = lines.index(CAPPED)
        assert lines[at + 1:at + 3] == [stopped, CAPPED_NEXT]


# --- the program says where it looked ------------------------------------------


async def test_the_window_is_named_even_when_nothing_is_found(laptop):
    client = FakeClient()
    add(client, client.add_channel(100, "G"), 120, my_reaction=True)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop)
    assert ui.rows is None  # nothing to offer
    assert WINDOW in ui.text.splitlines()
    assert RECHECKED not in ui.text and "За один поиск" not in ui.text


async def test_the_numbers_come_from_the_policy(laptop):
    client = FakeClient()
    add(client, client.add_channel(100, "G"), 3)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop, policy=Policy(reactions_window_days=21))
    assert "за последние 21 день," in ui.text


async def test_no_word_about_reactions_when_they_are_not_searched(laptop):
    client = FakeClient()
    add(client, client.add_channel(100, "G"), 3)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop, policy=Policy(include_reactions=False))
    assert "Реакции ищу" not in ui.text


async def test_channel_posts_stay_untouched_and_the_run_says_so(laptop):
    client = FakeClient()
    channel = client.add_channel(500, "News", broadcast=True)
    post = add(client, channel, 3, my_reaction=True)[0]
    add(client, channel, 3, sender=ME)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop)
    assert CHANNELS in ui.text
    assert history_reads(client, channel) == 0 and client.delete_calls == [] and mine_on(client, channel, post)


# --- discussion groups I never joined ------------------------------------------


async def test_reactions_are_found_where_i_commented_and_later_too(laptop):
    client = FakeClient()
    group, liked = discussion(client, 1, comment=True)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop)
    assert ui.rows == ["News 1 (комментарии к постам): 1 комментарий, 1 реакция"]
    assert not mine_on(client, group, liked)
    later = add(client, group, 1, my_reaction=True)[0]  # my comment is gone, the saved position is there
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop)
    assert ui.rows == ["News 1 (комментарии к постам): 1 реакция"]
    assert not mine_on(client, group, later)


async def test_discussions_without_my_comments_are_counted_not_read(laptop):
    client = FakeClient()
    quiet = [discussion(client, n, comment=False)[0] for n in (1, 2, 3)]
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop)
    assert [history_reads(client, g) for g in quiet] == [0, 0, 0]
    assert QUIET in ui.text.splitlines()


async def test_a_refused_discussion_does_not_stop_the_search(laptop):
    client = FakeClient()
    closed, _ = discussion(client, 1, comment=True)
    add(client, client.add_channel(100, "G"), 3, sender=ME)
    plain = client.iter_messages

    async def refusing(entity, limit=None, **kw):
        if kw.get("reverse") and entity is closed:
            raise errors.ChannelPrivateError(request=None)
        async for msg in plain(entity, limit, **kw):
            yield msg

    client.iter_messages = refusing
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    assert await run_sweep(client, ui, laptop) == 0
    assert sorted(ui.rows) == ["G: 1 сообщение", "News 1 (комментарии к постам): 1 комментарий"]
    assert CLOSED in ui.text.splitlines()
