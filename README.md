# tgsweep

[![PyPI version](https://img.shields.io/pypi/v/tgsweep)](https://pypi.org/project/tgsweep/)
[![Python versions](https://img.shields.io/pypi/pyversions/tgsweep)](https://pypi.org/project/tgsweep/)
[![Tests](https://img.shields.io/github/actions/workflow/status/umbrella-at/tgsweep/tests.yml?branch=main&label=tests)](https://github.com/umbrella-at/tgsweep/actions/workflows/tests.yml)
[![License](https://img.shields.io/github/license/umbrella-at/tgsweep)](https://github.com/umbrella-at/tgsweep/blob/main/LICENSE)

English · [Русский](https://github.com/umbrella-at/tgsweep/blob/main/README.ru.md)

![tgsweep deleting messages in two selected Telegram groups](https://raw.githubusercontent.com/umbrella-at/tgsweep/main/docs/media/demo-en.gif)

Recorded on a made-up account, pauses shortened.

Deletes your messages, comments on posts and reactions in the Telegram groups you select. Runs on your computer: macOS, Windows or Linux. No server or bot needed.

Step-by-step guide for Windows, macOS and Linux: https://tgsweep.atworks.dev/en/

The story behind it: [article on dev.to](https://dev.to/umbrellaat/how-i-found-and-deleted-8000-of-my-old-telegram-group-messages-2o1j)

What tgsweep never does:

- never opens private chats, bots, Saved Messages or the Telegram service chat;
- never touches other people's messages, even if you are a group admin;
- never touches groups you created or your posts in channels;
- deletes nothing until you select chats and confirm.

## Installation

You need uv, a manager for Python programs. It installs Python by itself.

macOS and Linux, in Terminal:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then make uv available in the current window (or just open a new terminal):

macOS and Linux:

```sh
source $HOME/.local/bin/env
```

Windows, in PowerShell:

```powershell
$env:Path = "$HOME\.local\bin;$env:Path"
```

Now install tgsweep:

```sh
uv tool install tgsweep
```

uv downloads the program from PyPI, the public catalog of Python programs, together with everything it needs.

### Without `curl | sh`

The uv installer is a script from the makers of uv, Astral. If you'd rather not run it blind, there are other ways.

**Read the script before running it.** Then run it with the command above.

```sh
curl -LsSf https://astral.sh/uv/install.sh | less
```

```powershell
powershell -c "irm https://astral.sh/uv/install.ps1 | more"
```

**Install uv with a package manager.** macOS:

```sh
brew install uv
```

Windows:

```powershell
winget install --id=astral-sh.uv -e
```

or `scoop install main/uv`. Then open a new terminal window and run `uv tool install tgsweep` as above. If the terminal doesn't know the tgsweep command after that, run `uv tool update-shell` and open one more new window.

**Skip uv.** You need Python 3.11 or newer and pipx:

```sh
pipx install tgsweep
```

Update: `pipx upgrade tgsweep`, uninstall: `pipx uninstall tgsweep`. If the terminal doesn't know the tgsweep command, run `pipx ensurepath` and open a new terminal window.

tgsweep itself is published to PyPI by a build script on GitHub Actions from a tag, with no passwords or tokens (trusted publishing). PyPI shows for every file which repository and which run built it.

## Update

One command downloads and installs the latest version:

```sh
uv tool upgrade tgsweep
```

If you installed tgsweep earlier from the GitHub archive link, switch to the PyPI version once:

```sh
uv tool install --force tgsweep
```

## api_id and api_hash

Third-party Telegram programs need their own key. It is free:

1. Open https://my.telegram.org and sign in with your phone number. The code comes to Telegram.
2. Choose API development tools and create an application. Any title and URL will do, platform Desktop.
3. On the first run tgsweep asks for App api_id and App api_hash. The api_hash stays hidden as you type.

They are saved only on your computer.

## Usage

```sh
tgsweep
```

1. Sign in with a QR code: on your phone, Telegram > Settings > Devices > Link Desktop Device. If you have Two-Step Verification on, tgsweep asks for that password. If scanning does not work, sign in with a code: `tgsweep --code`.
2. Choose which messages to delete: all, including today's, or older than 1, 2, 7 or 30 days.
3. Choose how far back to look for your reactions: 7 days, 90 days, a year, all time, or not at all. Then say whether to look for them on channel posts too. Press Enter on both questions, and tgsweep checks 90 days and only your groups.
4. tgsweep finds your messages in groups, your comments on channel posts and your reactions. With many groups a search of 90 days takes about an hour, a year takes several hours, and without reactions it takes a few minutes. With channels it takes longer: with a couple of hundred of them, 90 days take about an hour and a half. The bottom line shows which chat it is checking and how much time has passed. You can stop it at any time (Ctrl+C): what is already checked is remembered, and the next search is faster.
5. Select chats with Space and press Enter. At first nothing is selected. If a group has become a supergroup, its messages from before that stand in a row of their own marked "(earlier messages)", though in the app it is one chat.
6. Type the number tgsweep shows: that many messages and reactions will be deleted. They cannot be restored.
7. Everything selected is deleted in one go, with pauses so that Telegram does not limit your account. The bottom line shows how much is deleted already. If Telegram asks to wait, tgsweep waits and says so. Ctrl+C stops after the current request, and the rest will be found on the next run.
8. At the end tgsweep offers to sign out on this computer. It is safer: the session file opens your whole account.

Groups you have already left: `tgsweep --left`. Telegram gives their list only through a data export request, so tgsweep asks first. If you signed in recently, Telegram asks you to confirm it: a "Data export request" message comes to the Telegram chat on your phone, press Allow there and come back to tgsweep, it goes on by itself. In public groups your messages are deleted without joining again. In private ones tgsweep only shows how many are left: they can be deleted once you rejoin the group by invitation. Channels in that list are not opened.

To sign out later: `tgsweep --logout`. You can also end the session in Telegram itself: Settings > Devices > the tgsweep session > Terminate Session.

The program uses your system language: Russian on a Russian system, English otherwise. To set it manually: `tgsweep --lang en` or `--lang ru`, the choice is remembered; back to automatic: `--lang auto`. The `TGSWEEP_LANG` variable (ru, en or auto) overrides the saved choice.

### Which reactions tgsweep finds

Telegram has no search for your own reactions, so tgsweep reads the chats message by message. That has limits, and the program names them after the search:

- You choose how far back to look on every run: 7 days, 90 days (the default), a year or all time. There is no 7 days option when you delete only messages older than 7 or 30 days. With many groups 90 days take about an hour, a year takes several hours.
- It looks in the groups you are in and in the channel discussions where your comments were found. Channel posts are searched only if you answer Yes to the question about channels, the default is No. Whatever you answer, tgsweep does not touch your own posts. It skips the channels and groups you created. Reactions in groups you have left are not searched.
- A chat is read from new messages to old ones. The next search reads only what was not read yet and the 14 days before the last check, and offers the reactions found earlier and not removed right away.
- A search cut short goes on if you run tgsweep again within a day and choose the same ages: what it has read is not read again. A reaction put between the two runs on a message already read is found by the next search.
- A reaction you put on a message older than two weeks after that message was checked is not found. To check everything again, delete `state.json` in the program's folder.
- A search of 7 or 90 days reads up to 20,000 new messages in a chat. If there are more, tgsweep names the chat and the date from which reactions are checked, and the next search goes on with older messages. A year and all time have no such limit.
- Paid reactions cannot be removed: Telegram does not give Stars back. So tgsweep does not offer them.

None of this applies to messages and comments: Telegram's own search finds those, from any time.

## Where the files are

| System | Folder |
|---|---|
| macOS | `~/Library/Application Support/tgsweep` |
| Windows | `%LOCALAPPDATA%\tgsweep` |
| Linux | `~/.local/share/tgsweep` |

It holds the session file (`tgsweep.session`), the api_id and api_hash (`credentials.json`), `settings.json` with the chosen language if you changed it, `state.json`, which records which messages of each chat are already read, when the chat was checked, and on which messages your reactions were found but not removed yet (chat and message numbers and dates, no titles or texts), and after a search cut short also when it began and the ages you chose, and the deletion log `logs/actions.jsonl`: chat and message numbers, no texts. You can set another folder with the `TGSWEEP_HOME` variable.

## Uninstall

```sh
tgsweep --logout
uv tool uninstall tgsweep
```

Then delete the folder from the table above.

## Support

tgsweep is free. If it helped you, the ways to support it are on the website: https://tgsweep.atworks.dev/en/#support

## Similar tools

tgsweep is not the first tool for this. If it doesn't suit you, try [telegram-delete-all-messages](https://github.com/gurland/telegram-delete-all-messages), [TgEraser](https://github.com/en9inerd/tgeraser) or [wipemychat](https://github.com/rusq/wipemychat). What tgsweep does its own way: it searches all your groups at once and shows how many of your messages each one holds before you pick; it also finds your comments under channel posts and removes your reactions as far back as you choose, on channel posts too if you want; with `tgsweep --left` it also finds your messages in the groups you have left; it never opens private chats and skips groups you created; it asks you to type a number before deleting and keeps a log without message texts; it installs with one uv command, Python included, and signs in with a QR code.

## License

MIT
