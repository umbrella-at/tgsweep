"""Saved positions of the reaction search: what moves them, and what must never slip past one."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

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

pytestmark = pytest.mark.anyio


@pytest.fixture
def laptop(tmp_path):
    h = Home(tmp_path / "tgsweep-home")
    h.ensure()
    return h


def failing_history(client, error, *, only=None, times=None) -> list[int]:
    """Reading a chat's history oldest first raises the error, `times` times (None: always). Returns the tries."""
    plain, tries = client.iter_messages, []

    async def broken(entity, limit=None, **kw):
        if kw.get("reverse") and (only is None or entity is only) and (times is None or len(tries) < times):
            tries.append(entity.id)
            raise error
        async for msg in plain(entity, limit, **kw):
            yield msg

    client.iter_messages = broken
    return tries


# --- where the next search starts ----------------------------------------------


async def test_flood_wait_on_the_date_of_the_position_is_waited_out():
    client, state, slept = FakeClient(), {}, []
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 60, 5, 1)
    await search(client, state)
    react(client, chat, ids[1])
    plain = client.iter_messages

    async def flaky(entity, limit=None, **kw):
        if limit == 1 and not slept:
            raise errors.FloodWaitError(request=None, capture=7)
        async for msg in plain(entity, limit, **kw):
            yield msg

    async def sleep(seconds):
        slept.append(seconds)

    client.iter_messages = flaky
    plan = await build_plan(client, ME, Policy(), retention_days=0, now=NOW, reaction_state=state, sleep=sleep)
    assert slept == [8] and plan.stats.flood_waits == 1
    assert found(plan) == [ids[1]] and plan.stats.history_read == 2  # still from the position, not the window


async def test_nothing_left_up_to_the_position_starts_from_the_window():
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "G")
    gone = add(client, chat, 50, 40)
    await search(client, state)
    for msg_id in gone:
        client.chat_of(chat).messages.pop(msg_id)
    liked = add(client, chat, 80, my_reaction=True)
    plan = await search(client, state)
    assert found(plan) == liked and plan.resumed_chats == 0


async def test_the_reread_days_come_from_the_policy():
    client, state = FakeClient(), {}
    add(client, client.add_channel(100, "G"), *range(30, 0, -1))
    await search(client, state)
    assert [(await search(client, state, reactions_recheck_days=days)).stats.history_read for days in (0, 3)] == [1, 4]
    with pytest.raises(ValueError):
        Policy(reactions_recheck_days=-1)


@pytest.mark.parametrize("content", ['{"version": 3, "reaction_scan": {"-1": 5}}', '["version", 2]', "{broken"])
def test_a_state_file_this_version_did_not_write_means_no_positions(laptop, content):
    laptop.save_state({"-1": 5})
    assert laptop.load_state() == {"-1": 5}
    laptop.state_file.write_text(content, encoding="utf-8")
    assert laptop.load_state() == {}


# --- a found reaction never slips past the position -----------------------------


async def test_a_reaction_left_for_later_in_the_reread_part_keeps_the_position():
    """The run stops after the first of two reactions put on messages read long ago."""
    client, state = FakeClient(), {}
    chat = client.add_channel(100, "G")
    ids = add(client, chat, 9, 8, 7, 1)
    await search(client, state)
    saved = dict(state)
    assert list(saved.values()) == [ids[3]]
    for msg_id in ids[:2]:
        react(client, chat, msg_id)
    policy = Policy(max_reactions_per_run=1)
    plan = await search(client, state)
    batches = []
    await apply_in_batches(
        client, plan, plan.targets, policy, me_id=ME, journal=Journal(None), reaction_state=state, sleep=no_sleep,
        save_state=lambda: batches.append(dict(state)), should_stop=lambda: len(batches) == 1,
    )
    assert batches[0] == saved and state == saved
    assert found(await search(client, state)) == [ids[1]]


async def test_a_stop_after_the_comments_leaves_the_reactions_for_the_next_run(laptop):
    """My comments in a discussion go first. Without them only a saved position leads back to its reactions."""
    client = FakeClient()
    group, liked = discussion(client, 1, comment=True)
    last = add(client, group, 1)[0]  # more than two weeks after the reaction: a position here would lose it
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


async def test_a_refused_ordinary_group_still_ends_the_search():
    client = FakeClient()
    add(client, client.add_channel(100, "G"), 3)
    failing_history(client, errors.ChannelPrivateError(request=None))
    with pytest.raises(errors.ChannelPrivateError):
        await search(client, {})


async def test_a_refused_discussion_keeps_its_position():
    client, state = FakeClient(), {}
    group, _ = discussion(client, 1, comment=True)
    client.chat_of(group).messages.popitem()  # the liked one: the first search finds nothing there
    await search(client, state)
    saved = json.dumps(state)
    assert str(utils.get_peer_id(group)) in state
    tries = failing_history(client, errors.ChannelPrivateError(request=None), only=group)
    plan = await search(client, state)
    assert tries == [group.id] and (plan.refused_discussions, plan.resumed_chats) == (1, 0)
    assert json.dumps(state) == saved


# --- the whole block, word for word ---------------------------------------------

NOTES = {
    "ru": [
        "Реакции ищу в сообщениях за последние 90 дней, более старые не проверяю.",
        "В чатах, которые уже проверялись, читаю новые сообщения и 14 дней до прошлой проверки.",
        "Обсуждения каналов, где ваших комментариев не нашлось (реакции там не ищу): 12",
        "Обсуждения каналов, где Telegram не дал проверить реакции: 2",
        "За один поиск читаю в чате до 20 000 новых сообщений. Здесь их больше, реакции проверены только до даты:",
        "  Busy: 03.11.2026",
        "  News (комментарии к постам): 28.10.2026",
        "Следующий поиск пойдёт дальше, если снять найденные в этих чатах реакции.",
    ],
    "en": [
        "Reactions are searched in messages from the last 90 days, older ones are not checked.",
        "In chats checked before, only new messages and the 14 days before the last check are read.",
        "Channel discussions with none of your comments (reactions there are not searched): 12",
        "Channel discussions where Telegram did not let reactions be checked: 2",
        "One search reads up to 20,000 new messages in a chat. These chats have more, "
        "reactions are checked only up to:",
        "  Busy: 2026-11-03",
        "  News (comments on posts): 2026-10-28",
        "The next search goes further once the reactions found in these chats are removed.",
    ],
}


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_every_note_word_for_word(lang):
    set_lang(lang)
    targets = [
        Target(None, 1, "Busy", "megagroup", reactions_capped_at=datetime(2026, 11, 3, 9, 30, tzinfo=timezone.utc)),
        Target(None, 2, "Calm", "megagroup", reaction_scan_to=7),
        Target(None, 3, "News", "comments", reactions_capped_at=datetime(2026, 10, 28, tzinfo=timezone.utc)),
    ]
    plan = Plan("p", NOW, 0, NOW, targets, resumed_chats=4, quiet_discussions=12, refused_discussions=2)
    assert reaction_notes(plan, Policy()) == NOTES[lang]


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
    add(client, chat, *(60 - i / 10 for i in range(350)))
    for last in (99, 199, 299):
        plan = await search(client, state, reactions_scan_cap=100)
        assert [t.reactions_capped_at for t in plan.targets] == [ago(days=60 - last / 10)]
    plan = await search(client, state, reactions_scan_cap=100)
    assert [t.reactions_capped_at for t in plan.targets] == [None]  # 50 were left, all read
