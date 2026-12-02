"""tgsweep --left: your messages in the groups you left, found through a data export (takeout) session."""

from __future__ import annotations

import json
import re

import pytest
from telethon import errors

from fake import ME, NOW, FakeClient
from test_laptop import ScriptedUI, args, factory_for, laptop, no_sleep  # noqa: F401 (laptop is a fixture)
from tgsweep import cleanup, cli, i18n
from tgsweep.app import sweep_left

pytestmark = pytest.mark.anyio

CYRILLIC = re.compile(r"[А-Яа-яЁё]")


class LeftUI(ScriptedUI):
    """The scripted run, plus the question about the export, whose safe answer is no."""

    def __init__(self, *, export=True, **kw):
        super().__init__(**kw)
        self.export = export
        self.yes_no_asked: list[tuple[str, bool]] = []

    async def yes_no(self, question, default):
        self.yes_no_asked.append((question, default))
        if default is False:  # only the export question defaults to no
            return self.export
        return not self.keep_login


def left_world():
    client = FakeClient()
    current = client.add_channel(100, "Current chat")
    still_here = client.add_message(current, ME, "still a member here").id
    open_group = client.add_left(500, "Open club", username="open_club")
    mine_open = [client.add_message(open_group, ME, f"mine {i}").id for i in range(3)]
    theirs = client.add_message(open_group, 4000, "not mine").id
    joined = client.add_service(open_group, ME).id  # "joined the group": neither counted nor deleted
    closed_group = client.add_left(600, "Closed circle")
    mine_closed = [client.add_message(closed_group, ME, f"closed {i}").id for i in range(2)]
    channel = client.add_left(700, "News channel", username="news", broadcast=True)
    post = client.add_message(channel, ME, "my post", out=True).id
    empty = client.add_left(800, "Quiet group", username="quiet")
    client.add_message(empty, 4000, "only theirs")
    return client, dict(current=current, still_here=still_here, open=open_group, mine_open=mine_open,
                        theirs=theirs, joined=joined, closed=closed_group, mine_closed=mine_closed,
                        channel=channel, post=post, empty=empty)


async def run_left(client, ui, home, **kw):
    return await sweep_left(client, ui, home, now=lambda: NOW, sleep=no_sleep, **kw)


def searched(client) -> set[int]:
    return {c["entity"] for name, c in client.calls if name == "iter_messages"}


async def test_open_groups_are_cleaned_without_joining_and_closed_ones_only_shown(laptop):
    client, w = left_world()
    during_delete = []
    delete = client.delete_messages

    async def watched(entity, ids, *, revoke=True):
        during_delete.append(client.session.takeout_id)
        return await delete(entity, ids, revoke=revoke)

    client.delete_messages = watched
    ui = LeftUI()
    assert await run_left(client, ui, laptop) == 0

    # Asked first, with no as the default, after saying that Telegram may want the export confirmed.
    assert [default for _, default in ui.yes_no_asked] == [False]
    assert "экспорт" in ui.text and "подтвердить такой запрос" in ui.text

    # Only the open group with my messages is offered, counted by the messages found: the service one is not.
    assert ui.rows == ["Open club: 3 сообщения"]
    assert [q for q in ui.questions if q.startswith("Чтобы подтвердить")] == ["Чтобы подтвердить, введите число 3:"]
    assert client.ids_in(w["open"]) == sorted([w["theirs"], w["joined"]])

    # The closed group is shown on its own line with its count, and nothing there is touched.
    assert "Closed circle: 2 сообщения" in ui.text
    assert client.ids_in(w["closed"]) == w["mine_closed"]
    assert {peer for peer, _ in client.delete_calls} == {-1000000000500}

    # Channels in the list are never opened, and the groups you are still in are not this run's business.
    assert -1000000000700 not in searched(client)
    assert client.ids_in(w["channel"]) == [w["post"]]
    assert client.ids_in(w["current"]) == [w["still_here"]]
    assert "Групп, из которых вы вышли: 3." in ui.text

    # One export session, finished before anything was deleted; deletion runs on the ordinary session.
    assert client.takeouts == [{"megagroups": True, "channels": True}]
    assert client.takeouts_finished == [True]
    assert during_delete == [None]
    assert "Готово. Удалено сообщений: 3" in ui.text

    records = [json.loads(line) for line in laptop.journal_file.read_text(encoding="utf-8").splitlines()]
    assert {r["msg_id"] for r in records if r["result"] == "deleted"} == set(w["mine_open"])
    assert all("mine" not in json.dumps(r) for r in records)  # no texts in the log


