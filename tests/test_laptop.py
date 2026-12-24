"""tgsweep on a laptop: the whole interactive run, driven by a scripted UI over the fake client."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import stat
import sys
import tomllib
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from telethon.tl import types

from fake import ME, NOW, FakeClient
from tgsweep import app, cli, home as home_mod, i18n
from tgsweep.app import Stopper, sweep
from tgsweep.cleanup import Policy
from tgsweep.errors import ConfigError
from tgsweep.home import Home, load_credentials, parse_credentials
from tgsweep.i18n import plural

pytestmark = pytest.mark.anyio

FRESH = NOW - timedelta(hours=2)
OLD = NOW - timedelta(days=40)
GOOD_HASH = "0123456789abcdef0123456789abcdef"
# Windows has no POSIX modes: there the data folder is private because it sits in the user profile.
POSIX_MODES = sys.platform != "win32"


def assert_mode(path, expected: int) -> None:
    if POSIX_MODES:
        assert stat.S_IMODE(os.stat(path).st_mode) == expected


class ScriptedUI:
    def __init__(self, *, retention=0, pick=None, confirm=None, keep_login=False, asks=None, secrets=None):
        self.retention = retention
        self.pick_rows = pick if pick is not None else (lambda rows: list(range(len(rows))))
        self.confirm = confirm
        self.keep_login = keep_login
        self.asks = list(asks or [])
        self.secrets = list(secrets or [])
        self.lines: list[str] = []
        self.rows: list[str] | None = None
        self.questions: list[str] = []
        self.secret_prompts: list[str] = []
        self.status: list[str | None] = []
        self.transients: list[int] = []  # how many lines were said when each transient block closed

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def say(self, text):
        self.lines.append(text)

    def progress(self, text):
        self.status.append(text)

    @contextlib.contextmanager
    def transient(self):
        # A transcript keeps every line, as an output without escape codes does.
        try:
            yield SimpleNamespace(colors=False, show=self.say, clear=lambda: None)
        finally:
            self.transients.append(len(self.lines))

    def ask(self, prompt):
        self.questions.append(prompt)
        return self.asks.pop(0)

    async def type_in(self, prompt):
        self.questions.append(prompt)
        expected = re.fullmatch(r"(?:Чтобы подтвердить, введите число|To confirm, type the number) (\d+):", prompt).group(1)
        return self.confirm(expected) if self.confirm else expected

    def ask_secret(self, prompt):
        self.secret_prompts.append(prompt)
        return self.secrets.pop(0)

    async def choose(self, question, choices, default=None):
        if default is not None:  # the questions about reactions: Enter alone
            return default
        assert [v for _, v in choices] == [0, 1, 2, 7, 30]
        return self.retention

    async def pick(self, question, rows):
        self.rows = rows
        return self.pick_rows(rows)

    async def yes_no(self, question, default):
        assert default is True  # leaving the computer signed out is the default
        return not self.keep_login


async def no_sleep(_):
    return None


@pytest.fixture
def laptop(tmp_path):
    h = Home(tmp_path / "tgsweep-home")
    h.ensure()
    return h


def world():
    client = FakeClient()
    chat = client.add_channel(100, "Chat with friends")
    other = client.add_channel(200, "Work chat")
    mine_created = client.add_channel(300, "My own group", creator=True)
    friend = client.add_user(3000, "Friend")
    fresh = [client.add_message(chat, ME, f"today {i}", date=FRESH).id for i in range(5)]
    old = [client.add_message(chat, ME, "old", date=OLD).id]
    theirs = client.add_message(chat, 4000, "not mine", date=FRESH).id
    work = client.add_message(other, ME, "work", date=FRESH).id
    created = client.add_message(mine_created, ME, "mine in my group", date=FRESH).id
    dm = client.add_message(friend, ME, "private", date=FRESH).id
    return client, dict(chat=chat, other=other, created=mine_created, friend=friend,
                        fresh=fresh, old=old, theirs=theirs, work=work, created_msg=created, dm=dm)


async def run_sweep(client, ui, home, **kw):
    return await sweep(client, ui, home, now=lambda: NOW, sleep=no_sleep, **kw)


def pick_titled(title):
    return lambda rows: [i for i, r in enumerate(rows) if r.startswith(title)]


# --- the run -----------------------------------------------------------------


async def test_all_deletes_todays_messages_in_the_ticked_chat_only(laptop):
    client, w = world()
    ui = ScriptedUI(retention=0, pick=pick_titled("Chat with friends"))
    assert await run_sweep(client, ui, laptop) == 0
    left = client.ids_in(w["chat"])
    assert not set(w["fresh"]) & set(left) and not set(w["old"]) & set(left)
    assert w["theirs"] in left
    assert w["work"] in client.ids_in(w["other"])  # not ticked
    assert w["created_msg"] in client.ids_in(w["created"])  # created by me: never offered
    assert w["dm"] in client.ids_in(w["friend"])  # private chat: never opened
    assert "Удалено сообщений: 6" in ui.text
    assert laptop.journal_file.exists()
    records = [json.loads(line) for line in laptop.journal_file.read_text().splitlines()]
    assert {r["msg_id"] for r in records if r["result"] == "deleted"} == set(w["fresh"]) | set(w["old"])
    assert all("text" not in r and "message" not in r for r in records)


async def test_picker_never_lists_private_or_own_chats(laptop):
    client, w = world()
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    await run_sweep(client, ui, laptop)
    assert ui.rows == ["Chat with friends: 6 сообщений", "Work chat: 1 сообщение"]
    assert "личные чаты и боты (их не открываю): 1" in ui.text
    assert "чаты, которые вы создали" in ui.text


async def test_one_day_leaves_fresh_messages_and_says_how_to_take_them(laptop):
    """The reported case: a chat full of messages from the last day, and 'nothing to delete'."""
    client, w = world()
    client.chat_of(w["chat"]).messages.pop(w["old"][0])
    ui = ScriptedUI(retention=1)
    assert await run_sweep(client, ui, laptop) == 0
    assert client.delete_calls == []
    assert "ваших сообщений старше 1 дня нет" in ui.text
    assert "«Все, даже сегодняшние»" in ui.text


async def test_thirty_days_takes_only_old_ones(laptop):
    client, w = world()
    ui = ScriptedUI(retention=30)
    await run_sweep(client, ui, laptop)
    left = client.ids_in(w["chat"])
    assert not set(w["old"]) & set(left)
    assert set(w["fresh"]) <= set(left)


async def test_wrong_number_deletes_nothing(laptop):
    client, w = world()
    ui = ScriptedUI(retention=0, confirm=lambda expected: str(int(expected) + 1))
    assert await run_sweep(client, ui, laptop) == 0
    assert client.delete_calls == []
    assert "Число не совпало, ничего не удалено." in ui.text


async def test_confirmation_asks_for_the_exact_total(laptop):
    client, w = world()
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop)
    assert "Чтобы подтвердить, введите число 7:" in ui.questions  # 6 in one chat, 1 in the other


async def test_nothing_ticked_deletes_nothing(laptop):
    client, w = world()
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    assert await run_sweep(client, ui, laptop) == 0
    assert client.delete_calls == []
    assert "Ни один чат не отмечен" in ui.text


async def test_backing_out_of_the_question_deletes_nothing(laptop):
    client, w = world()
    ui = ScriptedUI(retention=None)
    assert await run_sweep(client, ui, laptop) == 0
    assert client.delete_calls == [] and ui.rows is None


async def test_more_than_the_limit_goes_in_batches_until_done(laptop):
    client, w = world()
    ui = ScriptedUI(retention=0, pick=pick_titled("Chat with friends"))
    await run_sweep(client, ui, laptop, policy=Policy(max_messages_per_run=4, include_reactions=False))
    assert not set(w["fresh"] + w["old"]) & set(client.ids_in(w["chat"]))
    assert [len(ids) for _, ids in client.delete_calls] == [4, 2]
    assert "Удаляю: 4 из 6 (66%) · Chat with friends" in ui.status
    assert "Удаляю: 6 из 6 (100%) · Chat with friends" in ui.status
    assert ui.status[-1] is None  # the status line is gone before the report


async def test_status_line_is_removed_when_the_deletion_fails(laptop):
    client, w = world()

    async def offline(*a, **kw):
        raise ConnectionError("offline")

    client.delete_messages = offline
    ui = ScriptedUI(retention=0, pick=pick_titled("Chat with friends"))
    with pytest.raises(ConnectionError):
        await run_sweep(client, ui, laptop, policy=Policy(include_reactions=False))
    assert ui.status[-1] is None and any(s and s.startswith("Удаляю: 0 из 6") for s in ui.status)


async def test_stop_request_ends_between_batches(laptop):
    client, w = world()
    stopper = Stopper()
    calls = {"n": 0}
    real = client.delete_messages

    async def delete_then_stop(*a, **kw):
        calls["n"] += 1
        stopper.requested = True
        return await real(*a, **kw)

    client.delete_messages = delete_then_stop
    ui = ScriptedUI(retention=0, pick=pick_titled("Chat with friends"))
    await run_sweep(client, ui, laptop, policy=Policy(max_messages_per_run=4, include_reactions=False), stopper=stopper)
    assert calls["n"] == 1
    assert len(client.ids_in(w["chat"])) == 3  # 2 left over plus the message that is not mine
    assert "Остановлено до конца" in ui.text


async def test_zero_reaction_batch_leaves_reactions_out_of_the_count(laptop, monkeypatch):
    """A reaction that would never be removed must not be in the number the user confirms."""
    client = FakeClient()
    chat = client.add_channel(100, "Chat")
    client.add_message(chat, 4000, "liked", date=FRESH, my_reaction=True)
    client.add_message(chat, ME, "mine", date=FRESH)
    real, runs = app.cleanup.apply_plan, []

    async def counted(*a, **kw):
        runs.append(1)
        assert len(runs) < 5, "batches never end"
        return await real(*a, **kw)

    monkeypatch.setattr(app.cleanup, "apply_plan", counted)
    ui = ScriptedUI(retention=0)
    assert await run_sweep(client, ui, laptop, policy=Policy(max_reactions_per_run=0)) == 0
    assert ui.rows == ["Chat: 1 сообщение"]
    assert "Чтобы подтвердить, введите число 1:" in ui.questions
    assert len(runs) == 1


async def test_reactions_are_removed_and_what_was_read_is_saved(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "Chat")
    liked = client.add_message(chat, 4000, "liked", date=FRESH, my_reaction=True)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop)
    assert "снято реакций: 1" in ui.text
    state = json.loads(laptop.state_file.read_text())
    assert state == {"version": 4, "cut": None, "reactions": {"-1000000000100": {
        "read": [], "fresh": [[liked.id, liked.id, NOW.isoformat()]], "found": [], "searched": NOW.isoformat(), "capped": None,
    }}}
    assert_mode(laptop.state_file, 0o600)


async def test_search_shows_a_status_line_for_every_step(laptop):
    client, w = world()
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    await run_sweep(client, ui, laptop)
    assert "Получаю список чатов: 4" in ui.status
    assert "Чат 1 из 2 · ищу ваши сообщения, найдено всего 6 · Chat with friends" in ui.status
    assert "Чат 1 из 2 · ищу ваши реакции, просмотрено 7 · Chat with friends" in ui.status
    assert "Чат 2 из 2 · ищу ваши сообщения, найдено всего 7 · Work chat" in ui.status
    assert ui.status[-1] is None
    assert "Поиск занял 0 с, просмотрено 2 чата." in ui.lines


async def test_status_line_is_removed_when_the_search_fails(laptop):
    client, w = world()

    async def broken(*a, **kw):
        raise ConnectionError("offline")
        yield

    client.iter_dialogs = broken
    ui = ScriptedUI(retention=0)
    with pytest.raises(ConnectionError):
        await run_sweep(client, ui, laptop)
    assert ui.status == ["Получаю список чатов: 0", None]


# --- sign-in, sign-out and files --------------------------------------------


def args(**kw):
    return argparse.Namespace(**{"code": False, "logout": False, "left": False, **kw})


def factory_for(client, made):
    def make(home, api_id, api_hash, *, receive_updates):
        made.append((api_id, api_hash, receive_updates))
        return client
    return make


@pytest.fixture
def creds(monkeypatch):
    monkeypatch.setenv(home_mod.API_ID_ENV, "4242")
    monkeypatch.setenv(home_mod.API_HASH_ENV, GOOD_HASH)


async def test_qr_sign_in_says_so_once_the_code_is_gone(laptop, creds, monkeypatch):
    client, w = world()
    client.authorized = False
    passed = []

    async def fake_qr(c, ask_secret, say, show, clear=None):
        passed.append(clear)
        show("tg://login?token=abc")
        c.authorized = True
        laptop.session_file.write_bytes(b"session")

    monkeypatch.setattr(cli.signin, "qr_login", fake_qr)
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    assert await cli.run(args(), laptop, ui, client_factory=factory_for(client, [])) == 0
    assert callable(passed[0])
    closed = ui.transients[0]
    assert "█" in ui.lines[closed - 1] and "\x1b" not in ui.lines[closed - 1]  # the code, without colour here
    assert ui.lines[closed] == "Вход выполнен."


class CodeClient(FakeClient):
    """Telegram that sends a code by app and, when asked to, wants the cloud password after it."""

    def __init__(self, password_needed: bool):
        super().__init__()
        self.authorized = False
        self.password_needed = password_needed
        self.api_id, self.api_hash = 4242, GOOD_HASH
        self.sign_ins: list[dict] = []

    async def __call__(self, request):
        from telethon.tl import functions, types

        if isinstance(request, functions.auth.SendCodeRequest):
            return types.auth.SentCode(type=types.auth.SentCodeTypeApp(length=5), phone_code_hash="hash")
        return await super().__call__(request)

    async def sign_in(self, phone=None, code=None, *, password=None, phone_code_hash=None):
        from telethon import errors

        self.sign_ins.append({"code": code, "password": password})
        if code is not None and self.password_needed:
            raise errors.SessionPasswordNeededError(request=None)
        self.authorized = True


@pytest.mark.parametrize("password_needed", [False, True], ids=["code", "code and cloud password"])
async def test_code_sign_in_says_so_too(laptop, creds, password_needed):
    client = CodeClient(password_needed)
    chat = client.add_channel(100, "Chat with friends")
    client.add_message(chat, ME, "today", date=FRESH)
    ui = ScriptedUI(retention=0, pick=lambda rows: [], asks=["+10000000000", "12345"], secrets=["pw"])
    assert await cli.run(args(code=True), laptop, ui, client_factory=factory_for(client, [])) == 0
    assert client.sign_ins[-1] == ({"code": None, "password": "pw"} if password_needed else {"code": "12345", "password": None})
    assert ui.secret_prompts == (["Облачный пароль: "] if password_needed else [])
    assert ui.lines.count("Вход выполнен.") == 1
    signed = ui.lines.index("Вход выполнен.")
    assert ui.lines[signed + 1] == "Аккаунт: Me (@me_user)"  # right after the sign-in, before the run


async def test_first_run_signs_in_by_qr_with_updates_then_signs_out(laptop, creds, monkeypatch):
    client, w = world()
    client.authorized = False
    scanned = []

    async def fake_qr(c, ask_secret, say, show, clear=None):
        scanned.append(c)
        c.authorized = True
        laptop.session_file.write_bytes(b"session")

    monkeypatch.setattr(cli.signin, "qr_login", fake_qr)
    made = []
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    assert await cli.run(args(), laptop, ui, client_factory=factory_for(client, made)) == 0
    assert scanned == [client]
    assert made == [(4242, GOOD_HASH, True), (4242, GOOD_HASH, False)]  # only the sign-in client gets updates
    assert client.logged_out is True
    assert not laptop.session_file.exists()
    assert "Вы вышли из аккаунта на этом компьютере." in ui.text


async def test_keeping_the_login_keeps_a_private_session_file(laptop, creds):
    client, _ = world()
    laptop.session_file.write_bytes(b"session")
    os.chmod(laptop.session_file, 0o644)
    ui = ScriptedUI(retention=0, pick=lambda rows: [], keep_login=True)
    await cli.run(args(), laptop, ui, client_factory=factory_for(client, []))
    assert client.logged_out is False
    assert_mode(laptop.session_file, 0o600)
    assert "tgsweep --logout" in ui.text


async def test_logout_flag_ends_the_session_and_removes_the_file(laptop, creds):
    client, _ = world()
    laptop.session_file.write_bytes(b"session")
    ui = ScriptedUI()
    assert await cli.run(args(logout=True), laptop, ui, client_factory=factory_for(client, [])) == 0
    assert client.logged_out is True and not laptop.session_file.exists()
    assert client.delete_calls == []


async def test_lost_session_is_forgotten(laptop, creds):
    from telethon import errors

    client, _ = world()
    laptop.session_file.write_bytes(b"session")

    async def revoked():
        raise errors.AuthKeyUnregisteredError(request=None)

    client.get_me = revoked
    ui = ScriptedUI()
    assert await cli.run(args(), laptop, ui, client_factory=factory_for(client, [])) == 1
    assert not laptop.session_file.exists()


async def test_credentials_are_asked_once_hidden_and_saved_private(laptop, monkeypatch):
    monkeypatch.delenv(home_mod.API_ID_ENV, raising=False)
    monkeypatch.delenv(home_mod.API_HASH_ENV, raising=False)
    client, _ = world()
    ui = ScriptedUI(retention=None, asks=["abc", "4242"], secrets=["short", GOOD_HASH.upper()])
    await cli.run(args(), laptop, ui, client_factory=factory_for(client, []))
    assert len(ui.secret_prompts) == 2  # the hash is never echoed
    assert json.loads(laptop.credentials_file.read_text()) == {"api_id": 4242, "api_hash": GOOD_HASH}
    assert_mode(laptop.credentials_file, 0o600)
    assert load_credentials(laptop, env={}) == (4242, GOOD_HASH)


def test_credentials_validation():
    assert parse_credentials(" 4242 ", GOOD_HASH) == (4242, GOOD_HASH)
    for api_id, api_hash in [("0", GOOD_HASH), ("12a", GOOD_HASH), ("4242", "xyz"), ("4242", GOOD_HASH + "0")]:
        with pytest.raises(ConfigError):
            parse_credentials(api_id, api_hash)
    with pytest.raises(ConfigError):
        load_credentials(Home(Path("/nonexistent/tgsweep")), env={home_mod.API_ID_ENV: "4242"})


def test_home_is_private(tmp_path):
    h = Home(tmp_path / "a" / "b")
    h.ensure()
    assert_mode(h.root, 0o700)


def test_existing_open_home_is_closed(tmp_path):
    root = tmp_path / "shared"
    root.mkdir(mode=0o755)
    os.chmod(root, 0o755)
    Home(root).ensure()
    assert_mode(root, 0o700)


def test_home_env_override(tmp_path):
    assert home_mod.default_root({"TGSWEEP_HOME": str(tmp_path)}) == tmp_path


# --- texts and the command ---------------------------------------------------


def test_russian_plurals():
    assert [plural(n, "message") for n in (1, 2, 5, 11, 12, 21, 22, 25, 111)] == [
        "1 сообщение", "2 сообщения", "5 сообщений", "11 сообщений", "12 сообщений",
        "21 сообщение", "22 сообщения", "25 сообщений", "111 сообщений",
    ]


def test_retention_menu_puts_all_first():
    assert app.retention_choices()[0] == ("Все, даже сегодняшние", 0)


def test_command_refuses_without_a_terminal(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("TGSWEEP_HOME", str(tmp_path / "never-created"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    assert cli.main([]) == 2
    assert "интерактивном терминале" in capsys.readouterr().err


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    # The version comes from tgsweep.__version__; test_static keeps it equal to pyproject.toml.
    project = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
    assert capsys.readouterr().out == f"tgsweep {project['project']['version']}\n"


async def test_backing_out_of_the_number_deletes_nothing(laptop):
    client, w = world()
    ui = ScriptedUI(retention=0, confirm=lambda expected: None)
    assert await run_sweep(client, ui, laptop) == 0
    assert client.delete_calls == []


# --- the real terminal UI, on a virtual terminal inside a running loop --------


@pytest.fixture
def terminal():
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from tgsweep.ui import TerminalUI

    with create_pipe_input() as pipe:
        yield pipe, TerminalUI(input=pipe, output=DummyOutput())


DOWN, ENTER, CTRL_C = "\x1b[B", "\r", "\x03"


async def test_terminal_choose_runs_inside_the_client_loop(terminal):
    pipe, ui = terminal
    pipe.send_text(DOWN + ENTER)
    assert await ui.choose("Q", app.retention_choices()) == 1


async def test_terminal_pick_starts_with_nothing_ticked(terminal):
    pipe, ui = terminal
    pipe.send_text(ENTER)
    assert await ui.pick("Q", ["a", "b", "c"]) == []


async def test_terminal_pick_ticks_with_space(terminal):
    pipe, ui = terminal
    pipe.send_text(DOWN + " " + DOWN + " " + ENTER)
    assert await ui.pick("Q", ["a", "b", "c"]) == [1, 2]


async def test_terminal_pick_ticks_all_with_a(terminal):
    pipe, ui = terminal
    pipe.send_text("a" + ENTER)
    assert await ui.pick("Q", ["a", "b", "c"]) == [0, 1, 2]


# The Russian layout: the keys marked A, J, Y and N send these letters instead.


async def test_terminal_pick_ticks_all_on_the_russian_layout(terminal):
    pipe, ui = terminal
    pipe.send_text("ф" + ENTER)
    assert await ui.pick("Q", ["a", "b", "c"]) == [0, 1, 2]


async def test_terminal_pick_unticks_all_on_the_russian_layout(terminal):
    pipe, ui = terminal
    pipe.send_text("фф" + ENTER)
    assert await ui.pick("Q", ["a", "b", "c"]) == []


async def test_terminal_choose_moves_down_on_the_russian_layout(terminal):
    pipe, ui = terminal
    pipe.send_text("о" + ENTER)
    assert await ui.choose("Q", app.retention_choices()) == 1


async def test_terminal_yes_no_takes_a_no_on_the_russian_layout(terminal):
    pipe, ui = terminal
    pipe.send_text("т" + ENTER)
    assert await ui.yes_no("Q", default=True) is False


async def test_terminal_yes_no_takes_a_capital_yes_on_the_russian_layout(terminal):
    pipe, ui = terminal
    pipe.send_text("Н" + ENTER)
    assert await ui.yes_no("Q", default=False) is True


async def test_terminal_other_russian_letters_do_nothing(terminal):
    pipe, ui = terminal
    pipe.send_text("ыщ" + ENTER)
    assert await ui.pick("Q", ["a", "b", "c"]) == []


async def answered(coro):
    """A KeyboardInterrupt escaping a question would end the whole program: fail the test instead."""
    try:
        return await coro
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C escaped the question")


async def test_terminal_ctrl_c_backs_out(terminal):
    pipe, ui = terminal
    pipe.send_text(CTRL_C)
    assert await answered(ui.pick("Q", ["a"])) is None


async def test_terminal_typed_number(terminal):
    pipe, ui = terminal
    pipe.send_text("42" + ENTER)
    assert await ui.type_in("N:") == "42"


async def test_terminal_yes_no_defaults_to_signing_out(terminal):
    pipe, ui = terminal
    pipe.send_text(ENTER)
    assert await ui.yes_no("Q", default=True) is True


async def test_terminal_yes_no_takes_a_no(terminal):
    pipe, ui = terminal
    pipe.send_text("n")
    assert await ui.yes_no("Q", default=True) is False


async def test_terminal_ctrl_d_backs_out(terminal):
    pipe, ui = terminal
    pipe.send_text("\x04")
    assert await ui.type_in("N:") is None


async def test_terminal_ctrl_c_backs_out_of_the_number(terminal):
    pipe, ui = terminal
    pipe.send_text(CTRL_C)
    assert await answered(ui.type_in("N:")) is None


# --- review round: the count, the rows, batches of reactions -----------------


async def test_count_includes_comments_and_reactions(laptop):
    client = FakeClient()
    group = client.add_channel(100, "Group")
    channel = client.add_channel(300, "News", broadcast=True)
    talk = client.add_channel(301, "News talk", dialog=False)  # commenting needs no membership
    client.link(channel, talk)
    client.add_message(group, ME, "mine", date=FRESH)
    client.add_message(group, 4000, "theirs", date=FRESH, my_reaction=True)
    client.add_message(talk, ME, "comment", date=FRESH)
    client.add_message(talk, ME, "comment 2", date=FRESH)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop)
    assert sorted(ui.rows) == ["Group: 1 сообщение, 1 реакция", "News (комментарии к постам): 2 комментария"]
    assert "Чтобы подтвердить, введите число 4:" in ui.questions


async def test_ticked_row_maps_to_its_chat_when_quiet_chats_come_first(laptop):
    """A chat with nothing of mine gets a plan entry when the limit ended its search, but no row."""
    client = FakeClient()
    quiet = client.add_channel(50, "Quiet")
    for _ in range(101):
        client.add_message(quiet, 4000, "nothing of mine", date=FRESH)
    first = client.add_channel(100, "First")
    second = client.add_channel(200, "Second")
    a = client.add_message(first, ME, "a", date=FRESH).id
    b = client.add_message(second, ME, "b", date=FRESH).id
    ui = ScriptedUI(retention=0, pick=pick_titled("Second"))
    await run_sweep(client, ui, laptop, policy=Policy(reactions_scan_cap=100))
    assert "  Quiet: " in ui.text
    assert ui.rows == ["First: 1 сообщение", "Second: 1 сообщение"]
    assert a in client.ids_in(first) and b not in client.ids_in(second)


async def test_reactions_over_the_limit_go_in_batches_too(laptop):
    client = FakeClient()
    chat = client.add_channel(100, "Chat")
    liked = [client.add_message(chat, 4000, f"liked {i}", date=FRESH, my_reaction=True) for i in range(3)]
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop, policy=Policy(max_reactions_per_run=2))
    assert "снято реакций: 3" in ui.text
    assert not any(m._fake_my_reaction for m in liked)


async def test_unticked_chat_keeps_its_reactions_for_the_next_run(laptop):
    client = FakeClient()
    left_alone = client.add_channel(100, "Left alone")
    liked = client.add_message(left_alone, 4000, "liked", date=FRESH, my_reaction=True)
    quiet = client.add_channel(200, "Quiet")
    client.add_message(quiet, 4000, "nothing of mine", date=FRESH)
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    await run_sweep(client, ui, laptop)
    state = json.loads(laptop.state_file.read_text())["reactions"]
    assert {chat: known["found"] for chat, known in state.items()} == {"-1000000000100": [liked.id], "-1000000000200": []}
    again = ScriptedUI(retention=0, pick=lambda rows: [])
    await run_sweep(client, again, laptop)
    assert again.rows == ["Left alone: 1 реакция"]
    assert liked._fake_my_reaction


class FlakyReactions(FakeClient):
    """SendReaction fails once for the given message ids."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fail_once: set[int] = set()

    async def __call__(self, request):
        from telethon import errors
        from telethon.tl import functions

        if isinstance(request, functions.messages.SendReactionRequest) and request.msg_id in self.fail_once:
            self.fail_once.discard(request.msg_id)
            raise errors.MessageIdInvalidError(request=None)
        return await super().__call__(request)


