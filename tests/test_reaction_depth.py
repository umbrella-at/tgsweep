"""How far back reactions are searched, where a search goes on, and reactions on channel posts (issue #12)."""

from __future__ import annotations

import json
import re
from datetime import timedelta

import pytest
from telethon import errors
from telethon.tl import types

from fake import ME, NOW, FakeClient
from test_laptop import ScriptedUI, no_sleep
from tgsweep.app import sweep
from tgsweep.cleanup import Policy
from tgsweep.home import Home
from tgsweep.i18n import set_lang

pytestmark = pytest.mark.anyio

OTHER = 4000
WEEK, QUARTER, YEAR, ALL_TIME, NONE = 7, 90, 365, 0, -1
DEPTHS = {
    "За 7 дней, быстро": WEEK,
    "За 90 дней": QUARTER,
    "За год, может занять несколько часов": YEAR,
    "За всё время, дольше всего": ALL_TIME,
    "Не искать реакции": NONE,
}


@pytest.fixture
def laptop(tmp_path):
    h = Home(tmp_path / "tgsweep-home")
    h.ensure()
    return h


class Answers(ScriptedUI):
    """Answers the three questions and records what was offered; depth or posts None is Ctrl+C."""

    def __init__(self, *, depth=QUARTER, posts=False, **kw):
        super().__init__(**kw)
        self.depth, self.posts, self.asked = depth, posts, []

    async def choose(self, question, choices, default=None):
        values = dict(choices)
        self.asked.append((question, [label for label, _ in choices], next((x for x, v in choices if v == default), None)))
        if question == "Какие ваши сообщения удалить?":
            return self.retention
        if question == "На сообщениях за какой срок искать ваши реакции?":
            return None if self.depth is None else next(v for label, v in values.items() if DEPTHS[label] == self.depth)
        assert question == "Искать реакции и на постах каналов?"
        return None if self.posts is None else values["Да" if self.posts else "Нет"]


async def run(client, home, *, day=0.0, retention=0, depth=QUARTER, posts=False, pick=None, **policy):
    """One whole run of the program `day` days after NOW; without pick every row found is confirmed."""
    ui = Answers(retention=retention, depth=depth, posts=posts, pick=pick)
    when = NOW + timedelta(days=day)
    assert await sweep(client, ui, home, policy=Policy(**policy), now=lambda: when, sleep=no_sleep) == 0
    return ui


def leave(rows):
    return []


def add(client, chat, *days, **kw) -> list[int]:
    """One message of somebody else for every age in days, the oldest first."""
    return [client.add_message(chat, OTHER, "m", date=NOW - timedelta(days=d), **kw).id for d in days]


def react(client, chat, msg_id) -> None:
    donor = client.add_message(chat, OTHER, "donor", my_reaction=True)
    client.chat_of(chat).messages.pop(donor.id)
    msg = client.chat_of(chat).messages[msg_id]
    msg.reactions, msg._fake_my_reaction = donor.reactions, True


def left(client, chat) -> list[int]:
    """Messages of the chat that still carry my reaction."""
    return [i for i, m in sorted(client.chat_of(chat).messages.items())
            if m.reactions and any(r.chosen_order is not None for r in m.reactions.results)]


def reads(client) -> list[tuple[int, int]]:
    """(chat, message) for every message the reaction search was given; searches by sender are not counted."""
    plain, seen = client.iter_messages, []

    async def counted(entity, limit=None, **kw):
        async for msg in plain(entity, limit, **kw):
            if kw.get("from_user") is None:
                seen.append((entity.id, msg.id))
            yield msg

    client.iter_messages = counted
    return seen


def cut_after(client, n, error=KeyboardInterrupt):
    """The reaction search breaks off after n messages; returns a function that mends it."""
    plain, given = client.iter_messages, [0]

    async def cut(entity, limit=None, **kw):
        async for msg in plain(entity, limit, **kw):
            if kw.get("from_user") is None:
                if given[0] >= n:
                    raise error
                given[0] += 1
            yield msg

    client.iter_messages = cut
    return lambda: setattr(client, "iter_messages", plain)


# --- the questions -------------------------------------------------------------


async def test_the_questions_and_their_defaults(laptop):
    client = FakeClient()
    client.add_channel(100, "G")
    ui = await run(client, laptop)
    assert [q for q, _, _ in ui.asked] == [
        "Какие ваши сообщения удалить?",
        "На сообщениях за какой срок искать ваши реакции?",
        "Искать реакции и на постах каналов?",
    ]
    assert ui.asked[1][1:] == (list(DEPTHS), "За 90 дней")
    assert ui.asked[2][1:] == (["Нет", "Да"], "Нет")


