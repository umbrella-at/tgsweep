"""What is remembered about each chat between searches: what changes it, and what must never slip out of it."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone

import pytest
from telethon import errors, utils
from telethon.tl import functions

from fake import ME, NOW, FakeClient
from test_laptop import ScriptedUI, no_sleep, run_sweep
from test_reaction_limits import add, ago, discussion, found, mine_on, react, search
from tgsweep.app import Stopper, reaction_notes
from tgsweep.cleanup import Plan, Policy, Target, apply_in_batches, build_plan
from tgsweep.home import Home
from tgsweep.i18n import set_lang
from tgsweep.journal import Journal
from tgsweep.reactions import ChatReactions, CutSearch

pytestmark = pytest.mark.anyio


@pytest.fixture
def laptop(tmp_path):
    h = Home(tmp_path / "tgsweep-home")
    h.ensure()
    return h


def failing_history(client, error, *, only=None, times=None) -> list[int]:
    """Walking through a chat's history raises the error, `times` times (None: always). Returns the tries."""
    plain, tries = client.iter_messages, []

    async def broken(entity, limit=None, **kw):
        if kw.get("from_user") is None and (only is None or entity is only) and (times is None or len(tries) < times):
            tries.append(entity.id)
            raise error
        async for msg in plain(entity, limit, **kw):
            yield msg

    client.iter_messages = broken
    return tries


# --- where the next search starts ----------------------------------------------


async def test_flood_wait_on_the_check_of_reactions_found_earlier_is_waited_out():
    client, state, slept = FakeClient(), {}, []
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 60, 5, 1)
    react(client, chat, ids[0])
    await search(client, state)
    client.flood_once["get_messages"] = 7

    async def sleep(seconds):
        slept.append(seconds)

    plan = await build_plan(client, ME, Policy(), retention_days=0, now=NOW, reaction_state=state, sleep=sleep)
    assert slept == [8] and plan.stats.flood_waits == 1
    assert found(plan) == [ids[0]] and plan.stats.history_read == 2  # the old message was not read again


async def test_a_message_between_two_read_parts_is_found_when_those_are_gone():
    """Nothing is left of what was read before: the numbers alone say what is read, and the rest is not."""
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "G")
    gone = add(client, chat, 125, 121)
    await search(client, state, now=ago(days=120))
    liked = add(client, chat, 100, my_reaction=True)
    gone += add(client, chat, 80)
    assert found(await search(client, state)) == []
    for msg_id in gone:
        client.chat_of(chat).messages.pop(msg_id)
    plan = await search(client, state, reactions_window_days=0)
    assert found(plan) == liked and plan.resumed_chats == 1


def test_stretches_that_touch_become_one():
    known = ChatReactions()
    for first, last in [(10, 20), (30, 40), (21, 25), (1, 1), (27, 29), (15, 22)]:
        known.remember(first, last, None)
    assert known.read == [(1, 1), (10, 25), (27, 40)]
    starts = [known.not_due(n, None) for n in (1, 2, 9, 10, 25, 26, 27, 40, 41)]
    assert starts == [(1, None), None, None, (10, None), (10, None), None, (27, None), (27, None), None]


def test_fresh_stretches_become_one_only_with_the_same_date():
    known, before = ChatReactions(), ago(days=1)
    for first, last, on in [(1, 10, before), (11, 20, before), (21, 30, NOW)]:
        known.remember(first, last, on)
    assert known.fresh == [(1, 20, before), (21, 30, NOW)] and known.read == []
    # The new date stands only where the messages were read again, and what was read for good is fresh no more.
    known.remember(15, 22, NOW)
    known.remember(4, 6, None)
    assert known.fresh == [(1, 3, before), (7, 14, before), (15, 30, NOW)] and known.read == [(4, 6)]
    assert [known.is_fresh(n) for n in (3, 4, 6, 7, 30, 31)] == [True, False, False, True, True, False]
    # Fresh ones are due again, unless this search goes on with the one that read them.
    assert [known.not_due(n, None) for n in (2, 5, 20)] == [None, (4, None), None]
    assert [known.not_due(n, NOW) for n in (2, 5, 20)] == [None, (4, None), (15, NOW)]