async def test_failed_reaction_is_found_again_after_a_later_batch(laptop):
    client = FlakyReactions()
    chat = client.add_channel(100, "Chat")
    for i in range(6):
        client.add_message(chat, ME, f"mine {i}", date=FRESH)
    bad = client.add_message(chat, 4000, "liked", date=FRESH, my_reaction=True)
    client.fail_once.add(bad.id)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop, policy=Policy(max_messages_per_run=4))
    assert "Не удалось удалить: 1." in ui.text
    again = ScriptedUI(retention=0)
    await run_sweep(client, again, laptop)
    assert again.rows == ["Chat: 1 реакция"]
    assert not bad._fake_my_reaction


async def test_failed_reaction_stays_in_the_state_file(laptop):
    client = FlakyReactions()
    chat = client.add_channel(100, "Chat")
    client.add_message(chat, 4000, "before", date=FRESH)
    client.add_message(chat, ME, "keeps the chat in the list", date=FRESH)
    await run_sweep(client, ScriptedUI(retention=0, pick=lambda rows: []), laptop)
    assert json.loads(laptop.state_file.read_text())["reactions"][str(-1000000000100)]["found"] == []
    for i in range(6):
        client.add_message(chat, ME, f"mine {i}", date=FRESH)
    bad = client.add_message(chat, 4000, "liked", date=FRESH, my_reaction=True)
    client.fail_once.add(bad.id)
    await run_sweep(client, ScriptedUI(retention=0), laptop, policy=Policy(max_messages_per_run=4))
    assert json.loads(laptop.state_file.read_text())["reactions"][str(-1000000000100)]["found"] == [bad.id]
    again = ScriptedUI(retention=0)
    await run_sweep(client, again, laptop)
    assert again.rows == ["Chat: 1 реакция"]