@pytest.mark.parametrize("retention, week", [(0, True), (1, True), (2, True), (7, False), (30, False)])
async def test_a_week_is_not_offered_when_only_older_messages_are_deleted(laptop, retention, week):
    ui = await run(FakeClient(), laptop, retention=retention)
    assert ("За 7 дней, быстро" in ui.asked[1][1]) is week and len(ui.asked[1][1]) == 4 + week


async def test_without_reactions_no_history_is_read_and_channels_are_not_asked_about(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    add(client, chat, 5, my_reaction=True)
    mine = client.add_message(chat, ME, "mine", date=NOW - timedelta(days=3)).id
    seen = reads(client)
    ui = await run(client, laptop, depth=NONE)
    assert len(ui.asked) == 2 and seen == [] and len(left(client, chat)) == 1
    assert mine not in client.ids_in(chat)
    assert "Реакции не ищу: так вы выбрали." in ui.text and "за последние" not in ui.text


@pytest.mark.parametrize("answers", [{"depth": None}, {"posts": None}])
async def test_ctrl_c_at_a_new_question_ends_the_run(laptop, answers):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    client.add_message(chat, ME, "mine")
    seen = reads(client)
    ui = await run(client, laptop, **answers)
    assert "Ничего не удалено." in ui.text and seen == [] and len(client.ids_in(chat)) == 1


async def test_enter_takes_the_default_in_a_real_terminal():
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from tgsweep.ui import TerminalUI

    with create_pipe_input() as pipe:
        ui = TerminalUI(input=pipe, output=DummyOutput())
        pipe.send_text("\r")
        assert await ui.choose("Q", [("a", 7), ("b", 90), ("c", 0)], default=90) == 90
        pipe.send_text("\r")
        assert await ui.choose("Q", [("a", 1), ("b", 0)], default=0) == 0
        pipe.send_text("\r")
        assert await ui.choose("Q", [("a", 7), ("b", 90)]) == 7


# --- the age chosen --------------------------------------------------------------


@pytest.mark.parametrize("depth, expected", [(WEEK, 1), (QUARTER, 2), (YEAR, 3), (ALL_TIME, 4)])
async def test_reactions_are_removed_only_on_messages_of_the_age_chosen(laptop, depth, expected):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 900, 300, 60, 3, my_reaction=True)
    await run(client, laptop, depth=depth)
    assert left(client, chat) == ids[: 4 - expected]