@pytest.mark.parametrize("days", [0, 3])
async def test_the_reread_days_come_from_the_policy(days):
    client, state = FakeClient(), {}
    add(client, client.add_channel(100, "G"), *range(30, 0, -1))
    costs = [(await search(client, state, reactions_recheck_days=days)).stats.history_read for _ in range(2)]
    assert costs == [30, days]
    with pytest.raises(ValueError):
        Policy(reactions_recheck_days=-1)


KNOWN = ChatReactions([(1, 5), (8, 9)], [(10, 12, ago(days=3)), (13, 20, NOW)], {8, 3}, NOW, ago(days=60))
CUT = CutSearch(NOW, 90, 7)


def test_the_state_file_gives_back_what_was_saved(laptop):
    laptop.save_state({"-1": KNOWN, "-2": ChatReactions()}, CUT)
    assert laptop.load_state() == ({"-1": KNOWN, "-2": ChatReactions()}, CUT)
    laptop.save_state({"-1": KNOWN})
    assert laptop.load_state() == ({"-1": KNOWN}, None)


@pytest.mark.parametrize("content", ['{"version": 5, "reactions": {}}', '["version", 4]', "{broken", '{"version": 4, "reactions": []}'])
def test_a_state_file_this_version_did_not_write_means_nothing_is_known(laptop, content):
    laptop.save_state({"-1": KNOWN}, CUT)
    laptop.state_file.write_text(content, encoding="utf-8")
    assert laptop.load_state() == ({}, None)


DATES = ["yesterday", 7, "2026-11-13T12:00:00"]  # the last one has no time zone


@pytest.mark.parametrize("broken", [
    *({"searched": date} for date in DATES), *({"capped": date} for date in DATES),
    {"read": [[1]]}, {"read": [[5, 1]]}, {"read": [["1", "5"]]}, {"read": None}, {"found": ["3"]}, {"found": 3}, {"found": [[3]]},
    *({"fresh": [[10, 12, date]]} for date in DATES), {"fresh": [[10, 12]]}, {"fresh": [[12, 10, NOW.isoformat()]]}, {"fresh": None},
], ids=str)
def test_a_chat_with_broken_data_is_searched_like_a_new_one_and_the_others_are_not(laptop, broken):
    good = KNOWN.as_json()
    # -4 is what the first build of version 4 wrote: it did not keep the fresh messages apart.
    chats = {"-1": {**good, **broken}, "-2": good, "-3": 5, "-4": {"read": [[1, 5]], "checked": NOW.isoformat(), "found": []}}
    laptop.state_file.write_text(json.dumps({"version": 4, "cut": CUT.as_json(), "reactions": chats}))
    assert laptop.load_state() == ({"-2": KNOWN}, CUT)


@pytest.mark.parametrize("cut", [
    5, [], {}, {"began": NOW.isoformat(), "depth": 90}, *({"began": date, "depth": 90, "retention": 7} for date in DATES),
], ids=str)
def test_a_broken_mark_of_a_cut_search_leaves_the_chats(laptop, cut):
    laptop.state_file.write_text(json.dumps({"version": 4, "cut": cut, "reactions": {"-2": KNOWN.as_json()}}))
    assert laptop.load_state() == ({"-2": KNOWN}, None)


async def test_a_message_read_while_fresh_is_read_until_it_is_two_weeks_old_and_then_never():
    client, state = FakeClient(), {}
    add(client, client.add_channel(100, "G"), 12, 5, 1)
    await search(client, state)
    # On day 10 all three were last read while fresh. By day 20 only the youngest was: it was 11 days old then.
    costs = [(await search(client, state, now=ago(days=-day))).stats.history_read for day in (10, 20, 30)]
    assert costs == [3, 1, 0]


async def test_what_was_read_is_remembered_by_age_and_the_messages_too_young_are_left_as_they_were():
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 30, 9, 8, 3)
    await search(client, state)
    assert list(state.values()) == [ChatReactions([(1, 1)], [(2, 4, NOW)], set(), NOW)]
    client.chat_of(chat).messages.pop(ids[0])
    later = ago(days=-5.5)  # they are 14.5, 13.5 and 8.5 days old now, and the last one is not read
    await search(client, state, now=later, retention=10)
    assert list(state.values()) == [ChatReactions([(1, 2)], [(3, 3, later), (4, 4, NOW)], set(), later)]