async def test_stopper_first_ctrl_c_asks_second_aborts():
    import signal

    stopper, said = Stopper(), []
    with stopper.armed(said.append):
        try:
            signal.raise_signal(signal.SIGINT)
        except KeyboardInterrupt:
            pytest.fail("the first Ctrl+C must only ask to stop")
        assert said == []  # not from inside the handler: it may have interrupted a write
        await asyncio.sleep(0)
        assert stopper() is True and said == [
            "Останавливаюсь после текущего запроса. Нажмите Ctrl+C ещё раз, чтобы прервать сразу."
        ]
        with pytest.raises(KeyboardInterrupt):
            signal.raise_signal(signal.SIGINT)
    assert signal.getsignal(signal.SIGINT) is not None and stopper.requested


# --- review round: sign-in and sign-out edge cases ---------------------------


def test_make_client_names_itself_and_takes_updates_only_when_asked(laptop):
    signing_in = cli.make_client(laptop, 4242, GOOD_HASH, receive_updates=True)
    working = cli.make_client(laptop, 4242, GOOD_HASH, receive_updates=False)
    assert signing_in._no_updates is False and working._no_updates is True
    assert working.session.filename == str(laptop.session_file)
    assert_mode(laptop.session_file, 0o600)
    working.session.close()
    signing_in.session.close()