async def test_no_to_the_export_question_opens_nothing(laptop):
    client, w = left_world()
    ui = LeftUI(export=False)
    assert await run_left(client, ui, laptop) == 0
    assert client.takeouts == [] and client.requests == [] and client.delete_calls == []
    assert ("takeout", {"megagroups": True, "channels": True}) not in client.calls
    assert "Ничего не удалено." in ui.text


async def test_an_export_waiting_for_confirmation_is_explained_not_a_crash(laptop):
    client, w = left_world()
    client.takeout_delay = 3600
    ui = LeftUI()
    assert await run_left(client, ui, laptop) == 0
    assert "подтвердить запрос на экспорт" in ui.text and "1 ч" in ui.text and "tgsweep --left" in ui.text
    assert "Ничего не удалено." in ui.text
    assert client.takeouts == [] and client.session.takeout_id is None
    assert client.delete_calls == [] and ui.rows is None


async def test_a_failed_search_still_finishes_the_export(laptop):
    client, w = left_world()
    client.fail_after["iter_messages"] = 0
    with pytest.raises(ConnectionError):
        await run_left(client, LeftUI(), laptop)
    assert client.takeouts_finished == [False]
    assert client.session.takeout_id is None
    assert client.delete_calls == []


async def test_an_export_left_open_by_an_earlier_run_is_finished_first(laptop):
    client, w = left_world()
    client.session.takeout_id = 5
    ui = LeftUI(pick=lambda rows: [])
    assert await run_left(client, ui, laptop) == 0
    names = [name for name, _ in client.calls]
    assert names.index("end_takeout") < names.index("takeout")
    assert client.takeouts_finished == [False, True]


async def test_a_group_telegram_will_not_search_is_counted_and_the_rest_goes_on(laptop):
    client, w = left_world()
    client.search_errors[-1000000000600] = errors.ChannelPrivateError(request=None)
    ui = LeftUI()
    assert await run_left(client, ui, laptop) == 0
    assert "Telegram не дал искать в 1 группе." in ui.text
    assert "Closed circle" not in ui.text
    assert ui.rows == ["Open club: 3 сообщения"]
    assert client.ids_in(w["open"]) == sorted([w["theirs"], w["joined"]])


async def test_only_closed_groups_left_means_nothing_to_pick(laptop):
    client = FakeClient()
    closed = client.add_left(600, "Closed circle")
    client.add_message(closed, ME, "closed")
    ui = LeftUI()
    assert await run_left(client, ui, laptop) == 0
    assert "Closed circle: 1 сообщение" in ui.text
    assert "В открытых группах, из которых вы вышли, ваших сообщений нет." in ui.text
    assert ui.rows is None and client.delete_calls == []


async def test_every_page_of_the_left_list_is_read(laptop):
    client = FakeClient()
    groups = [client.add_left(900 + i, f"Group {i}", username=f"group_{i}") for i in range(5)]
    for group in groups:
        client.add_message(group, ME, "mine")
    scan = await cleanup.find_left_groups(client, ME, now=NOW, sleep=no_sleep)
    assert scan.groups == 5
    assert sorted(t.title for t in scan.plan.targets) == [f"Group {i}" for i in range(5)]
    assert [r.offset for r in client.requests] == [0, 2, 4, 5]


async def test_the_list_of_left_chats_needs_the_export_session():
    client = FakeClient()
    with pytest.raises(errors.TakeoutRequiredError):
        await client(cleanup.functions.channels.GetLeftChannelsRequest(offset=0))


async def test_the_flag_runs_the_left_groups_and_then_offers_to_sign_out(laptop, monkeypatch):
    monkeypatch.setenv("TGSWEEP_API_ID", "4242")
    monkeypatch.setenv("TGSWEEP_API_HASH", "0123456789abcdef0123456789abcdef")
    client, w = left_world()
    ui = LeftUI()
    assert await cli.run(args(left=True), laptop, ui, client_factory=factory_for(client, [])) == 0
    assert [default for _, default in ui.yes_no_asked] == [False, True]
    assert client.ids_in(w["open"]) == sorted([w["theirs"], w["joined"]])