async def test_a_short_search_does_not_mark_older_messages_as_checked(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    old, _ = add(client, chat, 60, 3, my_reaction=True)
    await run(client, laptop, depth=WEEK)
    assert left(client, chat) == [old]
    await run(client, laptop, day=1, depth=QUARTER)
    assert left(client, chat) == []


async def test_a_short_search_does_not_forget_a_long_one(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    add(client, chat, *range(800, 0, -1))
    await run(client, laptop, depth=ALL_TIME)
    await run(client, laptop, day=1, depth=WEEK)
    seen = reads(client)
    await run(client, laptop, day=2, depth=ALL_TIME)
    assert len(seen) <= 20  # the two weeks before the last check, not 800 messages


async def test_a_short_search_does_not_replace_the_two_weeks_read_again(laptop):
    """A reaction put later on a 12 days old message: a week's search does not see it, the next long one must."""
    client = FakeClient()
    chat = client.add_channel(100, "G")
    msg, _ = add(client, chat, 12, 1)
    await run(client, laptop, depth=QUARTER)
    react(client, chat, msg)
    await run(client, laptop, day=3, depth=WEEK)
    await run(client, laptop, day=10, depth=QUARTER)
    assert left(client, chat) == []


async def test_a_search_of_older_messages_does_not_mark_the_fresh_ones_as_checked(laptop):
    """'Older than 30 days' reads nothing fresher: a reaction put there after the last check must be found later."""
    client = FakeClient()
    chat = client.add_channel(100, "G")
    _, msg = add(client, chat, 50, 5)
    await run(client, laptop)
    react(client, chat, msg)
    await run(client, laptop, day=20, retention=30)
    assert left(client, chat) == [msg]
    await run(client, laptop, day=21)
    assert left(client, chat) == []


# --- the limit of one search -------------------------------------------------------


async def test_at_the_limit_the_oldest_messages_are_left_for_the_next_search(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "Busy")
    add(client, chat, *[80 - n * 0.3 for n in range(250)], my_reaction=True)  # 80 to 5.3 days old
    ui = await run(client, laptop, reactions_scan_cap=100)
    assert left(client, chat) == list(range(1, 151))
    assert ("За один поиск читаю в чате до 100 новых сообщений. Здесь их больше, реакции проверены только с даты:\n"
            "  Busy: ") in ui.text
    assert "Следующий поиск продолжит с более старых сообщений." in ui.text
    await run(client, laptop, day=0.1, reactions_scan_cap=100)
    assert left(client, chat) == list(range(1, 51))
    ui = await run(client, laptop, day=0.2, reactions_scan_cap=100)
    assert left(client, chat) == [] and "За один поиск" not in ui.text


@pytest.mark.parametrize("depth, whole", [(WEEK, False), (QUARTER, False), (YEAR, True), (ALL_TIME, True)])
async def test_a_year_and_all_time_have_no_limit(laptop, depth, whole):
    client = FakeClient()
    chat = client.add_channel(100, "Busy")
    add(client, chat, *[6 - n * 0.01 for n in range(250)], my_reaction=True)
    ui = await run(client, laptop, depth=depth, reactions_scan_cap=100)
    assert (left(client, chat) == []) is whole and ("За один поиск" in ui.text) is not whole


# --- a search cut short ---------------------------------------------------------------


async def test_a_long_chat_cut_short_goes_on_from_the_last_saved_part(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "Huge")
    add(client, chat, *[600 - n * 0.04 for n in range(12000)])
    react(client, chat, 11500)
    react(client, chat, 40)
    short = client.chat_of(chat).messages[11600]  # Telegram gave this one in the short form: whose reaction, is asked apart
    donor = client.add_message(chat, OTHER, "donor", my_reaction=True, min_reactions=True)
    client.chat_of(chat).messages.pop(donor.id)
    short.reactions, short._fake_my_reaction = donor.reactions, True
    mend = cut_after(client, 11000)
    with pytest.raises(KeyboardInterrupt):
        await run(client, laptop, depth=ALL_TIME)
    mend()
    seen = reads(client)
    ui = await run(client, laptop, day=0.1, depth=ALL_TIME)
    assert ui.rows == ["Huge: 3 реакции"]
    assert left(client, chat) == [] and len(seen) < 3000


async def test_a_flood_wait_does_not_read_twice_or_skip(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    ids = add(client, chat, *range(30, 0, -1), my_reaction=True)
    seen = reads(client)
    plain, waits = client.iter_messages, [errors.FloodWaitError(None, 5), errors.FloodWaitError(None, 5)]

    async def slowed(entity, limit=None, **kw):
        async for msg in plain(entity, limit, **kw):
            yield msg
            if kw.get("from_user") is None and msg.id in (20, 7) and waits:
                raise waits.pop()

    client.iter_messages = slowed
    ui = await run(client, laptop, pick=leave)
    assert waits == [] and ui.rows == ["G: 30 реакций"]
    assert sorted(i for _, i in seen) == ids


# --- reactions found and not removed -----------------------------------------------------


async def test_a_reaction_left_alone_is_offered_again_without_reading_the_chat_again(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    add(client, chat, *range(80, 0, -1))
    react(client, chat, 5)
    assert (await run(client, laptop, pick=leave)).rows == ["G: 1 реакция"]
    seen = reads(client)
    assert (await run(client, laptop, day=1)).rows == ["G: 1 реакция"]
    assert left(client, chat) == [] and len(seen) <= 16


async def test_a_reaction_taken_back_in_telegram_is_not_offered_again(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    gone, kept, deleted = add(client, chat, 50, 40, 30, my_reaction=True)
    await run(client, laptop, pick=leave)
    client.chat_of(chat).messages[gone].reactions = None
    client.chat_of(chat).messages.pop(deleted)
    assert (await run(client, laptop, day=1, pick=leave)).rows == ["G: 1 реакция"]
    assert left(client, chat) == [kept]


async def test_a_reaction_found_earlier_is_not_removed_outside_the_age_chosen(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    old, _ = add(client, chat, 60, 3, my_reaction=True)
    await run(client, laptop, pick=leave)
    await run(client, laptop, day=1, depth=WEEK)
    assert left(client, chat) == [old]
    await run(client, laptop, day=1.1)
    assert left(client, chat) == []


async def test_a_reaction_telegram_refused_to_remove_is_offered_again(laptop):
    from telethon.tl.functions.messages import SendReactionRequest

    client = FakeClient()
    chat = client.add_channel(100, "G")
    add(client, chat, 50, my_reaction=True)
    client.request_errors[SendReactionRequest] = errors.RPCError(None, "REACTION_REFUSED", 400)
    await run(client, laptop)
    assert len(left(client, chat)) == 1
    client.request_errors.clear()
    await run(client, laptop, day=30)
    assert left(client, chat) == []


# --- channel posts --------------------------------------------------------------------------


def channels(client):
    """A channel I read, a channel I write posts in, and one I created: my reaction and a post of mine in each."""
    out = [client.add_channel(500, "News", broadcast=True), client.add_channel(501, "Work", broadcast=True),
           client.add_channel(502, "My own", broadcast=True, creator=True)]
    for channel in out:
        add(client, channel, 20, my_reaction=True)
        client.add_message(channel, ME, "my post", date=NOW - timedelta(days=10), out=True)
        signed = client.add_message(channel, ME, "my signed post", date=NOW - timedelta(days=9), out=True)
        signed.from_id, signed._sender_id = types.PeerUser(ME), ME  # a channel that shows its authors
    return out


async def test_channel_posts_are_left_alone_by_default(laptop):
    client = FakeClient()
    all_three = channels(client)
    seen = reads(client)
    ui = await run(client, laptop)
    assert seen == [] and all(len(left(client, c)) == 1 for c in all_three)
    assert "  каналы (свои посты удаляйте в самом Telegram, комментарии к постам ищу отдельно): 3" in ui.text


async def test_on_channel_posts_only_reactions_are_removed(laptop):
    client = FakeClient()
    news, work, own = channels(client)
    ui = await run(client, laptop, posts=True)
    assert sorted(ui.rows) == ["News (реакции на посты): 1 реакция", "Work (реакции на посты): 1 реакция"]
    assert [len(left(client, c)) for c in (news, work, own)] == [0, 0, 1]
    assert [len(client.ids_in(c)) for c in (news, work, own)] == [3, 3, 3] and client.delete_calls == []
    assert "В каналах ищу только ваши реакции на посты, свои посты удаляйте в самом Telegram." in ui.text
    assert "чаты, которые вы создали" in ui.text and "каналы (" not in ui.text


async def test_channels_switched_on_later_are_read_from_the_start(laptop):
    client = FakeClient()
    news, *_ = channels(client)
    await run(client, laptop)
    await run(client, laptop, day=1, posts=True)
    assert left(client, news) == []


async def test_a_paid_reaction_is_not_offered(laptop):
    """Telegram does not take Stars back: offering such a reaction would find it again after every run."""
    client = FakeClient()
    news = client.add_channel(500, "News", broadcast=True)
    paid, both = add(client, news, 20, 10, my_reaction=True)
    stars = types.ReactionCount(reaction=types.ReactionPaid(), count=5, chosen_order=0)
    client.chat_of(news).messages[paid].reactions = types.MessageReactions(results=[stars])
    client.chat_of(news).messages[both].reactions.results.append(stars)
    ui = await run(client, laptop, posts=True, pick=leave)
    assert ui.rows == ["News (реакции на посты): 1 реакция"]


# --- the state file ---------------------------------------------------------------------------


async def test_the_state_file_holds_numbers_and_dates_only(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "Secret name")
    client.add_message(chat, OTHER, "secret text", date=NOW - timedelta(days=3), my_reaction=True)
    await run(client, laptop, pick=leave)
    text = laptop.state_file.read_text(encoding="utf-8")
    assert json.loads(text)["version"] == 4 and "ecret" not in text


@pytest.mark.parametrize("content", [
    '{"version": 3, "reaction_scan": {"-1000000000100": 1}, "reaction_checked": {"-1000000000100": "2026-11-01T00:00:00+00:00"}}',
    '{"version": 4}', '{"version": 4, "reactions": 5}', '{"version": 4, "reactions": {"-1000000000100": {"read": "x"}}}',
    "[]", "{", "",
])
async def test_an_older_or_broken_state_file_only_costs_a_longer_search(laptop, content):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    add(client, chat, 60, 3, my_reaction=True)
    laptop.state_file.write_text(content, encoding="utf-8")
    await run(client, laptop)
    assert left(client, chat) == []


# --- English -------------------------------------------------------------------------------------


async def test_the_new_questions_in_english(laptop):
    asked = []

    class English(ScriptedUI):
        async def choose(self, question, choices, default=None):
            asked.append((question, [label for label, _ in choices]))
            return choices[0][1] if default is None else default

    set_lang("en")
    try:
        client = FakeClient()
        client.add_channel(100, "G")
        assert await sweep(client, English(), laptop, now=lambda: NOW, sleep=no_sleep) == 0
    finally:
        set_lang("ru")
    assert asked[1:] == [
        ("How far back should tgsweep look for your reactions?",
         ["Last 7 days, quick", "Last 90 days", "Last year, can take several hours", "All time, takes the longest",
          "Do not look for reactions"]),
        ("Look for your reactions on channel posts too?", ["No", "Yes"]),
    ]
    assert not any(re.search("[а-яА-Я]", q + "".join(labels)) for q, labels in asked)