async def test_sign_in_client_is_closed_before_the_working_one_opens(laptop, creds, monkeypatch):
    clients = []

    def make(home, api_id, api_hash, *, receive_updates):
        assert all(not c.connected for c in clients), "two clients on one session file"
        client, _ = world()
        clients.append(client)
        return client

    ui = ScriptedUI(retention=None)
    await cli.run(args(), laptop, ui, client_factory=make)
    assert len(clients) == 2


class ClosesFirst(Home):
    """Windows cannot delete an open session file: forgetting it while connected is a bug."""

    client = None

    def forget_session(self):
        assert not type(self).client.connected, "session file removed while the client still holds it"
        super().forget_session()


async def test_refused_logout_says_so_and_still_removes_the_file(laptop, creds):
    client, _ = world()
    home = ClosesFirst(laptop.root)
    ClosesFirst.client = client
    home.session_file.write_bytes(b"session")

    async def refused():
        return False  # what Telethon returns when Telegram answers LogOut with an error

    client.log_out = refused
    ui = ScriptedUI()
    await cli.run(args(logout=True), home, ui, client_factory=factory_for(client, []))
    assert not home.session_file.exists()
    assert "Вы вышли" not in ui.text and "Настройки, Устройства" in ui.text


async def test_logout_without_network_still_removes_the_file(laptop, creds):
    client, _ = world()
    home = ClosesFirst(laptop.root)
    ClosesFirst.client = client
    home.session_file.write_bytes(b"session")

    async def offline():
        raise ConnectionError("no network")

    client.log_out = offline
    ui = ScriptedUI()
    assert await cli.run(args(logout=True), home, ui, client_factory=factory_for(client, [])) == 0
    assert not home.session_file.exists()