async def test_the_left_run_in_english(laptop):
    i18n.set_lang("en")
    client, w = left_world()
    ui = LeftUI()
    assert await run_left(client, ui, laptop) == 0
    assert ui.rows == ["Open club: 3 messages"]
    assert "Groups you left: 3." in ui.text and "private groups" in ui.text
    shown = ui.lines + ui.questions + [q for q, _ in ui.yes_no_asked] + (ui.rows or []) + [s for s in ui.status if s]
    assert [line for line in shown if CYRILLIC.search(line)] == []


@pytest.mark.parametrize("lang, line", [
    ("ru", "Пропущено групп, которые вы создали сами: 1."),
    ("en", "Groups you created yourself, skipped: 1."),
])
async def test_a_group_you_created_is_skipped_unsearched_and_counted(laptop, lang, line):
    i18n.set_lang(lang)
    client, w = left_world()
    own = client.add_left(900, "My own club", username="my_own_club", creator=True)
    mine_own = [client.add_message(own, ME, f"own {i}").id for i in range(2)]
    ui = LeftUI()
    assert await run_left(client, ui, laptop) == 0
    assert -1000000000900 not in searched(client)
    assert client.ids_in(own) == mine_own
    assert -1000000000900 not in {peer for peer, _ in client.delete_calls}
    assert line in ui.lines
    assert not any("My own club" in row for row in ui.rows)
    # The other groups are searched and cleaned as before.
    assert client.ids_in(w["open"]) == sorted([w["theirs"], w["joined"]])


async def test_the_scan_counts_the_groups_you_created():
    client = FakeClient()
    own = client.add_left(900, "My own club", username="my_own_club", creator=True)
    client.add_message(own, ME, "own")
    other = client.add_left(901, "Other club", username="other_club")
    client.add_message(other, ME, "mine")
    scan = await cleanup.find_left_groups(client, ME, now=NOW, sleep=no_sleep)
    assert (scan.groups, scan.created) == (2, 1)
    assert [t.title for t in scan.plan.targets + scan.closed] == ["Other club"]
    assert searched(client) == {-1000000000901}


class OrderUI(LeftUI):
    """Keeps what was said and asked in one list, in order."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.events: list[str] = []

    def say(self, text):
        super().say(text)
        self.events.append(text)

    async def yes_no(self, question, default):
        self.events.append(question)
        return await super().yes_no(question, default)


HINT = {
    "ru": "Ваши сообщения в группах, из которых вы вышли, ищет команда tgsweep --left.",
    "en": "To find your messages in the groups you left, run tgsweep --left.",
}
SIGN_OUT = {"ru": "Выйти из аккаунта на этом компьютере?", "en": "Sign out on this computer?"}


@pytest.mark.parametrize("lang", ["ru", "en"])
async def test_the_main_run_points_to_the_left_groups_before_the_sign_out_question(laptop, monkeypatch, lang):
    i18n.set_lang(lang)
    monkeypatch.setenv("TGSWEEP_API_ID", "4242")
    monkeypatch.setenv("TGSWEEP_API_HASH", "0123456789abcdef0123456789abcdef")
    client, w = left_world()
    ui = OrderUI(pick=lambda rows: [])
    assert await cli.run(args(), laptop, ui, client_factory=factory_for(client, [])) == 0
    assert ui.events.count(HINT[lang]) == 1
    sign_out = [i for i, e in enumerate(ui.events) if e.startswith(SIGN_OUT[lang])]
    assert sign_out and ui.events.index(HINT[lang]) == sign_out[0] - 1


async def test_the_left_run_does_not_point_to_itself(laptop, monkeypatch):
    monkeypatch.setenv("TGSWEEP_API_ID", "4242")
    monkeypatch.setenv("TGSWEEP_API_HASH", "0123456789abcdef0123456789abcdef")
    client, w = left_world()
    ui = OrderUI()
    assert await cli.run(args(left=True), laptop, ui, client_factory=factory_for(client, [])) == 0
    assert HINT["ru"] not in ui.events and HINT["en"] not in ui.events