# --- a file that cannot be written ------------------------------------------------


async def test_a_file_busy_for_a_moment_does_not_end_the_search(laptop, monkeypatch):
    client, tries, plain = FakeClient(), [], Home.save_state
    for n in range(3):
        add(client, client.add_channel(100 + n, f"G{n}"), 3)

    def busy(self, state, cut):
        tries.append(len(state))
        if len(tries) in (1, 3):
            raise PermissionError(13, "busy")
        plain(self, state, cut)

    monkeypatch.setattr(Home, "save_state", busy)
    assert await run_sweep(client, ScriptedUI(retention=0), laptop) == 0
    assert len(tries) > 3 and tries[-1] == 3 and len(laptop.load_state()[0]) == 3


async def test_a_file_that_cannot_be_written_at_all_is_an_error(laptop, monkeypatch):
    client = FakeClient()
    add(client, client.add_channel(100, "G"), 3)

    def refused(self, state, cut):
        raise PermissionError(13, "read-only")

    monkeypatch.setattr(Home, "save_state", refused)
    with pytest.raises(PermissionError):
        await run_sweep(client, ScriptedUI(retention=0), laptop)


# --- a found reaction is remembered until it is removed --------------------------


async def test_a_reaction_left_for_later_in_the_reread_part_is_remembered():
    """The run stops after the first of two reactions put on messages read long ago."""
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 9, 8, 7, 1)
    await search(client, state)
    for msg_id in ids[:2]:
        react(client, chat, msg_id)
    policy = Policy(max_reactions_per_run=1)
    plan = await search(client, state)
    batches = []
    await apply_in_batches(
        client, plan, plan.targets, policy, me_id=ME, journal=Journal(None), reaction_state=state, sleep=no_sleep,
        save_state=lambda: batches.append(copy.deepcopy(state)), should_stop=lambda: len(batches) == 1,
    )
    assert [known.found for known in batches[0].values()] == [{ids[1]}]
    assert found(await search(client, state)) == [ids[1]]


async def test_a_reaction_left_for_later_is_offered_though_its_message_is_not_read_again():
    """The same stop, ten days after the last check: for the next search this message is too old to be read."""
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 9, 8, 1)
    await search(client, state)
    for msg_id in ids[:2]:
        react(client, chat, msg_id)
    plan, batches = await search(client, state, now=ago(days=-10)), []
    await apply_in_batches(
        client, plan, plan.targets, Policy(max_reactions_per_run=1), me_id=ME, journal=Journal(None),
        reaction_state=state, sleep=no_sleep, save_state=lambda: batches.append(1), should_stop=lambda: bool(batches),
    )
    assert not mine_on(client, chat, ids[0]) and mine_on(client, chat, ids[1])
    assert found(await search(client, state, now=ago(days=-12))) == [ids[1]]


async def test_a_stop_after_the_comments_leaves_the_reactions_for_the_next_run(laptop):
    """My comments in a discussion go first. Without them only the saved state leads back to its reactions."""
    client = FakeClient()
    group, liked = discussion(client, 1, comment=True)
    last = add(client, group, 1)[0]  # the message with the reaction is too old to be read again
    stopper, plain = Stopper(), client.delete_messages

    async def delete_then_stop(*a, **kw):
        stopper.requested = True
        return await plain(*a, **kw)

    client.delete_messages = delete_then_stop
    await run_sweep(client, ScriptedUI(retention=0), laptop, stopper=stopper)
    assert client.ids_in(group) == [liked, last] and mine_on(client, group, liked)
    again = ScriptedUI(retention=0)
    await run_sweep(client, again, laptop)
    assert again.rows == ["News 1 (комментарии к постам): 1 реакция"]
    assert not mine_on(client, group, liked)


async def test_a_reaction_that_failed_in_a_discussion_is_found_again(laptop):
    client = FakeClient()
    group, liked = discussion(client, 1, comment=True)
    client.request_errors[functions.messages.SendReactionRequest] = errors.MessageIdInvalidError(request=None)
    await run_sweep(client, ScriptedUI(retention=0), laptop)
    assert client.ids_in(group) == [liked] and mine_on(client, group, liked)
    client.request_errors.clear()
    again = ScriptedUI(retention=0)
    await run_sweep(client, again, laptop)
    assert again.rows == ["News 1 (комментарии к постам): 1 реакция"]