async def test_lost_session_closes_the_file_before_removing_it(laptop, creds):
    from telethon import errors

    client, _ = world()
    home = ClosesFirst(laptop.root)
    ClosesFirst.client = client
    home.session_file.write_bytes(b"session")

    async def revoked():
        raise errors.AuthKeyUnregisteredError(request=None)

    client.get_me = revoked
    ui = ScriptedUI()
    assert await cli.run(args(), home, ui, client_factory=factory_for(client, [])) == 1
    assert not home.session_file.exists()


async def test_rejected_api_keys_are_forgotten(laptop, monkeypatch):
    from telethon import errors

    monkeypatch.delenv(home_mod.API_ID_ENV, raising=False)
    monkeypatch.delenv(home_mod.API_HASH_ENV, raising=False)
    home_mod.save_credentials(laptop, 4242, GOOD_HASH)
    client, _ = world()
    client.authorized = False

    async def rejected(c, ask_secret, say, show, clear=None):
        raise errors.ApiIdInvalidError(request=None)

    monkeypatch.setattr(cli.signin, "qr_login", rejected)
    with pytest.raises(ConfigError, match="api_id и api_hash"):
        await cli.run(args(), laptop, ScriptedUI(), client_factory=factory_for(client, []))
    assert not laptop.credentials_file.exists()


