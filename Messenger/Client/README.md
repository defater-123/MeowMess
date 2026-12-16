# MeowMess — Client

В каталоге находятся три клиента с общим API:

- `client.py` — консольный клиент;
- `desktop.py` — настольное приложение с локальным сервером интерфейса;
- `web/` — статический HTML/CSS/JS-интерфейс без сборки.

`MeowMess.exe` запускает `Updater.exe` из своей папки. Версия хранится в
`version.py`; сейчас это **1.3.0**.

## Запуск из исходников

```bash
cd Messenger/Client
py client.py
py desktop.py
py desktop.py --no-window --port 8765
py desktop.py --api https://example.org
py desktop.py --no-server --no-updater
```

Ключи `desktop.py`:

| Ключ | Назначение |
|---|---|
| `--api URL` | адрес API мессенджера |
| `--port N` | порт локального сервера интерфейса; `0` выбирает свободный |
| `--no-window` | не открывать окно браузера |
| `--no-server` | не запускать локальный сервер мессенджера |
| `--no-updater` | не запускать `Updater.exe` |
| `--width N`, `--height N` | размер окна |

`desktop.py` обслуживает только статику и локальные маршруты `/__session`.
Сообщения, история, вложения и группы клиент запрашивает напрямую у `/api/*`
выбранного сервера.

## Адрес сервера и сессия

Порядок выбора API:

1. адрес из `?api=...` в окне настольного клиента;
2. адрес, сохранённый в профиле;
3. `http://127.0.0.1:8080`;
4. публичный `https://meowmess-opak6-2026.loca.lt`.

Адрес из `?api=...` всегда имеет приоритет. При переходе на другой API клиент
удаляет bearer-токен, выданный прежним сервером.

После входа клиент хранит токен, ник, id и адрес API в:

```text
%LOCALAPPDATA%\MeowMess\browser-profile\web-session.json
```

Пароль в браузере, `localStorage` и `web-session.json` не хранится. Старое
поле `meowmess-password` удаляется при запуске.

## Сборка

```bash
cd Messenger/Client
py build_exe.py      # dist/MeowMess.exe и dist/Updater.exe
py build_updater.py  # только dist/Updater.exe
py build_setup.py    # dist/MeowMess-Setup.exe
```

`MeowMess-Setup.exe` устанавливает клиент и updater в
`%LOCALAPPDATA%\MeowMess\app`, создаёт ярлыки и регистрирует удаление.
`MeowMess.exe` работает без установки, если `Updater.exe` лежит рядом.

Логи запуска:

- `meowmess-launcher.log` рядом с EXE;
- `%LOCALAPPDATA%\MeowMess\updater.log` для updater.

## Обновление

### Что проверяет updater

`Updater.exe` получает у клиента текущую версию, PID процесса и адреса API.
Он опрашивает `/api/update`, выбирает самую новую версию и скачивает EXE до
показа окна. Перед установкой файл проходит три проверки:

- размер совпадает с манифестом;
- SHA-256 совпадает с манифестом;
- первые байты файла содержат PE/MZ-сигнатуру `MZ`.

Пустой манифест, неверный хеш, неверный размер или файл без MZ-сигнатуры
останавливают установку.

### Две ветки после показа окна

**Позже** или крестик:

1. updater остаётся в фоне;
2. ждёт завершения PID клиента;
3. заменяет `MeowMess.exe`;
4. не запускает клиент повторно.

**Скачать**:

1. закрывает окно браузера с профилем MeowMess;
2. завершает процесс клиента;
3. заменяет `MeowMess.exe`;
4. запускает клиент заново.

После перезапуска updater не передаёт `--api`. Выбранный пользователем адрес
остаётся в профиле и снова получает приоритет.

### Публикация серверного обновления

```bash
cd Messenger/Client
py publish_update.py --version 1.3.0 --notes "Текст окна обновления"
```

Команда создаёт:

```text
Messenger/Server/updates/MeowMess.exe
Messenger/Server/updates/manifest.json
```

Сервер проверяет файл и манифест при каждом запросе `/api/update` и
`/api/update/download`. Папка `updates/` не входит в Git.

## Вложения через localtunnel

Обычный `<img src="https://.../api/file?id=...">` через localtunnel может
получить HTML-заглушку вместо изображения. Браузер не добавляет к такому
запросу служебный заголовок.

Клиент загружает вложение через `fetch` с заголовками:

```text
bypass-tunnel-reminder: true
serveo-skip-browser-warning: true
X-Pinggy-No-Screen: true
```

После загрузки клиент проверяет MIME-ответ, создаёт `blob:`-URL и передаёт его
`<img>`, `<audio>` или ссылке скачивания. HTML-заглушка отклоняется. Для
изображений сервер подтверждает растровый MIME по сигнатуре файла.

## Кэш и сообщения

Кэш `localStorage` разделён по API и аккаунту:

```text
meowmess_threads_<user>@<api>
meowmess_dialogs_<user>@<api>
meowmess_known_<user>@<api>
meowmess_cursor_<user>@<api>
```

Клиент удаляет старый кэш без суффикса API. При выходе он очищает кэш текущего
аккаунта и адреса, не затрагивая другие аккаунты.

`mid` связывает оптимистичное сообщение с подтверждением сервера. Ключ
дедупликации включает автора, поэтому одинаковый `mid` у двух участников
группы не смешивает сообщения.

## Команды консольного клиента

| Команда | Действие |
|---|---|
| текст | отправить в группу `general` |
| `/msg <ник> <текст>` | отправить личное сообщение |
| `@<ник> <текст>` | то же сокращённо |
| `/history` | последние сообщения группы |
| `/history <ник>` | история личного чата |
| `/web` | открыть настольное приложение |
| `/users` | участники группы |
| `/server` | текущий адрес сервера |
| `/raw` | последнее входящее сообщение в JSON |
| `/me` | ник и id |
| `/help` | список команд |
| `/quit` | выход |

## Проверка клиента

```bash
node --check web/api.js
node --check web/app.js
py -3 -m py_compile desktop.py updater.py publish_update.py
```

Полный серверный и updater-selftest запускается из `../Server`:

```bash
py -3 selftest.py --temp
```