# --- errors that are not a refused discussion -----------------------------------


@pytest.mark.parametrize("error", [
    errors.FloodWaitError(request=None, capture=1), errors.AuthKeyUnregisteredError(request=None),
], ids=lambda e: type(e).__name__)
async def test_a_long_flood_or_a_lost_session_in_a_discussion_ends_the_search(error):
    client = FakeClient()
    discussion(client, 1, comment=True)
    failing_history(client, error)
    with pytest.raises(type(error)):
        await search(client, {})


async def test_a_flood_wait_that_ends_the_search_keeps_the_chats_before_it(laptop):
    client = FakeClient()
    first, second = client.add_channel(100, "G1"), client.add_channel(101, "G2")
    last = add(client, first, 60, 5)[-1]
    add(client, second, 5)
    tries = failing_history(client, errors.FloodWaitError(request=None, capture=1), only=second)
    with pytest.raises(errors.FloodWaitError):
        await run_sweep(client, ScriptedUI(retention=0), laptop)
    assert len(tries) == 11 and [(k.read, k.fresh) for k in laptop.load_state()[0].values()] == [([(1, 1)], [(last, last, NOW)])]


async def test_a_refused_ordinary_group_still_ends_the_search():
    client = FakeClient()
    add(client, client.add_channel(100, "G"), 3)
    failing_history(client, errors.ChannelPrivateError(request=None))
    with pytest.raises(errors.ChannelPrivateError):
        await search(client, {})


async def test_a_refused_discussion_keeps_what_is_known_about_it():
    client, state = FakeClient(), {}
    group, _ = discussion(client, 1, comment=True)
    client.chat_of(group).messages.popitem()  # the liked one: the first search finds nothing there
    await search(client, state)
    saved = copy.deepcopy(state)
    assert str(utils.get_peer_id(group)) in state
    tries = failing_history(client, errors.ChannelPrivateError(request=None), only=group)
    plan = await search(client, state)
    assert tries == [group.id] and (plan.refused_discussions, plan.resumed_chats) == (1, 0)
    assert state == saved


# --- the whole block, word for word ---------------------------------------------

NOTES = {
    "ru": [
        "Реакции ищу в сообщениях за последние 90 дней, более старые не проверяю.",
        "В каналах ищу только ваши реакции на посты, свои посты удаляйте в самом Telegram.",
        "В чатах, которые уже проверялись, читаю только непрочитанное и 14 дней до прошлой проверки.",
        "Обсуждения каналов, где ваших комментариев не нашлось (реакции там не ищу): 12",
        "Обсуждения каналов, где Telegram не дал проверить реакции: 2",
        "Каналы, где Telegram не дал проверить реакции: 3",
        "За один поиск читаю в чате до 20 000 новых сообщений. Здесь их больше, реакции проверены только с даты:",
        "  Busy: 03.11.2026",
        "  News (комментарии к постам): 28.10.2026",
        "  Feed (реакции на посты): 27.10.2026",
        "Следующий поиск продолжит с более старых сообщений.",
    ],
    "en": [
        "Reactions are searched in messages from the last 90 days, older ones are not checked.",
        "In channels only your reactions to posts are searched, delete your own posts in Telegram itself.",
        "In chats checked before, only what was not read yet and the 14 days before the last check are read.",
        "Channel discussions with none of your comments (reactions there are not searched): 12",
        "Channel discussions where Telegram did not let reactions be checked: 2",
        "Channels where Telegram did not let reactions be checked: 3",
        "One search reads up to 20,000 new messages in a chat. These chats have more, "
        "reactions are checked only from:",
        "  Busy: 2026-11-03",
        "  News (comments on posts): 2026-10-28",
        "  Feed (reactions to posts): 2026-10-27",
        "The next search goes on with older messages.",
    ],
}


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_every_note_word_for_word(lang):
    set_lang(lang)
    targets = [
        Target(None, 1, "Busy", "megagroup", reactions_capped_at=datetime(2026, 11, 3, 9, 30, tzinfo=timezone.utc)),
        Target(None, 2, "Calm", "megagroup", reaction_ids=[7]),
        Target(None, 3, "News", "comments", reactions_capped_at=datetime(2026, 10, 28, tzinfo=timezone.utc)),
        Target(None, 4, "Feed", "posts", reactions_capped_at=datetime(2026, 10, 27, tzinfo=timezone.utc)),
    ]
    plan = Plan("p", NOW, 0, NOW, targets, resumed_chats=4, quiet_discussions=12, refused_discussions=2, refused_channels=3)
    assert reaction_notes(plan, Policy(reactions_on_posts=True)) == NOTES[lang]


