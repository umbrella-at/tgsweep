# tgsweep

[![Версия на PyPI](https://img.shields.io/pypi/v/tgsweep)](https://pypi.org/project/tgsweep/)
[![Версии Python](https://img.shields.io/pypi/pyversions/tgsweep)](https://pypi.org/project/tgsweep/)
[![Тесты](https://img.shields.io/github/actions/workflow/status/umbrella-at/tgsweep/tests.yml?branch=main&label=tests)](https://github.com/umbrella-at/tgsweep/actions/workflows/tests.yml)
[![Лицензия](https://img.shields.io/github/license/umbrella-at/tgsweep)](https://github.com/umbrella-at/tgsweep/blob/main/LICENSE)

[English](https://github.com/umbrella-at/tgsweep/blob/main/README.md) · Русский

![tgsweep удаляет сообщения в двух отмеченных группах Telegram](https://raw.githubusercontent.com/umbrella-at/tgsweep/main/docs/media/demo-ru.gif)

Запись на выдуманном аккаунте, паузы сокращены.

Удаляет ваши сообщения, комментарии к постам и реакции в группах Telegram, которые вы сами отметите. Работает на вашем компьютере: macOS, Windows или Linux. Сервер и бот не нужны.

Пошаговая инструкция для Windows, macOS и Linux: https://tgsweep.atworks.dev

Как появилась программа: [статья на Хабре](https://habr.com/ru/articles/1114282/)

Что tgsweep не делает никогда:

- не открывает личные чаты, ботов, «Избранное» и служебный чат Telegram;
- не трогает чужие сообщения, даже если вы админ группы;
- не трогает группы, которые вы создали, и ваши посты в каналах;
- ничего не удаляет без вашего выбора чатов и подтверждения.

## Установка

Нужен uv, менеджер Python-программ. Python он установит сам.

macOS и Linux, в Терминале:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows, в PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Затем подключите uv в текущем окне (или просто откройте новый терминал):

macOS и Linux:

```sh
source $HOME/.local/bin/env
```

Windows, в PowerShell:

```powershell
$env:Path = "$HOME\.local\bin;$env:Path"
```

Теперь установите tgsweep:

```sh
uv tool install tgsweep
```

uv скачает программу с PyPI, общего каталога программ на Python, вместе со всем необходимым.

### Без `curl | sh`

Установщик uv - это скрипт с сайта его авторов, компании Astral. Если не хотите запускать его не глядя, есть другие способы.

**Прочитать скрипт перед запуском.** Потом запустите его командой выше.

```sh
curl -LsSf https://astral.sh/uv/install.sh | less
```

```powershell
powershell -c "irm https://astral.sh/uv/install.ps1 | more"
```

**Поставить uv менеджером пакетов.** macOS:

```sh
brew install uv
```

Windows:

```powershell
winget install --id=astral-sh.uv -e
```

или `scoop install main/uv`. Дальше откройте новое окно терминала и выполните `uv tool install tgsweep`, как выше. Если после этого терминал не знает команду tgsweep, выполните `uv tool update-shell` и откройте ещё одно новое окно.

**Обойтись без uv.** Нужны Python 3.11 или новее и pipx:

```sh
pipx install tgsweep
```

Обновление: `pipx upgrade tgsweep`, удаление: `pipx uninstall tgsweep`. Если терминал не знает команду tgsweep, выполните `pipx ensurepath` и откройте новое окно терминала.

Сам tgsweep выкладывает на PyPI сценарий сборки в GitHub Actions по тегу, без паролей и токенов (trusted publishing). У каждого файла на PyPI видно, из какого репозитория и какого запуска он собран.

## Обновление

Одна команда скачает и установит свежую версию:

```sh
uv tool upgrade tgsweep
```

Если вы ставили tgsweep раньше по ссылке на архив с GitHub, один раз перейдите на версию с PyPI:

```sh
uv tool install --force tgsweep
```

## api_id и api_hash

Сторонним программам для Telegram нужен свой ключ. Он бесплатный:

1. Откройте https://my.telegram.org и войдите по номеру телефона. Код придёт в Telegram.
2. Выберите API development tools и создайте приложение. Название и адрес любые, платформа Desktop.
3. При первом запуске tgsweep спросит App api_id и App api_hash. api_hash при вводе не виден.

Они сохраняются только на вашем компьютере.

## Запуск

```sh
tgsweep
```

1. Вход по QR-коду: на телефоне Telegram, Настройки, Устройства, «Подключить устройство». Если стоит облачный пароль, tgsweep его спросит. Без камеры можно войти по коду: `tgsweep --code`.
2. Выберите, какие сообщения удалить: все, даже сегодняшние, или старше 1, 2, 7 или 30 дней.
3. tgsweep найдёт ваши сообщения в группах и комментарии к постам каналов. В больших чатах поиск занимает несколько минут, внизу видно, какой чат он сейчас просматривает и сколько прошло времени. Следующий поиск быстрее: чаты, где ваших реакций не нашлось, tgsweep запоминает и читает только новые сообщения.
4. Отметьте чаты пробелом и нажмите Enter. Сначала не отмечено ничего.
5. Введите число, которое покажет tgsweep: столько сообщений и реакций будет удалено. Вернуть их нельзя.
6. Удаляется всё отмеченное за один раз, с паузами, чтобы Telegram не ограничил аккаунт. Внизу видно, сколько уже удалено. Если Telegram просит подождать, tgsweep ждёт и пишет об этом. Ctrl+C останавливает после текущего запроса, оставшееся найдётся при следующем запуске.
7. В конце tgsweep предложит выйти из аккаунта на этом компьютере. Так безопаснее: файл входа открывает весь аккаунт.

Группы, из которых вы уже вышли: `tgsweep --left`. Их список Telegram отдаёт только по запросу на экспорт данных, поэтому tgsweep сначала спросит разрешения. Если вы вошли недавно, Telegram попросит подтвердить запрос: в чат «Telegram» на телефоне придёт сообщение о запросе на экспорт данных, нажмите в нём «Разрешить» (Allow) и вернитесь в tgsweep, он продолжит сам. В открытых группах ваши сообщения удаляются без повторного вступления. В закрытых tgsweep только покажет, сколько их осталось: удалить их можно, если вернуться в группу по приглашению. Каналы из этого списка не открываются.

Выйти позже: `tgsweep --logout`. Сеанс можно завершить и в самом Telegram: Настройки, Устройства, сеанс tgsweep, «Завершить сеанс».

Язык программы выбирается по системе: русский, если система на русском, иначе английский. Вручную: `tgsweep --lang ru` или `--lang en`, выбор запоминается; вернуть автоматический: `--lang auto`. Переменная `TGSWEEP_LANG` (ru, en или auto) важнее сохранённого выбора.

## Где лежат файлы

| Система | Папка |
|---|---|
| macOS | `~/Library/Application Support/tgsweep` |
| Windows | `%LOCALAPPDATA%\tgsweep` |
| Linux | `~/.local/share/tgsweep` |

Там файл входа (`tgsweep.session`), api_id и api_hash (`credentials.json`), `settings.json` с выбранным языком, если вы его меняли, и журнал удалений `logs/actions.jsonl`: номера чатов и сообщений, без текстов. Другую папку можно задать переменной `TGSWEEP_HOME`.

## Удаление программы

```sh
tgsweep --logout
uv tool uninstall tgsweep
```

Затем удалите папку из таблицы выше.

## Поддержать

tgsweep бесплатный. Если он вам пригодился, способы поддержать есть на сайте: https://tgsweep.atworks.dev/#support

## Похожие программы

tgsweep не первый такой инструмент. Если он вам не подойдёт, посмотрите [telegram-delete-all-messages](https://github.com/gurland/telegram-delete-all-messages), [TgEraser](https://github.com/en9inerd/tgeraser) или [wipemychat](https://github.com/rusq/wipemychat). Что tgsweep делает по-своему: ищет сразу по всем вашим группам и до выбора показывает, сколько ваших сообщений в каждой; находит и комментарии к постам в каналах, и ваши реакции на сообщения за последние 90 дней; командой `tgsweep --left` находит ваши сообщения и в группах, из которых вы вышли; не открывает личные чаты и пропускает группы, которые вы создали; перед удалением просит ввести число и ведёт журнал без текстов сообщений; ставится одной командой uv вместе с Python и входит по QR-коду.

## Лицензия

MIT
