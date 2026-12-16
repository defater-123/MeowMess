# MeowMess

MeowMess — мессенджер с HTTP/JSON API, веб-интерфейсом и настольным
приложением Windows. Клиент работает с локальным или публичным сервером,
поддерживает личные сообщения, группы, вложения, голосовые, фото и обновление
через отдельный `Updater.exe`.

Текущая версия клиента: **1.3.0**.

## Состав репозитория

```text
MeowMess/
├── Messenger/
│   ├── Server/
│   │   ├── run.py             сервер и туннель
│   │   ├── server.py          API, сообщения, группы, вложения
│   │   ├── auth.py            PBKDF2 и постоянные bearer-сессии
│   │   ├── storage.py         атомарное JSON-хранилище
│   │   ├── archive.py         текстовый архив переписки
│   │   ├── file_store.py      вложения и проверка MIME
│   │   ├── update_store.py    манифест и проверка EXE обновления
│   │   ├── selftest.py        автоматические сценарии
│   │   ├── data/              пользователи, группы, сообщения, inbox
│   │   ├── cloude/chat/       архив *.txt
│   │   ├── cloude/files/      вложения и index.json
│   │   └── updates/           опубликованный EXE и manifest.json
│   └── Client/
│       ├── client.py          консольный клиент
│       ├── desktop.py         настольное приложение и локальная статика
│       ├── updater.py         отдельный фоновый обновлятор
│       ├── version.py         версия клиента
│       ├── publish_update.py  публикация EXE в Server/updates
│       └── web/               HTML/CSS/JS интерфейса
└── README.md
```

## Быстрый запуск

### Сервер

```bash
cd Messenger/Server
py run.py
```

По умолчанию сервер слушает `http://127.0.0.1:8080`. Менеджер туннелей
поднимает публичный адрес и записывает его в `data/server.json`. В текущей
конфигурации закреплён поддомен `meowmess-opak6-2026.loca.lt`.

Для локального запуска без внешнего адреса:

```bash
py run.py --no-tunnel
```

### Настольный клиент

```bash
cd Messenger/Client
py desktop.py
```

Клиент поднимает локальный сервер интерфейса и открывает окно Edge или Chrome
в режиме приложения. Если сервер мессенджера на `127.0.0.1:8080` не отвечает,
`desktop.py` запускает его. Другой адрес можно задать флагом:

```bash
py desktop.py --api https://example.org
```

Адрес из `?api=...` имеет приоритет над адресом, сохранённым в профиле.
Клиент сохраняет bearer-токен, но не пароль, в файле:

```text
%LOCALAPPDATA%\MeowMess\browser-profile\web-session.json
```

Профиль браузера хранится в `%LOCALAPPDATA%`, поэтому вход переживает
перезапуск клиента и обновление EXE.

## Готовые файлы

| Файл | Назначение |
|---|---|
| `Messenger/Client/dist/MeowMess.exe` | переносимый клиент |
| `Messenger/Client/dist/Updater.exe` | отдельный обновлятель; должен лежать рядом с клиентом |
| `Messenger/Client/dist/MeowMess-Setup.exe` | установщик с ярлыками и удалением |

Сборка:

```bash
cd Messenger/Client
py build_exe.py      # MeowMess.exe и Updater.exe
py build_setup.py    # MeowMess-Setup.exe
```

`MeowMess.exe` запускает `Updater.exe` одновременно с мессенджером. Обновлятель
проверяет несколько адресов API, выбирает самую новую версию, скачивает EXE и
показывает окно **«Обновление доступно»**.

- **Позже** или крестик: обновлятель ждёт фактического закрытия клиента,
  заменяет EXE и не запускает клиент повторно.
- **Скачать**: обновлятель закрывает мессенджер, заменяет EXE и запускает
  клиент заново.

Перед заменой updater сверяет размер, SHA-256 и PE/MZ-сигнатуру файла.

## Публикация обновления

```bash
cd Messenger/Client
py publish_update.py --version 1.3.0 --notes "Что изменилось"
```

Скрипт копирует `dist/MeowMess.exe` в `Messenger/Server/updates/MeowMess.exe`
и создаёт `manifest.json` с версией, размером и SHA-256. Сервер проверяет эти
данные перед выдачей файла:

- `GET /api/update` — доступная версия и метаданные;
- `GET /api/update/download` — сам EXE.

Папка `Messenger/Server/updates/` не входит в Git. Готовые EXE публикуются как
assets GitHub Release.

## Сообщения и вложения

Веб-клиент отправляет сообщения по `mid`. Идемпотентность учитывает пару
**автор + `mid`**: два участника группы могут использовать одинаковый `mid`,
не поглощая сообщения друг друга.

Фото, голосовые и другие файлы проходят через `fetch` с tunnel-заголовками.
Клиент проверяет MIME-ответ, создаёт локальный `blob:`-URL и показывает файл
в интерфейсе. Такой способ обходит защитную HTML-страницу localtunnel, из-за
которой обычный `<img src="https://.../api/file?id=...">` показывал пустое
место.

Сервер принимает только подтверждённые растровые изображения: PNG, JPEG, GIF,
WebP и BMP. HTML, SVG и исполняемый контент выдаются как вложение с
`nosniff`, CSP sandbox и безопасным `Content-Disposition`.

Личный архив лежит в `Messenger/Server/cloude/chat/`. Имена файлов различают
группы и личные пары:

```text
group-general.txt
direct-alex~mognul.txt
```

## Сессии и авторизация

`POST /api/login` выдаёт bearer-токен со сроком 12 часов. Сервер хранит
активные токены в `data/sessions.json`, переживает перезапуск и отзывает их
через `POST /api/logout`. Отозванный или истёкший токен нельзя обойти паролем
из того же запроса.

Пароли хранятся как `PBKDF2-HMAC-SHA256` с индивидуальной солью. Клиент не
сохраняет пароль в браузере или в `web-session.json`.

## Проверка

```bash
py -3 -m py_compile Messenger/Client/updater.py Messenger/Client/desktop.py
node --check Messenger/Client/web/api.js
node --check Messenger/Client/web/app.js
cd Messenger/Server
py -3 selftest.py --temp
```

Selftest проверяет регистрацию, вход, TTL и отзыв токенов, права групп,
идемпотентность, одинаковый `mid` у разных авторов, вложения, очистку истории,
inbox с курсором, публикацию обновления и обе ветки updater.

Подробности API и сервера: `Messenger/Server/README.md`.
Подробности клиента и updater: `Messenger/Client/README.md`.
