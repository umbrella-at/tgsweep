"""What the live check of 0.5.0 showed on a real account (24 December 2026)."""

from __future__ import annotations

import subprocess
from datetime import timedelta

import pytest
from telethon import errors
from telethon.tl import types
from telethon.tl.functions.messages import SendReactionRequest

from fake import ME, NOW, FakeClient
from test_reaction_depth import NONE, Answers, add, leave, run
from tgsweep.app import sweep
from tgsweep.home import Home
from tgsweep.i18n import detect_lang

pytestmark = pytest.mark.anyio

NOTE = "«Ранняя переписка» - это начало того же чата: Telegram хранит его отдельно. Чтобы удалить всё, отметьте обе строки."


@pytest.fixture
def laptop(tmp_path):
    h = Home(tmp_path / "tgsweep-home")
    h.ensure()
    return h


class Asked(Answers):
    """Keeps the question about the chats too."""

    picked: str | None = None

    async def pick(self, question, rows):
        self.picked = question
        return await super().pick(question, rows)


async def question(client, laptop, **answers) -> str:
    ui = Asked(pick=leave, **answers)
    assert await sweep(client, ui, laptop, now=lambda: NOW) == 0
    return ui.picked


# --- the question names what will go -------------------------------------------------


async def test_the_question_names_reactions_when_there_are_any(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    client.add_message(chat, ME, "mine", date=NOW - timedelta(days=1))
    assert await question(client, laptop) == "Отметьте чаты, где удалить ваши сообщения:"
    add(client, chat, 0.5, my_reaction=True)
    assert await question(client, laptop) == "Отметьте чаты, где удалить ваши сообщения и реакции:"
    assert await question(client, laptop, depth=NONE) == "Отметьте чаты, где удалить ваши сообщения:"


async def test_nothing_is_promised_to_be_remembered_when_reactions_are_not_searched(laptop):
    client = FakeClient()
    client.add_channel(100, "G")
    said = (await run(client, laptop, depth=NONE)).text
    assert "Ищу ваши сообщения в группах и комментарии к постам. Обычно это несколько минут." in said
    assert "запомнится" not in said
    assert "проверенное запомнится" in (await run(client, laptop)).text


# --- a reaction that is gone already --------------------------------------------------


async def test_a_reaction_already_gone_is_not_a_failure(laptop):
    """A post and its copy in the discussion seem to share a reaction: once one is taken back, so is the other."""
    client = FakeClient()
    chat = client.add_channel(100, "G")
    add(client, chat, 5, my_reaction=True)
    client.request_errors[SendReactionRequest] = errors.MessageNotModifiedError(None)
    ui = await run(client, laptop)
    assert "снято реакций: 1." in ui.text and "Не удалось" not in ui.text


async def test_any_other_refusal_is_still_a_failure(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "G")
    add(client, chat, 5, my_reaction=True)
    client.request_errors[SendReactionRequest] = errors.MessageIdInvalidError(None)
    ui = await run(client, laptop)
    assert "снято реакций: 0." in ui.text and "Не удалось удалить: 1." in ui.text


# --- a group that became a supergroup --------------------------------------------------


def grown(client, title="Crypto 3.0"):
    """In the app it is one chat; Telegram keeps the messages from before the change in the old group."""
    new = client.add_channel(300, title)
    another = client.add_channel(400, "Another")
    old = client.add_group(200, title)
    old.migrated_to, old.deactivated = types.InputChannel(channel_id=new.id, access_hash=new.access_hash), True
    return new, another, old


async def test_the_older_part_of_a_chat_is_named_and_stands_next_to_it(laptop):
    client = FakeClient()
    new, another, old = grown(client)
    for chat, n in ((new, 2), (another, 1), (old, 3)):
        for _ in range(n):
            client.add_message(chat, ME, "mine", date=NOW - timedelta(days=40))
    ui = await run(client, laptop, pick=lambda rows: [1])
    assert ui.rows == ["Crypto 3.0: 2 сообщения", "Crypto 3.0 (ранняя переписка): 3 сообщения", "Another: 1 сообщение"]
    assert NOTE in ui.text
    assert [len(client.ids_in(chat)) for chat in (new, another, old)] == [2, 1, 0]  # the row ticked is the one cleaned


async def test_the_older_part_alone_is_named_too(laptop):
    client = FakeClient()
    *_, old = grown(client)
    client.add_message(old, ME, "mine", date=NOW - timedelta(days=40))
    ui = await run(client, laptop, pick=leave)
    assert ui.rows == ["Crypto 3.0 (ранняя переписка): 1 сообщение"]


async def test_no_note_without_an_older_part(laptop):
    client = FakeClient()
    client.add_message(client.add_group(200, "Small"), ME, "mine")
    ui = await run(client, laptop, pick=leave)
    assert ui.rows == ["Small: 1 сообщение"] and "анняя переписка" not in ui.text


# --- the language on a Mac ----------------------------------------------------------------


def broken():
    raise subprocess.TimeoutExpired(cmd="defaults", timeout=2)


@pytest.mark.parametrize("env, mac, expected", [
    ({"LANG": "ru_RU.UTF-8"}, lambda: ["en-RU", "ru-RU"], "en"),  # iTerm sets LANG by the region
    ({"LANG": "en_US.UTF-8"}, lambda: ["ru-RU", "en-US"], "ru"),
    ({"LC_ALL": "ru_RU.UTF-8"}, lambda: ["en-RU"], "ru"),  # nobody sets this one by the region
    ({"LANG": "ru_RU.UTF-8"}, broken, "ru"),
    ({"LANG": "ru_RU.UTF-8"}, lambda: [], "ru"),
    ({}, broken, "en"),
])
async def test_on_a_mac_the_system_language_comes_before_lang(env, mac, expected):
    assert detect_lang(env, "darwin", mac, broken) == expected
