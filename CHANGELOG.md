# Changelog

All notable changes to tgsweep are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the version numbers follow [Semantic Versioning](https://semver.org/).

## [0.5.0] - 2026-12-24

### Added

- tgsweep asks how far back to look for your reactions: 7 days, 90 days, a year, all time, or not at all. 90 days stays the default. There is no 7 days option when you delete only messages older than 7 or 30 days.
- Reactions on channel posts. tgsweep asks whether to look for them, and the default is no. Your own posts are neither searched nor deleted, and channels you created are skipped. A channel that Telegram refuses to show does not stop the search.
- The search is saved inside a long chat too, every 5,000 messages. Before, a search cut short in the middle of a chat read that chat from the start again.
- A search cut short goes on. Run tgsweep again within a day and choose the same ages: what the search has read is not read again. A reaction put in between on a message already read is found by the next search.
- A group that became a supergroup stands in the list as two rows, because Telegram keeps the messages from before the change apart. The older part is now marked "(earlier messages)" and stands right after its chat, and a note says that both rows are one chat.

### Changed

- The question about the chats names reactions too when some were found.
- Chats are read from new messages to old ones. When a chat has more new messages than one search reads, the oldest are left for the next search. Before, the newest were left.
- A search of a year or of all time has no limit of 20,000 messages in a chat. For 7 and 90 days the limit stays.
- Reactions that were found and not removed are remembered and offered again without reading the chat again. Before that, tgsweep checks that they are still there.
- The first search after the update reads the chosen period from the start: `state.json` of 0.4.2 and older is not used. The file now also holds the numbers of the messages where a reaction was found and not removed yet. As before, it has no titles or texts.
- After a long break a search reads only the period you chose. Before, it read everything since the last check.

### Fixed

- Paid reactions are not offered: Telegram does not give Stars back, so they could not be removed and came up again after every run.
- A reaction that is already gone when tgsweep comes to remove it counts as removed. Before, the report said that it could not be deleted.
- On macOS the system language comes before the `LANG` variable. Some terminals, iTerm among them, set `LANG` by the region, so on a Mac in English with the region Russia tgsweep spoke Russian.

Thanks to @kennelken.

## [0.4.2] - 2026-12-22

### Added

- A search that is cut short (Ctrl+C, a lost connection, a wait from Telegram that does not end) keeps the chats it has finished, and the next search does not read them from the start. Before, it lost everything.

### Changed

- The 14 days that are read again are now counted from the date of the last check of the chat, not from the last message read. A chat with more messages than one search reads goes on from where it stopped: before, every search first read again two weeks that had not changed.
- Channels without a discussion group no longer cost a request each: the chat list already says which ones have it. With a hundred such channels the search is about two minutes shorter.
- The program, README and the website say that with many groups the first search can take about an hour. Before, they promised a few minutes.
- The positions saved by 0.4.1 are used: the first search after the update does not start from the beginning.

## [0.4.1] - 2026-12-22

### Added

- README has a Support section, and PyPI shows a Funding link to the ways to support tgsweep on the website.

### Changed

- After the search tgsweep says where it looked for your reactions: how many days back, which chats have more new messages than one search reads and the date it reached there, and how many channel discussions it left out. Before, it stopped at these limits without a word. README has a section on them.
- The first search after the update takes longer: it reads the last 90 days of every chat again, because the positions saved by 0.4.0 and older are not used.

### Fixed

- A reaction put on a message that an earlier search had already read was never found. Now the next search reads the 14 days before the last check again.
- Reactions in the discussions of channels you have not joined were never searched. Now they are, if your comments were found there. A discussion that Telegram refuses to show does not stop the search.

Thanks to @kennelken for the report.

## [0.4.0] - 2026-12-02

### Added

- `tgsweep --left` finds your messages in the groups you left and deletes them in public groups without joining again. Telegram gives the list of those groups only through a data export request: tgsweep asks before sending it and finishes the export session before anything is deleted, also when the search fails. After a recent sign-in Telegram wants the request confirmed: tgsweep says where to press Allow on your phone and goes on in the same run once you have. If the request is still not confirmed when the run ends, the sign-out question defaults to no, because signing out cancels the confirmation. Private groups are only shown with the number of your messages: Telegram lets you delete them once you rejoin. Channels in the list are not opened, and service messages such as "joined the group" are neither counted nor deleted. Groups you created yourself are skipped, as in the main run. The main run now ends with a hint that `tgsweep --left` looks in the groups you left. Thanks to @darkvolg.

## [0.3.2] - 2026-12-02

### Added

- README and the website list other ways to install: read the uv installer before running it, get uv from Homebrew, WinGet or Scoop, or install tgsweep with pipx. install-check.yml checks the Homebrew and pipx ways too.

### Changed

- `tgsweep --lang ru --help` is in Russian throughout: the usage line, the heading of the options and the help of `-h` and `--version` came out in English before. The English help is unchanged.

## [0.3.1] - 2026-11-28

### Added

- Python 3.15: the tests run on it on Linux, macOS and Windows, and the package lists it. uv 0.13 installs Python 3.15 for new users.

### Changed

- Paths to the program's files are printed with ~ on macOS and Linux when they are inside the home folder: `~/Library/Application Support/tgsweep/logs/actions.jsonl` instead of `/Users/<name>/Library/...`. It is shorter, and a screenshot shared in an issue or a chat no longer shows the user name. Paths outside the home folder (`TGSWEEP_HOME` set elsewhere) and all paths on Windows are printed whole.
- The package description on PyPI reads "Delete your own messages, comments and reactions in the Telegram groups you select". The old one, "from the chats you pick", sounded as if private chats were touched and left out comments and reactions.

## [0.3.0] - 2026-11-27

The first release on PyPI. Version 0.2.0 was never released: builds with that number were installed from the archive of the main branch, and their changes are listed here.

### Added

- Install from PyPI with `uv tool install tgsweep` and update with `uv tool upgrade tgsweep`. If you installed tgsweep from the GitHub archive link, switch once with `uv tool install --force tgsweep`.
- English. The program speaks the system language: Russian on a Russian system, English otherwise. `--lang en` or `--lang ru` sets it and is remembered, `--lang auto` goes back to the system language, and the `TGSWEEP_LANG` variable overrides the saved choice.
- Letter keys work on the Russian keyboard layout: ф selects all chats, о and л move the cursor, н and т answer the sign-out question.

### Changed

- The QR code leaves the screen once it is not needed: before the next code, before the Two-Step Verification password, after sign-in, on an error and on Ctrl+C. Only one code is on the screen at a time. "Signed in." is printed after a QR or code sign-in.
- Long lines in the terminal wrap between words, never in the middle of one. Commands, links and the program folder are never split.
- The answers to the questions (the chats you selected, yes or no) are shown in the program's language.
- Dependencies have upper bounds, so a new major release of a library cannot break a new install. questionary and prompt-toolkit stay within their current minor versions.
- Proofread Russian messages: shorter notes on the skipped chats, and the sign-in help says that tgsweep works only with groups and channels instead of claiming it sees nothing else.

## [0.1.1] - 2026-11-26

### Added

- A status line during the search and the deletion, with a timer: which chat out of how many, how many messages are found and deleted, and when Telegram asks to wait. Telethon warnings are printed above it.
- The search remembers where it stopped in chats without your reactions and next time reads only new messages there.

### Changed

- Everything you confirm is deleted in one run, batch by batch, without searching again. The limits per run only set the batch size, and a reaction batch of 0 turns the reaction search off.
- Ctrl+C stops after the current request, and the report says how much is left. A reaction that could not be removed is found by the next search.

## [0.1.0] - 2026-11-26

### Added

- Deletes your own messages, comments on channel posts and reactions in the Telegram groups you select, on your own computer.
- Never opens private chats, bots, Saved Messages or the Telegram service chat, and never touches other people's messages, groups you created or your posts in channels.
- Sign-in with a QR code or with a code (`--code`), and an offer to sign out at the end. `--logout` signs out later.
- Nothing is deleted until you select chats and type the number of messages and reactions to delete.
- The deletion log `logs/actions.jsonl` holds chat and message numbers, no texts.

[Unreleased]: https://github.com/umbrella-at/tgsweep/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/umbrella-at/tgsweep/compare/v0.4.2...v0.5.0
[0.4.2]: https://github.com/umbrella-at/tgsweep/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/umbrella-at/tgsweep/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/umbrella-at/tgsweep/compare/v0.3.2...v0.4.0
[0.3.2]: https://github.com/umbrella-at/tgsweep/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/umbrella-at/tgsweep/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/umbrella-at/tgsweep/compare/v0.1.1...v0.3.0
[0.1.1]: https://github.com/umbrella-at/tgsweep/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/umbrella-at/tgsweep/tree/v0.1.0