@pytest.mark.parametrize("lang, words", [
    ("ru", "Реакции ищу в сообщениях за всё время."), ("en", "Reactions are searched in all messages, however old."),
])
def test_a_search_of_all_time_names_no_window(lang, words):
    set_lang(lang)
    assert reaction_notes(Plan("p", NOW, 0, NOW, []), Policy(reactions_window_days=0)) == [words]


def test_only_the_window_is_named_when_there_is_nothing_more_to_say():
    assert reaction_notes(Plan("p", NOW, 0, NOW, []), Policy()) == NOTES["ru"][:1]


async def test_the_notes_stand_between_the_skipped_chats_and_the_question(laptop):
    client = FakeClient()
    client.add_channel(300, "Mine", creator=True)
    add(client, client.add_channel(100, "G"), 3, sender=ME)
    ui = ScriptedUI(retention=0, pick=lambda rows: ui.lines.append("PICK") or [])
    await run_sweep(client, ui, laptop)
    lines = ui.text.splitlines()
    at = lines.index(NOTES["ru"][0])
    assert lines[at - 1].startswith("  чаты, которые вы создали") and lines[at + 1] == "PICK"


async def test_the_date_is_of_the_last_message_read_also_when_the_reread_part_comes_first():
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "Busy")
    add(client, chat, *(36 - i / 10 for i in range(350)))
    for last in (250, 150, 50):
        plan = await search(client, state, reactions_scan_cap=100)
        assert [t.reactions_capped_at for t in plan.targets] == [ago(days=36 - last / 10)]
    plan = await search(client, state, reactions_scan_cap=100)
    assert plan.targets == []  # 50 were left, all read


async def test_the_date_when_the_cap_comes_right_after_a_part_read_before():
    """The new messages took the whole cap, then came the part read before: it counts as checked too."""
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "Busy")
    ages = [60 - i / 10 for i in range(150)]
    add(client, chat, *ages)
    await search(client, state, reactions_scan_cap=100)  # leaves the oldest 50
    add(client, chat, *(40 - i / 10 for i in range(100)))
    plan = await search(client, state, reactions_scan_cap=100)
    assert [t.reactions_capped_at for t in plan.targets] == [ago(days=ages[49])]


async def test_a_long_history_may_ask_to_wait_many_times():
    """The search gives up after ten waits in a row, not after ten waits in a chat of a million messages."""
    client, slept = FakeClient(), []
    chat = client.add_channel(100, "Huge")
    ids = add(client, chat, *range(30, 0, -1), my_reaction=True)
    plain = client.iter_messages

    async def one_at_a_time(entity, limit=None, **kw):
        async for msg in plain(entity, limit, **kw):
            yield msg
            if kw.get("from_user") is None:
                raise errors.FloodWaitError(request=None, capture=1)

    async def sleep(seconds):
        slept.append(seconds)
        assert len(slept) <= 30, "the same messages are read over and over"

    client.iter_messages = one_at_a_time
    plan = await build_plan(client, ME, Policy(), retention_days=0, now=NOW, reaction_state={}, sleep=sleep)
    assert found(plan) == ids and len(slept) == 30


async def test_an_endless_wait_for_whose_reactions_these_are_ends_the_search():
    client, slept = FakeClient(), []
    chat = client.add_channel(100, "G")
    add(client, chat, *range(9, 0, -1), my_reaction=True, min_reactions=True)
    client.request_errors[functions.messages.GetMessagesReactionsRequest] = errors.FloodWaitError(request=None, capture=1)

    async def sleep(seconds):
        slept.append(seconds)

    with pytest.raises(errors.FloodWaitError):
        await build_plan(client, ME, Policy(reactions_save_every=2), retention_days=0, now=NOW, reaction_state={}, sleep=sleep)
    assert len(slept) == 5
