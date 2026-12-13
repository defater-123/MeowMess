# MeowMess

Мессенджер на Python. Серверная часть готова и проверена, клиент — следующий шаг.

```
Messenger/
├── Server/     сервер: JSON API, база в JSON, туннель с публичным адресом
└── Client/     папка под клиент (пока пустая)
```

## Запуск

```bash
cd Messenger/Server
python setup.py     # cloudflared + data/ + проверка сети
python run.py       # сервер + туннель, печатает публичный адрес
```

Подробности, формат сообщений, полный API и список туннелей — в
[Server/README.md](Server/README.md).

## Коротко

- **Транспорт** — HTTP/1.1 + JSON, только стандартная библиотека Python.
- **База** — обычные JSON-файлы (`users.json`, `groups.json`, `messages.json`).
- **Публичный адрес** — бесплатный туннель, в РФ работает Cloudflare
  (`trycloudflare.com`) и Serveo; менеджер сам перебирает сервисы и
  переключается, если туннель упал.
- **Real-time** — long-polling на `/api/inbox`, без WebSocket и без зависимостей.
- **Пароли** — PBKDF2-HMAC-SHA256 (200k итераций, индивидуальная соль), в
  ответах маскируются.