def test_main_names_file_errors_as_file_errors(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("TGSWEEP_HOME", str(tmp_path))

    async def broken(*a, **kw):
        raise PermissionError(13, "Permission denied", str(tmp_path / "tgsweep.session"))

    monkeypatch.setattr(cli, "run", broken)
    assert cli.main([]) == 1
    err = capsys.readouterr().err
    assert "интернет" not in err and "tgsweep.session" in err


def test_main_treats_ctrl_d_as_interrupt(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("TGSWEEP_HOME", str(tmp_path))

    async def eof(*a, **kw):
        raise EOFError

    monkeypatch.setattr(cli, "run", eof)
    assert cli.main([]) == 130



# --- the status line ---------------------------------------------------------


class Screen:
    def __init__(self):
        self.written = ""

    def write(self, text):
        self.written += text

    def flush(self):
        pass

    def isatty(self):
        return True

    @property
    def visible(self) -> str:
        """What a terminal would show on its last line after the carriage returns."""
        line = ""
        for part in self.written.split("\n")[-1].split("\r"):
            line = part + line[len(part):]
        return line.rstrip()


def status_line(clock=None, columns=60, **kw):
    from tgsweep.ui import StatusLine

    now = clock or [0.0]
    screen = Screen()
    return screen, now, StatusLine(screen, clock=lambda: now[0], columns=lambda: columns, **kw)


def test_status_line_shows_timer_then_text():
    screen, now, line = status_line()
    line.show("Получаю список чатов: 5")
    assert screen.visible == "| 0:00 Получаю список чатов: 5"
    now[0] = 75
    line.show("Чат 1 из 2")
    assert screen.visible == "| 1:15 Чат 1 из 2"  # the longer line before it is wiped


def test_status_line_clears_when_done():
    screen, now, line = status_line()
    line.show("Ищу")
    line.show(None)
    assert screen.visible == "" and line.text is None


def test_status_line_fits_the_screen_in_columns():
    from wcwidth import wcswidth

    from tgsweep.ui import fit

    screen, now, line = status_line(columns=20)
    line.show("Чат 😀😀😀😀😀😀 и ещё много текста")
    assert line.drawn == wcswidth(screen.visible) <= 20 - 3
    assert screen.visible.endswith("…")
    assert fit("abc", 3) == "abc" and fit("abcd", 3) == "ab…"
    assert fit("😀😀", 3) == "😀…"
    # A heart with the emoji selector takes two columns, and a cut never splits it from the selector.
    assert fit("\u2764\ufe0f\u2764\ufe0f\u2764\ufe0f", 4) == "\u2764\ufe0f…"


def test_status_line_counts_emoji_selectors_as_the_terminal_draws_them():
    screen, now, line = status_line(columns=80)
    line.show("\u2764\ufe0f Мамочки \u2764\ufe0f")
    assert line.drawn == len("| 0:00 ") + 2 + len(" Мамочки ") + 2


def test_status_line_never_writes_past_a_narrowed_screen():
    columns = [120]
    screen, now, line = status_line(columns=0)
    line.columns = lambda: columns[0]
    line.show("x" * 110)
    columns[0] = 40
    line.show("short")
    last = screen.written.split("\r")[-2]  # the text and the spaces that wipe the old line
    assert len(last) <= 39
    columns[0] = 120
    line.show("x" * 110)
    columns[0] = 40
    line.show(None)  # cleared right after the screen narrowed
    assert len(screen.written.split("\r")[-2]) <= 39


def test_titles_cannot_break_the_line():
    from tgsweep.ui import printable

    assert printable("Group\nname\r\x07 \u202eevil") == "Group name   evil"
    assert printable("\U0001F468\u200d\U0001F469") == "\U0001F468\u200d\U0001F469"  # joined emoji stay joined
    screen, now, line = status_line()
    line.show("Чат 1 из 2 · Group\nname")
    assert "\n" not in screen.written and screen.visible == "| 0:00 Чат 1 из 2 · Group name"


def test_hour_long_timer():
    from tgsweep.ui import clock_text

    assert (clock_text(59), clock_text(61), clock_text(3725)) == ("0:59", "1:01", "1:02:05")


def test_lines_said_during_the_status_go_above_it():
    from tgsweep.ui import TerminalUI

    screen, now, line = status_line()
    ui = TerminalUI(status=line)
    ui.progress("Удаляю: 1 из 9 (11%)")
    ui.say("Останавливаюсь")
    lines = screen.written.split("\n")
    assert lines[0].split("\r")[-1].strip() == "Останавливаюсь"
    assert screen.visible == "| 0:00 Удаляю: 1 из 9 (11%)"


class Pipe(Screen):
    def isatty(self):
        return False


def test_no_status_line_when_output_is_not_a_terminal():
    from tgsweep.ui import StatusLine

    pipe = Pipe()
    line = StatusLine(pipe)
    line.show("Ищу")
    assert pipe.written == "" and line._task is None


class RefusingConsole(Screen):
    """A console code page without the ellipsis: writing it fails."""

    def write(self, text):
        if "…" in text:
            raise UnicodeEncodeError("cp866", text, 0, 1, "character maps to <undefined>")
        super().write(text)


def test_a_console_that_refuses_a_character_turns_the_line_off_and_the_run_goes_on():
    from tgsweep.ui import StatusLine

    console = RefusingConsole()
    line = StatusLine(console, clock=lambda: 0.0, columns=lambda: 20, live=True)
    line.show("short")
    line.show("Удаляю: 1 из 9 (11%) · a long group title")
    assert line.broken and line.text is None
    line.show("more")
    line.show(None)
    assert console.visible == "| 0:00 short"


async def test_status_line_spins_by_itself_and_stops(monkeypatch):
    from tgsweep import ui as ui_mod

    monkeypatch.setattr(ui_mod, "REDRAW_S", 0.001)
    screen, now, line = status_line()
    line.show("Ищу")
    now[0] = 3
    for _ in range(500):
        if line.frame >= 2:
            break
        await asyncio.sleep(0.002)
    assert line.frame >= 2 and screen.visible == f"{ui_mod.SPINNER[line.frame % 4]} 0:03 Ищу"
    task = line._task
    line.show(None)
    await asyncio.sleep(0)
    assert task.cancelled()
    after = screen.written
    await asyncio.sleep(0.01)
    assert screen.written == after  # nothing redraws once it is gone


def test_telethon_warnings_go_through_say():
    import logging

    from tgsweep.ui import TerminalUI

    screen, now, line = status_line()
    ui = TerminalUI(status=line)
    lib = logging.getLogger("telethon")
    saved = lib.handlers[:], lib.level, lib.propagate
    try:
        cli.quiet_library_logs(ui)
        line.show("Удаляю: 1 из 9 (11%)")
        logging.getLogger("telethon.network").warning("Attempt %d at connecting failed", 1)
        logging.getLogger("telethon.network").info("chatter")
    finally:
        lib.handlers[:], lib.level, lib.propagate = saved
    lines = screen.written.split("\n")
    assert lines[0].split("\r")[-1].strip() == "Telegram: Attempt 1 at connecting failed"
    assert len(lines) == 2 and screen.visible == "| 0:00 Удаляю: 1 из 9 (11%)"


async def test_a_stop_note_left_after_the_deletion_is_dropped():
    import signal

    stopper, said = Stopper(), []
    with stopper.armed(said.append):
        signal.raise_signal(signal.SIGINT)
    await asyncio.sleep(0)
    assert stopper() is True and said == []


def test_scan_lines():
    from tgsweep.cleanup import ScanProgress

    assert app.scan_line(ScanProgress("dialogs", read=12)) == "Получаю список чатов: 12"
    assert app.scan_line(ScanProgress("messages", 3, 40, "Group", 2, 150)) == (
        "Чат 3 из 40 · ищу ваши сообщения, найдено всего 150 · Group"
    )
    assert app.scan_line(ScanProgress("reactions", 3, 40, "Group", 5300, 150)) == (
        "Чат 3 из 40 · ищу ваши реакции, просмотрено 5300 · Group"
    )
    assert app.scan_line(ScanProgress("waiting", 3, 40, "Group", wait_s=75)) == (
        "Чат 3 из 40 · Telegram попросил подождать 1 мин, жду · Group"
    )


def test_a_long_title_on_a_narrow_screen_keeps_the_numbers_and_the_timer():
    from tgsweep.cleanup import ApplyProgress, ScanProgress

    screen, now, line = status_line(columns=80)
    line.show(app.scan_line(ScanProgress("reactions", 12, 40, "Соседи ЖК Солнечный парк и окрестности", 5300, 150)))
    assert screen.visible.startswith("| 0:00 Чат 12 из 40 · ищу ваши реакции, просмотрено 5300 · Соседи")
    now[0] = 5
    line.show(app.apply_line(ApplyProgress(1200, 15000, "Соседи ЖК Солнечный парк и окрестности", 300)))
    assert screen.visible.startswith("| 0:05 Удаляю: 1200 из 15000 (8%) · Telegram попросил подождать 5 мин, жду")


def test_apply_lines():
    from tgsweep.cleanup import ApplyProgress

    assert app.apply_line(ApplyProgress(0, 15000)) == "Удаляю: 0 из 15000 (0%)"
    assert app.apply_line(ApplyProgress(1200, 15000, "Group")) == "Удаляю: 1200 из 15000 (8%) · Group"
    assert app.apply_line(ApplyProgress(1200, 15000, "Group", 31)) == (
        "Удаляю: 1200 из 15000 (8%) · Telegram попросил подождать 31 с, жду · Group"
    )
    assert app.apply_line(ApplyProgress(0, 0)) == "Удаляю: 0 из 0 (100%)"


def test_durations():
    assert [app.duration(s) for s in (0, 59.4, 61, 3599, 3600, 3725)] == [
        "0 с", "59 с", "1 мин", "1 ч", "1 ч", "1 ч 2 мин"
    ]


def test_main_routes_library_warnings_through_the_ui(monkeypatch, tmp_path):
    import logging

    from tgsweep.ui import SayHandler

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("TGSWEEP_HOME", str(tmp_path))
    lib = logging.getLogger("telethon")
    saved = lib.handlers[:], lib.level, lib.propagate
    seen = []

    async def fake_run(args, home, ui):
        seen.append([h for h in lib.handlers if isinstance(h, SayHandler) and h.ui is ui])
        return 0

    monkeypatch.setattr(cli, "run", fake_run)
    try:
        assert cli.main([]) == 0
    finally:
        lib.handlers[:], lib.level, lib.propagate = saved
    assert len(seen[0]) == 1


# --- a group that became a supergroup --------------------------------------------


def grown_group(client, order):
    """The parts of one chat and another group, in the order of the chat list; each has a message of mine."""
    made = {}
    for name in order:
        made[name] = client.add_group(200, "Club") if name == "old" else client.add_channel({"new": 300, "other": 400}[name], name)
        client.add_message(made[name], ME, "mine", date=OLD)
    made["old"].migrated_to, made["old"].deactivated = types.InputChannel(channel_id=300, access_hash=1), True
    return made


@pytest.mark.parametrize("order, shown", [
    (("new", "other", "old"), ("new", "old", "other")),
    (("old", "other", "new"), ("other", "new", "old")),
    (("other", "old", "new"), ("other", "new", "old")),
])
async def test_the_older_part_follows_its_chat_wherever_it_was(laptop, order, shown):
    client = FakeClient()
    grown_group(client, order)
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    await run_sweep(client, ui, laptop)
    titles = {"new": "new", "old": "Club (ранняя переписка)", "other": "other"}
    assert ui.rows == [f"{titles[name]}: 1 сообщение" for name in shown]
    assert ui.lines[-2] == i18n.t("earlier_note")  # the last thing said before the question


async def test_the_older_part_alone_stays_where_it_was_and_needs_no_note(laptop):
    client = FakeClient()
    made = grown_group(client, ("other", "old", "new"))
    client.chat_of(made["new"]).messages.clear()
    last = client.add_channel(500, "last")
    client.add_message(last, ME, "mine", date=OLD)
    ui = ScriptedUI(retention=0, pick=lambda rows: [])
    await run_sweep(client, ui, laptop)
    assert ui.rows == ["other: 1 сообщение", "Club (ранняя переписка): 1 сообщение", "last: 1 сообщение"]
    assert "Чтобы удалить всё" not in ui.text


async def test_the_older_part_is_named_everywhere_and_in_english(laptop):
    i18n.set_lang("en")
    client = FakeClient()
    made = grown_group(client, ("new", "old"))
    for _ in range(101):
        client.add_message(made["old"], 4000, "x", date=OLD)
    ui = ScriptedUI(retention=0)
    await run_sweep(client, ui, laptop, policy=Policy(reactions_scan_cap=100))
    named = "Club (earlier messages)"
    assert ui.rows == ["new: 1 message", f"{named}: 1 message"]
    assert (
        '"Earlier messages" are the beginning of the same chat: Telegram keeps them apart. '
        "To delete everything, select both rows."
    ) in ui.lines
    said = [line for line in ui.status if line and "Club" in line]
    assert any(line.startswith("Chat 2 of 2") for line in said) and any(line.startswith("Deleting") for line in said)
    assert all(line.endswith(named) for line in said)
    assert f"\n  {named}: 2026-" in ui.text  # the limit of the reaction search


async def test_the_start_of_a_search_without_reactions_in_english(laptop):
    i18n.set_lang("en")
    ui = ScriptedUI(retention=0)
    await run_sweep(FakeClient(), ui, laptop, policy=Policy(include_reactions=False))
    assert "Looking for your messages in groups and your comments on posts. It usually takes a few minutes." in ui.lines


async def test_the_question_names_reactions_in_english(laptop):
    i18n.set_lang("en")
    client, asked = FakeClient(), []
    client.add_message(client.add_channel(100, "Chat"), 4000, "x", date=OLD, my_reaction=True)

    class Asked(ScriptedUI):
        async def pick(self, question, rows):
            asked.append(question)
            return await super().pick(question, rows)

    await run_sweep(client, Asked(retention=0), laptop)
    assert asked == ["Select the chats to delete your messages and reactions from:"]
