# -*- coding: utf-8 -*-
"""
MeowMess — сервер мессенджера.

Протокол: HTTP/1.1 + JSON (только стандартная библиотека Python 3.8+).

Формат сообщения — ровно тот, что ты описал:

    {
      "user":    "Mognul",
      "id":      "0001",
      "password":"<ваш пароль>",
      "message2":"user/sigma",
      "message": "Здаров братиш как дела у меня кайф"
    }

    message2 = "user/<ник>"   -> личное сообщение
    message2 = "group/<имя>"  -> сообщение в группу

Роуты:
    POST /api/register      регистрация пользователя
    POST /api/login         вход -> токен
    POST /api/send          отправить сообщение (личное или в группу)
    GET  /api/inbox         забрать входящие (long-polling, ~real-time)
    GET  /api/history       история переписки
    POST /api/group/create  создать группу
    POST /api/group/join    вступить в группу
    POST /api/group/leave   выйти из группы
    GET  /api/groups        список групп
    GET  /api/public        публичный адрес сервера (из туннеля)
    GET  /api/info          сведения о сервере
    GET  /api/update        манифест обновления настольного клиента
    GET  /api/update/download  файл обновления MeowMess.exe
    GET  /health            healthcheck

Запуск:  python run.py
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse

from archive import ChatArchive
from auth import SessionStore, hash_password, is_prehashed, verify_prehashed, verify_password
from file_store import FileStore, MAX_AVATAR_SIZE, sniff_image_type
from landing import render as render_landing
from storage import DataDirectoryLock, JSONStore, read_json_file, write_json_file
from update_store import UpdateStore

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

MASKED = "***"
USER_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,32}$")
DEFAULT_GROUP = "general"
MAX_JSON_BODY = 2 * 1024 * 1024
MAX_UPLOAD_BODY = 30 * 1024 * 1024
MAX_AVATAR_BODY = 6 * 1024 * 1024
MAX_DISCARD_BODY = 64 * 1024 * 1024
START_TIME = time.time()


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_config() -> Dict[str, Any]:
    cfg = read_json_file(CONFIG_PATH, {}) or {}
    cfg.setdefault("host", "127.0.0.1")
    cfg.setdefault("port", 8080)
    cfg.setdefault("server_name", "MeowMess")
    cfg.setdefault("tunnel", {})
    cfg["tunnel"].setdefault("enabled", True)
    cfg["tunnel"].setdefault("provider", "auto")
    cfg["tunnel"].setdefault(
        "providers", ["localtunnel", "cloudflare", "serveo", "pinggy", "ngrok", "bore"]
    )
    cfg["tunnel"].setdefault("serveo_subdomain", None)
    cfg["tunnel"].setdefault("localtunnel_subdomain", None)
    cfg["tunnel"].setdefault("ngrok_authtoken", None)
    cfg["tunnel"].setdefault("cloudflared_path", None)
    cfg["tunnel"].setdefault("verify", True)
    return cfg


# ===========================================================================
#  Прикладная логика
# ===========================================================================
class App:
    """Вся работа с пользователями, группами и сообщениями."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self._data_lock = None
        try:
            self._data_lock = DataDirectoryLock(DATA_DIR).acquire()
            self.users = JSONStore(os.path.join(DATA_DIR, "users.json"), {"users": []})
            self.groups = JSONStore(os.path.join(DATA_DIR, "groups.json"), {"groups": []})
            self.messages = JSONStore(os.path.join(DATA_DIR, "messages.json"), {"direct": {}})
            self.sessions = SessionStore(path=os.path.join(DATA_DIR, "sessions.json"))
            # Постоянный журнал входящих. Курсор клиента позволяет нескольким
            # вкладкам получать события независимо, а серверу — не терять их при
            # перезапуске.
            self.inbox_store = JSONStore(
                os.path.join(DATA_DIR, "inbox.json"),
                {"events": {}, "seq": {}, "unread": {}, "unread_mids": {}, "legacy": {}},
            )
            self._lock = threading.RLock()
            self._inbox_event = threading.Event()
            self._init_legacy_inbox_cursors()
            self._send_events: Dict[str, List[float]] = {}
            self._upload_events: Dict[str, List[float]] = {}
            self._auth_failures: Dict[str, List[float]] = {}
            self._register_events: Dict[str, List[float]] = {}

            # Старым сообщениям без mid назначаем постоянный идентификатор:
            # иначе их нельзя надёжно скрыть, отредактировать или удалить.
            self._migrate_legacy_mids()
            # Текстовые копии переписки в cloude/chat/*.txt.
            self.archive = ChatArchive(self.users, self.groups, self.messages)
            count = self.archive.sync()
            print(f"[archive] в cloude/chat: {count} файлов")
            self.files = FileStore()
            self.updates = UpdateStore()
            self._migrate_attachments()
        except Exception:
            if self._data_lock is not None:
                self._data_lock.release()
                self._data_lock = None
            raise

    def close(self) -> None:
        """Освобождает блокировку data-dir после остановки HTTP-сервера."""
        lock = self._data_lock
        self._data_lock = None
        if lock is not None:
            lock.release()

    # ------------------------------------------------------------- helpers
    @staticmethod
    def read_multipart(content_type: str, raw: bytes):
        """Разбирает multipart/form-data стандартными средствами (email)."""
        from email import policy
        from email.parser import BytesParser

        header = ("Content-Type: " + content_type + "\r\n"
                  "MIME-Version: 1.0\r\n\r\n").encode("utf-8", "replace")
        message = BytesParser(policy=policy.default).parsebytes(header + raw)
        fields: Dict[str, str] = {}
        uploads: List[tuple] = []
        if message.is_multipart():
            for part in message.iter_parts():
                disposition = part.get("Content-Disposition") or ""
                name = part.get_param("name", header="content-disposition")
                filename = part.get_filename()
                if filename and any(ord(c) > 127 for c in filename):
                    # email decoder читает параметр как latin-1, а браузер шлёт
                    # UTF-8 — перекодируем обратно.
                    try:
                        filename = filename.encode("latin-1").decode("utf-8")
                    except (UnicodeEncodeError, UnicodeDecodeError):
                        pass
                payload = part.get_payload(decode=True) or b""
                if filename:
                    uploads.append((name or "file", filename, payload,
                                    part.get_content_type() or ""))
                elif name:
                    fields[str(name)] = payload.decode("utf-8", "replace")
        return fields, uploads
    # ------------------------------------------------------------- helpers
    @staticmethod
    def _key(user: str) -> str:
        return user.lower()

    def find_user(self, name: str) -> Optional[Dict[str, Any]]:
        target = self._key(name)
        for record in self.users.data.get("users", []):
            if self._key(record.get("user", "")) == target:
                return record
        return None

    def find_group(self, name: str) -> Optional[Dict[str, Any]]:
        target = self._key(name)
        for group in self.groups.data.get("groups", []):
            if self._key(group.get("name", "")) == target:
                return group
        return None

    def next_user_id(self) -> str:
        max_id = 0
        for record in self.users.data.get("users", []):
            raw = str(record.get("id", ""))
            if raw.isdigit():
                max_id = max(max_id, int(raw))
        return f"{max_id + 1:04d}"

    def next_group_id(self) -> str:
        max_id = 0
        for group in self.groups.data.get("groups", []):
            raw = str(group.get("id", "")).lstrip("g")
            if raw.isdigit():
                max_id = max(max_id, int(raw))
        return f"g{max_id + 1:04d}"

    # ------------------------------------------------------------ register
    def register(self, user: str, password: str) -> Tuple[bool, Dict[str, Any]]:
        user = (user or "").strip()
        if not USER_RE.match(user):
            return False, {"error": "invalid_user",
                           "detail": "ник: 2-32 символа, латиница/цифры/._-"}
        if not password or len(str(password)) < 4:
            return False, {"error": "weak_password", "detail": "пароль минимум 4 символа"}
        stored_password = str(password)
        if is_prehashed(stored_password):
            # Клиент уже прислал готовый PBKDF2-хеш — хешировать его ещё раз
            # нельзя, иначе последующий вход с этим же хешем не пройдёт.
            try:
                _, iterations, _, digest = stored_password.split("$", 3)
                iterations_int = int(iterations)
                if iterations_int < 1000 or iterations_int > 5_000_000 or not re.fullmatch(r"[0-9a-f]{32,128}", digest):
                    raise ValueError
            except (ValueError, TypeError):
                return False, {"error": "weak_password", "detail": "некорректный PBKDF2-хеш"}
        else:
            stored_password = hash_password(stored_password)
        with self._lock:
            if self.find_user(user):
                return False, {"error": "user_exists", "detail": f"ник {user} уже занят"}
            record = {
                "id": self.next_user_id(),
                "user": user,
                "password": stored_password,
                "created": now_iso(),
            }
            self.users.data.setdefault("users", []).append(record)
            self.users.save()
            # Новый пользователь начинает с текущего состояния журнала.
            inbox_data = self._inbox_data()
            inbox_key = self._inbox_key(user)
            inbox_data["legacy"].setdefault(inbox_key, {})[f"{inbox_key}|*"] = \
                int(inbox_data["seq"].get(inbox_key, 0))
            self.inbox_store.save()
        return True, {"ok": True, "user": record["user"], "id": record["id"]}

    # ----------------------------------------------------------------- auth
    @staticmethod
    def _rate_limited(store: Dict[str, List[float]], keys: List[str],
                      limit: int, window: float, consume: bool = False) -> bool:
        now = time.time()
        limited = False
        for key in keys:
            events = store.setdefault(key, [])
            events[:] = [stamp for stamp in events if stamp >= now - window]
            if len(events) >= limit:
                limited = True
        if consume and not limited:
            for key in keys:
                store.setdefault(key, []).append(now)
        return limited

    def auth_rate_limited(self, ip: str, user: str) -> bool:
        """Не больше 10 неудач на аккаунт и 100 — с одного адреса за 5 минут.

        Через общий туннель все клиенты видятся с одного IP, поэтому лимит
        по IP не должен блокировать остальных из-за одного пользователя.
        """
        with self._lock:
            if self._rate_limited(self._auth_failures,
                                  [f"user:{self._key(user)}"], 10, 300):
                return True
            return self._rate_limited(self._auth_failures, [f"ip:{ip}"], 100, 300)

    def record_auth_failure(self, ip: str, user: str) -> None:
        with self._lock:
            for key in (f"user:{self._key(user)}", f"ip:{ip}"):
                events = self._auth_failures.setdefault(key, [])
                events[:] = [stamp for stamp in events if stamp >= time.time() - 300]
                events.append(time.time())

    def clear_auth_failures(self, ip: str, user: str) -> None:
        with self._lock:
            # Успешный вход сбрасывает счётчик конкретного ника, но не общий
            # IP-лимит: иначе один известный пароль позволял бы бесконечно
            # чередовать успешные входы и неудачные попытки подбора.
            self._auth_failures.pop(f"user:{self._key(user)}", None)

    def registration_allowed(self, ip: str, user: str) -> bool:
        """Не больше 3 регистраций на ник и 100 за час с одного адреса."""
        with self._lock:
            per_user = self._rate_limited(
                self._register_events, [f"user:{self._key(user)}"], 3, 3600)
            per_ip = self._rate_limited(
                self._register_events, [f"ip:{ip}"], 100, 3600)
            if per_user or per_ip:
                return False
            self._register_events.setdefault(f"user:{self._key(user)}", []).append(time.time())
            self._register_events.setdefault(f"ip:{ip}", []).append(time.time())
            return True

    def check_auth(self, user: str, password: str,
                   token: Optional[str] = None) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        """Проверяет пару (user, password) либо Bearer-токен.

        Bearer-токен хранится на сервере между перезапусками и имеет TTL.
        Для совместимости с консольным клиентом дополнительно принимается
        явный пароль в теле запроса.
        """
        if token:
            resolved = self.sessions.resolve(token)
            if resolved:
                record = self.find_user(resolved)
                if record:
                    return True, record, ""
            # Отозванный или истёкший токен нельзя обойти паролем: иначе
            # logout не выполнял бы свою функцию.
            return False, None, "invalid_token"

        record = self.find_user(user or "")
        if not record:
            return False, None, "unknown_user"
        supplied = password or ""
        stored = record.get("password", "")
        if is_prehashed(supplied):
            ok = verify_prehashed(supplied, stored)
        else:
            ok = verify_password(supplied, stored)
        if not ok:
            return False, None, "bad_password"
        return True, record, ""

    def can_access_target(self, user: Dict[str, Any], target: str) -> Tuple[bool, str]:
        """Проверяет, имеет ли пользователь право работать с чатом."""
        kind, name = self.parse_target(target)
        if not name:
            return False, "bad_target"
        if kind == "group":
            group = self.find_group(name)
            if not group:
                return False, "group_not_found"
            members = [self._key(member) for member in group.get("members", [])]
            if self._key(user["user"]) not in members:
                return False, "not_member"
            return True, ""
        if kind != "user":
            return False, "bad_target"
        if not self.find_user(name):
            return False, "user_not_found"
        return True, ""

    def file_target(self, user: Dict[str, Any], target: str) -> str:
        """Канонический ключ хранилища для файлов конкретной переписки.

        Для личного чата ключ содержит обоих участников: иначе файлы,
        отправленные разным людями одному пользователю, смешивались бы
        в одном списке.
        """
        kind, name = self.parse_target(target)
        if kind == "group":
            group = self.find_group(name)
            return f"group/{self._key(group.get('name', name))}" if group else f"group/{self._key(name)}"
        other = self.find_user(name)
        if not other:
            return f"user/{self._key(name)}"
        pair = sorted([self._key(user["user"]), self._key(other["user"])])
        return "direct/" + "|".join(pair)

    def _migrate_legacy_mids(self) -> None:
        """Выдаёт старым сообщениям постоянные mid и сохраняет базу."""
        groups_changed = False
        messages_changed = False
        for group in self.groups.data.get("groups", []):
            for item in group.get("messages", []):
                if isinstance(item, dict) and not item.get("mid"):
                    item["mid"] = "legacy-" + uuid.uuid4().hex
                    groups_changed = True
        for items in (self.messages.data.get("direct", {}) or {}).values():
            for item in items:
                if isinstance(item, dict) and not item.get("mid"):
                    item["mid"] = "legacy-" + uuid.uuid4().hex
                    messages_changed = True
        if groups_changed:
            self.groups.save()
        if messages_changed:
            self.messages.save()

    def _migrate_attachments(self) -> None:
        """Восстанавливает старые target-значения и чистит неотправленные файлы."""
        mapping: Dict[str, str] = {}
        attached = set()
        for key, items in self.messages.data.get("direct", {}).items():
            names = [part for part in str(key).split("|") if part]
            canonical = "direct/" + "|".join(sorted([self._key(n) for n in names[:2]]))
            for item in items:
                file_info = item.get("file") if isinstance(item, dict) else None
                if not isinstance(file_info, dict) or not file_info.get("id"):
                    continue
                file_id = str(file_info["id"])
                attached.add(file_id)
                info = self.files.get(file_id)
                if info and str(info.get("target", "")).lower() == str(item.get("message2", "")).lower():
                    # Старый формат: user/<собеседник> вместо direct/<пара>.
                    mapping[file_id] = canonical
        for group in self.groups.data.get("groups", []):
            for item in group.get("messages", []):
                file_info = item.get("file") if isinstance(item, dict) else None
                if isinstance(file_info, dict) and file_info.get("id"):
                    attached.add(str(file_info["id"]))
            avatar = group.get("avatar")
            if isinstance(avatar, dict) and avatar.get("id"):
                attached.add(str(avatar["id"]))
                mapping[str(avatar["id"])] = f"avatar/group/{group.get('name', '')}"
        if mapping:
            self.files.migrate_targets(mapping)
        for file_id in attached:
            self.files.mark_attached(file_id)
        self.files.gc_pending()

    # ------------------------------------------------------------ messages
    @staticmethod
    def parse_target(message2: str) -> Tuple[str, str]:
        raw = (message2 or "").strip()
        if "/" in raw:
            kind, _, name = raw.partition("/")
            return kind.strip().lower(), name.strip()
        return "user", raw

    def branch_for(self, user: str, envelope: Dict[str, Any]) -> str:
        """Ветка диалога относительно конкретного получателя.

        ``message2`` личного сообщения хранится относительно отправителя.
        Поэтому у Bob входящее сообщение от Alice лежит в ветке user/alice,
        а у Alice её собственное эхо — в user/bob.
        """
        kind, name = self.parse_target(str(envelope.get("message2", "")))
        if kind == "group":
            return f"group/{name}"
        sender = str(envelope.get("user", ""))
        if self._key(sender) == self._key(user):
            peer = str(envelope.get("recipient") or name)
        else:
            peer = sender or name
        return f"user/{peer}"

    @staticmethod
    def _inbox_key(user: str) -> str:
        return str(user or "").lower()

    def _inbox_data(self) -> Dict[str, Any]:
        data = self.inbox_store.data
        if not isinstance(data, dict):
            data = {"events": {}, "seq": {}, "unread": {}, "unread_mids": {}, "legacy": {}}
            self.inbox_store._data = data
        for key in ("events", "seq", "unread", "unread_mids", "legacy"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        return data

    def _init_legacy_inbox_cursors(self) -> None:
        """Задаёт стартовую позицию для клиентов без курсора.

        Уже сохранённый ack не меняем: после перезапуска непрочитанные
        события должны доставляться повторно. Новому пользователю курсор
        соответствует состоянию сервера на момент регистрации.
        """
        with self._lock:
            data = self._inbox_data()
            changed = False
            for record in self.users.data.get("users", []):
                key = self._inbox_key(str(record.get("user", "")))
                if not key:
                    continue
                legacy = data["legacy"].setdefault(key, {})
                if not isinstance(legacy, dict):
                    legacy = {}
                    data["legacy"][key] = legacy
                if f"{key}|*" not in legacy:
                    legacy[f"{key}|*"] = int(data["seq"].get(key, 0))
                    changed = True
            if changed:
                self.inbox_store.save()

    def _inbox_events(self, user: str) -> List[Dict[str, Any]]:
        events = self._inbox_data()["events"].get(self._inbox_key(user), [])
        return events if isinstance(events, list) else []

    def deliver(self, user: str, envelope: Dict[str, Any],
                unread: bool = True) -> None:
        """Добавляет событие в постоянный журнал получателя.

        unread=False — для эха и служебных событий: они не должны увеличивать
        счётчик непрочитанных.
        """
        branch = self.branch_for(user, envelope).lower()
        key = self._inbox_key(user)
        with self._lock:
            data = self._inbox_data()
            seq = int(data["seq"].get(key, 0)) + 1
            data["seq"][key] = seq
            events = data["events"].setdefault(key, [])
            if not isinstance(events, list):
                events = []
                data["events"][key] = events
            events.append({
                "seq": seq,
                "branch": branch,
                "envelope": dict(envelope),
                "unread": bool(unread),
                "time": now_iso(),
            })
            # Журнал нужен для восстановления после перезапуска, но не должен
            # расти бесконечно. История сообщений остаётся в основной базе.
            if len(events) > 10000:
                del events[:-10000]
            if unread:
                unread_key = f"{key}|{branch}"
                envelope = dict(envelope)
                mid = str(envelope.get("mid") or "")
                token = (f"{str(envelope.get('user', '')).lower()}|{mid}"
                         if mid else f"seq|{seq}")
                unread_mids = data["unread_mids"].setdefault(unread_key, [])
                if not isinstance(unread_mids, list):
                    unread_mids = []
                    data["unread_mids"][unread_key] = unread_mids
                if token not in unread_mids:
                    unread_mids.append(token)
                    data["unread"][unread_key] = int(data["unread"].get(unread_key, 0)) + 1
            self.inbox_store.save()
        self._inbox_event.set()

    def inbox_after(self, user: str, after: int = 0,
                    branch: str = "") -> List[Dict[str, Any]]:
        """Возвращает события с seq больше ``after``."""
        branch = str(branch or "").lower()
        result = []
        with self._lock:
            for event in self._inbox_events(user):
                try:
                    seq = int(event.get("seq", 0))
                except (TypeError, ValueError):
                    continue
                if seq <= after:
                    continue
                if branch and str(event.get("branch", "")).lower() != branch:
                    continue
                result.append(dict(event))
            result.sort(key=lambda item: int(item.get("seq", 0)))
        return result[:100]

    def inbox_cursor(self, user: str) -> int:
        key = self._inbox_key(user)
        with self._lock:
            return int(self._inbox_data()["seq"].get(key, 0))

    def legacy_inbox(self, user: str, branch: str = "") -> Tuple[List[Dict[str, Any]], int]:
        """Совместимый режим для клиентов без курсора.

        Ack хранится и для каждой ветки, и общий. Поэтому фильтр одного чата не
        выбрасывает сообщения из других диалогов, а переход между фильтром и
        общим режимом не возвращает уже доставленное событие второй раз.
        """
        key = self._inbox_key(user)
        branch = str(branch or "").lower()
        with self._lock:
            data = self._inbox_data()
            legacy = data["legacy"].setdefault(key, {})
            if not isinstance(legacy, dict):
                legacy = {}
                data["legacy"][key] = legacy
            global_key = f"{key}|*"
            global_ack = int(legacy.get(global_key, 0))
            candidates: List[Dict[str, Any]] = []
            for event in self._inbox_events(user):
                event_branch = str(event.get("branch", "")).lower()
                if branch and event_branch != branch:
                    continue
                try:
                    seq = int(event.get("seq", 0))
                except (TypeError, ValueError):
                    continue
                branch_key = f"{key}|{event_branch}"
                if branch_key not in legacy:
                    # Ветка, для которой ещё не было ack, начинает с общего
                    # consumed-position. Всё, что уже отдано общим режимом,
                    # повторно не возвращается.
                    legacy[branch_key] = global_ack
                if seq <= int(legacy.get(branch_key, global_ack)):
                    continue
                candidates.append(dict(event))
            candidates.sort(key=lambda item: int(item.get("seq", 0)))
            events = candidates[:100]
            changed = False
            for event in events:
                event_branch = str(event.get("branch", "")).lower()
                branch_key = f"{key}|{event_branch}"
                seq = int(event.get("seq", 0))
                if seq > int(legacy.get(branch_key, global_ack)):
                    legacy[branch_key] = seq
                    changed = True
            if events and not branch:
                # В общем режиме все события до последнего доставленного уже
                # либо были доставлены веткой, либо доставлены сейчас.
                last_seq = max(int(item.get("seq", 0)) for item in events)
                if last_seq > global_ack:
                    legacy[global_key] = last_seq
                    changed = True
            if changed:
                self.inbox_store.save()
            cursor = max([int(item.get("seq", 0)) for item in events], default=0)
            return events, cursor

    def mark_read(self, user: str, branch: str) -> None:
        """Снимает непрочитанные в указанной ветке."""
        key = self._inbox_key(user)
        unread_key = f"{key}|{str(branch or '').lower()}"
        with self._lock:
            data = self._inbox_data()
            changed = False
            if int(data["unread"].get(unread_key, 0)) > 0:
                data["unread"][unread_key] = 0
                changed = True
            if unread_key in data["unread_mids"]:
                data["unread_mids"][unread_key] = []
                changed = True
            if changed:
                self.inbox_store.save()

    def _remove_unread_mid(self, user: str, branch: str, mid: str,
                           author: str = "") -> None:
        """Убирает из unread конкретное скрытое/удалённое сообщение.

        Идентичность сообщения — пара ``автор + mid``: два автора могут
        независимо использовать одинаковый ``mid``.
        """
        if not mid:
            return
        key = self._inbox_key(user)
        unread_key = f"{key}|{str(branch or '').lower()}"
        exact = (f"{str(author or '').lower()}|{mid}"
                 if author else "")
        with self._lock:
            data = self._inbox_data()
            tokens = data["unread_mids"].get(unread_key)
            if not isinstance(tokens, list) or not tokens:
                return
            kept = []
            removed = 0
            for token in tokens:
                token_text = str(token)
                token_mid = token_text.rsplit("|", 1)[-1] if "|" in token_text else ""
                matches = token_text == exact if exact else token_mid == str(mid)
                if matches:
                    removed += 1
                else:
                    kept.append(token)
            if not removed:
                return
            data["unread_mids"][unread_key] = kept
            data["unread"][unread_key] = max(
                0, int(data["unread"].get(unread_key, 0)) - removed)
            self.inbox_store.save()

    def unread_count(self, user: str, branch: str) -> int:
        key = self._inbox_key(user)
        unread_key = f"{key}|{str(branch or '').lower()}"
        with self._lock:
            return int(self._inbox_data()["unread"].get(unread_key, 0))

    def _allow_send(self, user: str) -> bool:
        """Не больше 30 новых сообщений за 10 секунд от одного пользователя."""
        with self._lock:
            now = time.time()
            key = self._key(user)
            events = self._send_events.setdefault(key, [])
            cutoff = now - 10.0
            events[:] = [stamp for stamp in events if stamp >= cutoff]
            if len(events) >= 30:
                return False
            events.append(now)
            return True

    def _allow_upload(self, user: str) -> bool:
        """Не больше 10 загрузок за 10 секунд от одного пользователя."""
        with self._lock:
            now = time.time()
            key = self._key(user)
            events = self._upload_events.setdefault(key, [])
            cutoff = now - 10.0
            events[:] = [stamp for stamp in events if stamp >= cutoff]
            if len(events) >= 10:
                return False
            events.append(now)
            return True

    def send(self, sender: Dict[str, Any], message2: str,
             text: str, mid: Optional[str] = None,
             attachment: Optional[Dict[str, Any]] = None,
             voice: Optional[Dict[str, Any]] = None) -> Tuple[bool, Dict[str, Any]]:
        kind, name = self.parse_target(message2)
        if kind not in ("group", "user") or not name:
            return False, {"error": "bad_target", "detail": "message2 должен быть user/<ник> или group/<имя>"}
        text = str(text or "")
        if not text.strip():
            return False, {"error": "empty_message", "detail": "текст сообщения пуст"}
        if len(text) > 8000:
            return False, {"error": "message_too_long", "detail": "максимум 8000 символов"}
        mid = str(mid).strip() if mid not in (None, "") else uuid.uuid4().hex
        if len(mid) > 128 or not re.fullmatch(r"[A-Za-z0-9._:-]+", mid):
            return False, {"error": "invalid_mid", "detail": "некорректный идентификатор сообщения"}

        envelope = {
            "user": sender["user"],
            "id": sender["id"],
            "password": MASKED,
            "message2": f"{kind}/{name}",
            "message": text,
            "time": now_iso(),
        }
        if mid:
            envelope["mid"] = str(mid)
        attachment_info: Optional[Dict[str, Any]] = None
        attachment_id = ""
        if attachment and isinstance(attachment, dict) and attachment.get("id"):
            attachment_id = str(attachment.get("id"))
            stored_file = self.files.get(attachment_id)
            if not stored_file:
                return False, {"error": "invalid_file", "detail": "вложение не найдено"}
            if self._key(str(stored_file.get("owner", ""))) != self._key(str(sender["user"])):
                return False, {"error": "invalid_file", "detail": "вложение принадлежит другому пользователю"}
            stored_target = str(stored_file.get("target", "")).lower()
            expected_target = self.file_target(sender, envelope["message2"]).lower()
            legacy_direct = kind == "user" and stored_target == envelope["message2"].lower()
            if stored_target != expected_target and not legacy_direct:
                return False, {"error": "invalid_file", "detail": "вложение загружено для другого чата"}
            attachment_info = {
                "id": attachment_id,
                "name": str(stored_file.get("name", "файл")),
                "size": int(stored_file.get("size") or 0),
                "type": str(stored_file.get("type") or ""),
                "image": bool(stored_file.get("image")),
            }
            envelope["file"] = dict(attachment_info)
        if voice and isinstance(voice, dict):
            try:
                duration = max(0, min(int(voice.get("duration") or 0), 3600))
            except (TypeError, ValueError):
                duration = 0
            mime = str(voice.get("mime") or "")[:100]
            envelope["voice"] = {"duration": duration, "mime": mime}

        with self._lock:
            if kind == "group":
                group = self.find_group(name)
                if not group:
                    return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
                if self._key(sender["user"]) not in [self._key(m) for m in group.get("members", [])]:
                    return False, {"error": "not_member", "detail": "вы не состоите в этой группе"}
                # Повтор той же отправки (mid) не сохраняем дважды.
                existing = self._find_mid(group.get("messages", []), str(mid), sender)
                if existing:
                    return True, {"ok": True, "duplicate": True,
                                  "delivered_to": group.get("members", []),
                                  "message2": existing.get("message2", envelope["message2"]),
                                  "message": dict(existing)}
                if not self._allow_send(sender["user"]):
                    return False, {"error": "rate_limited",
                                   "detail": "слишком много сообщений, подождите несколько секунд"}
                group.setdefault("messages", []).append(envelope)
                self.groups.save()
                if attachment_id:
                    self.files.mark_attached(attachment_id)
                self.archive.append("group", name, envelope)
                for member in group.get("members", []):
                    # Отправитель видит своё сообщение сразу — не считаем его
                    # непрочитанным (иначе в веб-клиенте всплывал бы badge).
                    is_sender = self._key(member) == self._key(sender["user"])
                    self.deliver(member, envelope, unread=not is_sender)
                return True, {"ok": True, "delivered_to": group.get("members", []),
                              "message2": envelope["message2"], "message": envelope}

            recipient = self.find_user(name)
            if not recipient:
                return False, {"error": "user_not_found", "detail": f"пользователь {name} не найден"}
            envelope["recipient"] = recipient["user"]
            envelope["participants"] = sorted(
                [sender["user"], recipient["user"]], key=self._key
            )
            key = "|".join(sorted([self._key(sender["user"]), self._key(recipient["user"])]))
            bucket = self.messages.data.setdefault("direct", {})
            items = bucket.setdefault(key, [])
            existing = self._find_mid(items, str(mid), sender)
            if existing:
                return True, {"ok": True, "duplicate": True,
                              "delivered_to": recipient["user"],
                              "message2": existing.get("message2", envelope["message2"]),
                              "message": dict(existing)}
            if not self._allow_send(sender["user"]):
                return False, {"error": "rate_limited",
                               "detail": "слишком много сообщений, подождите несколько секунд"}
            items.append(envelope)
            self.messages.save()
            if attachment_id:
                self.files.mark_attached(attachment_id)
            self.archive.append("user", name, envelope)
            self.deliver(recipient["user"], envelope)
            self.deliver(sender["user"], envelope, unread=False)  # эхо, не непрочитанное
            return True, {"ok": True, "delivered_to": recipient["user"],
                          "message2": envelope["message2"], "message": envelope}

    @staticmethod
    def _find_mid(items: List[Dict[str, Any]], mid: str,
                  user: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """Возвращает уже сохранённое сообщение с таким id отправки.

        Ключ идемпотентности включает автора: одинаковый mid от разных людей
        не должен поглощать сообщение второго отправителя.
        """
        for item in items:
            if str(item.get("mid", "")) != str(mid):
                continue
            if user is not None and str(item.get("user", "")).lower() != str(user.get("user", "")).lower():
                continue
            return item
        return None

    def _target_items(self, user: Dict[str, Any], target: str
                      ) -> Tuple[Optional[List[Dict[str, Any]]], str, str]:
        """Возвращает список сообщений чата и вид контейнера."""
        kind, name = self.parse_target(target)
        if kind not in ("group", "user") or not name:
            return None, "", "bad_target"
        if kind == "group":
            group = self.find_group(name)
            if not group:
                return None, "group", "group_not_found"
            members = [self._key(m) for m in group.get("members", [])]
            if self._key(user["user"]) not in members:
                return None, "group", "not_member"
            return group.setdefault("messages", []), "group", ""
        other = self.find_user(name)
        if not other:
            return None, "direct", "user_not_found"
        key = "|".join(sorted([self._key(user["user"]), self._key(other["user"])]))
        items = self.messages.data.setdefault("direct", {}).setdefault(key, [])
        return items, "direct", ""

    def _find_message(self, user: Dict[str, Any], target: str,
                      mid: str) -> Tuple[Optional[List[Dict[str, Any]]], Optional[int], str]:
        """Находит контейнер сообщений и индекс по mid.

        Разные авторы могут использовать одинаковый mid. Сначала ищем
        сообщение текущего автора; чужое сообщение с тем же mid даёт
        ``not_author``, а не позволяет случайно отредактировать соседа.
        """
        if not mid:
            return None, None, "not_found"
        items, container, error = self._target_items(user, target)
        if items is None:
            return None, None, error
        other_match = None
        for index, item in enumerate(items):
            if str(item.get("mid", "")) != str(mid):
                continue
            if self._key(item.get("user", "")) == self._key(user["user"]):
                return items, index, container
            if other_match is None:
                other_match = index
        if other_match is not None:
            return items, other_match, "not_author"
        return None, None, "not_found"

    def message_edit(self, user: Dict[str, Any], target: str,
                     mid: str, text: str) -> Tuple[bool, Dict[str, Any]]:
        """Изменяет сообщение; редактировать может только его автор."""
        text = str(text or "").strip()
        if not text:
            return False, {"error": "empty_message", "detail": "текст сообщения пуст"}
        if len(text) > 8000:
            return False, {"error": "message_too_long", "detail": "максимум 8000 символов"}
        with self._lock:
            items, index, container = self._find_message(user, target, mid)
            if items is None or index is None:
                return False, {"error": container, "detail": "сообщение не найдено"}
            message = items[index]
            if self._key(message.get("user", "")) != self._key(user["user"]):
                return False, {"error": "not_author", "detail": "редактировать можно только своё сообщение"}
            message["message"] = text
            message["edited"] = now_iso()
            if container == "group":
                self.groups.save()
                group = self.find_group(self.parse_target(target)[1])
                recipients = list(group.get("members", [])) if group else []
            else:
                self.messages.save()
                kind, name = self.parse_target(target)
                other = self.find_user(name)
                recipients = [other["user"]] if other else []
            self.archive.sync()
            if container != "group":
                recipients.append(user["user"])
            for recipient in recipients:
                self.deliver(recipient, dict(message), unread=False)
            return True, {"ok": True, "message": dict(message)}

    def message_delete(self, user: Dict[str, Any], target: str,
                       mid: str, author: str = "") -> Tuple[bool, Dict[str, Any]]:
        """Удаляет сообщение у всех; удалять может только его автор.

        Необязательный ``author`` уточняет сообщение, если одинаковый mid
        используют несколько участников группы.
        """
        with self._lock:
            items, index, container = self._find_message(user, target, mid)
            if items is None or index is None:
                return False, {"error": container, "detail": "сообщение не найдено"}
            message = dict(items[index])
            if author and self._key(message.get("user", "")) != self._key(author):
                candidates = [item for item in items
                              if str(item.get("mid", "")) == str(mid)
                              and self._key(item.get("user", "")) == self._key(author)]
                if not candidates:
                    return False, {"error": "not_found", "detail": "сообщение не найдено"}
                message = dict(candidates[0])
            if self._key(message.get("user", "")) != self._key(user["user"]):
                return False, {"error": "not_author", "detail": "удалить у всех можно только своё сообщение"}
            self._delete_message_files([message])
            items.pop(index)
            if container == "group":
                self.groups.save()
                group = self.find_group(self.parse_target(target)[1])
                recipients = list(group.get("members", [])) if group else []
            else:
                self.messages.save()
                kind, name = self.parse_target(target)
                other = self.find_user(name)
                recipients = [other["user"]] if other else []
            self.archive.sync()
            if container != "group":
                recipients.append(user["user"])
            tombstone = {
                "user": message.get("user"),
                "message2": message.get("message2"),
                "mid": message.get("mid"),
                "deleted": True,
                "time": now_iso(),
            }
            for recipient in recipients:
                branch = self.branch_for(recipient, message).lower()
                self._remove_unread_mid(recipient, branch, str(mid),
                                        str(message.get("user", "")))
                self.deliver(recipient, tombstone, unread=False)
            return True, {"ok": True, "deleted": True, "mid": str(mid)}

    # -------------------------------------------------------------- history
    def history(self, user: str, target: str, limit: int = 100) -> Dict[str, Any]:
        kind, name = self.parse_target(target)
        limit = max(1, min(int(limit or 100), 1000))
        with self._lock:
            if kind == "group":
                group = self.find_group(name)
                if not group:
                    return {"error": "group_not_found"}
                members = [self._key(member) for member in group.get("members", [])]
                if self._key(user) not in members:
                    return {"error": "not_member", "detail": "вы не состоите в этой группе"}
                items = list(group.get("messages", []))
            elif kind == "user":
                other = self.find_user(name)
                if not other:
                    return {"error": "user_not_found"}
                key = "|".join(sorted([self._key(user), self._key(other["user"])]))
                items = list(self.messages.data.get("direct", {}).get(key, []))
            else:
                return {"error": "bad_target"}
        hidden = self._hidden_mids(user, f"{kind}/{name}")
        hidden_identities = self._hidden_identities(user, f"{kind}/{name}")
        if hidden or hidden_identities:
            items = [
                item for item in items
                if str(item.get("mid", "")) not in hidden
                and self._message_identity(item) not in hidden_identities
            ]
        # Персональная очистка хранит автор+mid; старые записи с одним mid
        # уже учтены в hidden.
        # Чтение истории означает, что сообщения в этом чате прочитаны.
        self.mark_read(user, f"{kind}/{name}")
        return {"ok": True, "message2": f"{kind}/{name}", "messages": items[-limit:]}

    # --------------------------------------------------------------- groups
    def group_create(self, owner: Dict[str, Any], name: str) -> Tuple[bool, Dict[str, Any]]:
        name = (name or "").strip()
        if not USER_RE.match(name):
            return False, {"error": "invalid_group", "detail": "имя группы: 2-32 символа, латиница/цифры/._-"}
        with self._lock:
            if self.find_group(name):
                return False, {"error": "group_exists", "detail": f"группа {name} уже есть"}
            group = {
                "id": self.next_group_id(),
                "name": name,
                "owner": owner["user"],
                "members": [owner["user"]],
                "created": now_iso(),
                "messages": [],
            }
            self.groups.data.setdefault("groups", []).append(group)
            self.groups.save()
        return True, {"ok": True, "group": group}

    def group_join(self, user: Dict[str, Any], name: str) -> Tuple[bool, Dict[str, Any]]:
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            members = group.setdefault("members", [])
            if self._key(user["user"]) not in [self._key(m) for m in members]:
                members.append(user["user"])
                self.groups.save()
        return True, {"ok": True, "group": group}

    def group_leave(self, user: Dict[str, Any], name: str) -> Tuple[bool, Dict[str, Any]]:
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found"}
            if self._key(group.get("owner", "")) == self._key(user["user"]):
                return False, {"error": "owner_cannot_leave",
                               "detail": "создатель должен удалить группу или передать права"}
            members = [m for m in group.get("members", []) if self._key(m) != self._key(user["user"])]
            group["members"] = members
            self.groups.save()
            self.mark_read(user["user"], f"group/{group.get('name', name)}")
        return True, {"ok": True, "group": group}

    def group_rename(self, owner: Dict[str, Any], old_name: str, new_name: str) -> Tuple[bool, Dict[str, Any]]:
        new_name = (new_name or "").strip()
        if not USER_RE.match(new_name):
            return False, {"error": "invalid_group", "detail": "имя группы: 2-32 символа, латиница/цифры/._-"}
        with self._lock:
            group = self.find_group(old_name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {old_name} не существует"}
            if self._key(group.get("owner", "")) != self._key(owner["user"]):
                return False, {"error": "not_owner", "detail": "только создатель может переименовать группу"}
            if self.find_group(new_name):
                return False, {"error": "group_exists", "detail": f"группа {new_name} уже есть"}
            previous_name = str(group.get("name", old_name))
            group["name"] = new_name
            for message in group.get("messages", []):
                message["message2"] = f"group/{new_name}"
            self.files.retarget_prefix(f"group/{self._key(previous_name)}",
                                       f"group/{self._key(new_name)}")
            avatar = group.get("avatar")
            if isinstance(avatar, dict) and avatar.get("id"):
                self.files.retarget(str(avatar["id"]), f"avatar/group/{new_name}")

            # Переносим непрочитанные и уже лежащие в журнале события: после
            # переименования старые ветки больше не должны существовать.
            data = self._inbox_data()
            old_branch = f"group/{previous_name}".lower()
            new_branch = f"group/{new_name}".lower()
            for user_key, counter in list(data["unread"].items()):
                prefix, _, branch = user_key.partition("|")
                if branch == old_branch:
                    data["unread"][f"{prefix}|{new_branch}"] = counter
                    data["unread"].pop(user_key, None)
            for user_key, mids in list(data["unread_mids"].items()):
                prefix, _, branch = user_key.partition("|")
                if branch == old_branch:
                    data["unread_mids"][f"{prefix}|{new_branch}"] = mids
                    data["unread_mids"].pop(user_key, None)
            for user_key, events in data["events"].items():
                if not isinstance(events, list):
                    continue
                for event in events:
                    if str(event.get("branch", "")).lower() != old_branch:
                        continue
                    event["branch"] = new_branch
                    envelope = event.get("envelope")
                    if isinstance(envelope, dict) and str(envelope.get("message2", "")).lower() == old_branch:
                        envelope["message2"] = f"group/{new_name}"
            self.inbox_store.save()

            self.groups.save()
            self.archive.sync()
            event = {
                "user": owner["user"],
                "message2": f"group/{new_name}",
                "time": now_iso(),
                "event": "group_renamed",
                "old_name": previous_name,
                "new_name": new_name,
            }
            for member in group.get("members", []):
                self.deliver(member, dict(event), unread=False)
        return True, {"ok": True, "group": group}

    def group_add_member(self, owner: Dict[str, Any], name: str, peer: str) -> Tuple[bool, Dict[str, Any]]:
        peer = (peer or "").strip()
        if not USER_RE.match(peer):
            return False, {"error": "invalid_user", "detail": "ник: 2-32 символа, латиница/цифры/._-"}
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            if self._key(group.get("owner", "")) != self._key(owner["user"]):
                return False, {"error": "not_owner", "detail": "только создатель может добавлять участников"}
            # Проверяем существование пользователя
            user_rec = self.find_user(peer)
            if not user_rec:
                return False, {"error": "user_not_found", "detail": f"пользователь {peer} не найден"}
            members = group.setdefault("members", [])
            if self._key(peer) not in [self._key(m) for m in members]:
                members.append(user_rec["user"])
                self.groups.save()
        return True, {"ok": True, "group": group}

    def group_remove_member(self, owner: Dict[str, Any], name: str, peer: str) -> Tuple[bool, Dict[str, Any]]:
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            if self._key(group.get("owner", "")) != self._key(owner["user"]):
                return False, {"error": "not_owner", "detail": "только создатель может удалять участников"}
            if self._key(peer) == self._key(group["owner"]):
                return False, {"error": "cannot_remove_owner", "detail": "нельзя удалить создателя"}
            members = [m for m in group.get("members", []) if self._key(m) != self._key(peer)]
            group["members"] = members
            self.groups.save()
            self.mark_read(peer, f"group/{group.get('name', name)}")
        return True, {"ok": True, "group": group}

    def group_delete(self, owner: Dict[str, Any], name: str) -> Tuple[bool, Dict[str, Any]]:
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            if self._key(group.get("owner", "")) != self._key(owner["user"]):
                return False, {"error": "not_owner", "detail": "только создатель может удалить группу"}
            self._delete_message_files(list(group.get("messages", [])))
            for member in group.get("members", []):
                self.mark_read(member, f"group/{group.get('name', name)}")
            groups = self.groups.data.get("groups", [])
            self.groups.data["groups"] = [g for g in groups if self._key(g["name"]) != self._key(name)]
            self.groups.save()
            avatar = group.get("avatar")
            if isinstance(avatar, dict) and avatar.get("id"):
                self.files.delete(str(avatar["id"]))
            self.archive.sync()
        return True, {"ok": True}

    def group_set_avatar(self, owner: Dict[str, Any], name: str,
                         file_info: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
        """Сохраняет новый аватар группы; менять его может создатель."""
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            if self._key(group.get("owner", "")) != self._key(owner["user"]):
                return False, {"error": "not_owner", "detail": "только создатель может менять аватар"}
            old = group.get("avatar")
            avatar = {
                "id": str(file_info.get("id")),
                "name": str(file_info.get("name", "avatar")),
                "size": int(file_info.get("size") or 0),
                "type": str(file_info.get("type") or "image/png"),
                "image": True,
            }
            group["avatar"] = avatar
            self.groups.save()
            if isinstance(old, dict) and old.get("id") and str(old.get("id")) != avatar["id"]:
                self.files.delete(str(old.get("id")))
        return True, {"ok": True, "avatar": avatar}

    def _delete_message_files(self, messages: List[Dict[str, Any]]) -> None:
        """Удаляет вложения, которые больше нигде не используются."""
        for message in messages:
            file_info = message.get("file") if isinstance(message, dict) else None
            if isinstance(file_info, dict) and file_info.get("id"):
                self.files.delete(str(file_info.get("id")))

    def group_clear_history(self, user: Dict[str, Any], name: str) -> Tuple[bool, Dict[str, Any]]:
        """Очищает историю сообщений группы (создатель или системная группа)."""
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            is_owner = self._key(group.get("owner", "")) == self._key(user["user"])
            # Очистить историю группы может только её создатель.
            if not is_owner:
                return False, {"error": "not_owner", "detail": "только создатель может очистить историю"}
            self._delete_message_files(list(group.get("messages", [])))
            group["messages"] = []
            self.groups.save()
            self.archive.sync()
            for member in group.get("members", []):
                self.mark_read(member, f"group/{group.get('name', name)}")
            event = {
                "user": user["user"],
                "message2": f"group/{group.get('name', name)}",
                "time": now_iso(),
                "event": "history_cleared",
            }
            for member in group.get("members", []):
                self.deliver(member, dict(event), unread=False)
        return True, {"ok": True}

    def _user_hidden(self, user: str) -> Dict[str, Any]:
        """Персональные скрытые сообщения — не видны собеседнику."""
        root = self.messages.data
        hidden = root.setdefault("hidden", {})
        if not isinstance(hidden, dict):
            hidden = {}
            root["hidden"] = hidden
        key = self._inbox_key(user)
        entry = hidden.get(key)
        if not isinstance(entry, dict):
            entry = {"mids": [], "direct": {}}
            hidden[key] = entry
        if not isinstance(entry.get("mids"), list):
            entry["mids"] = []
        if not isinstance(entry.get("direct"), dict):
            entry["direct"] = {}
        if not isinstance(entry.get("targets"), dict):
            entry["targets"] = {}
        return entry

    def _hidden_mids(self, user: str, target: str) -> set:
        """Возвращает старые глобальные записи скрытых mid.

        Новые записи имеют вид ``автор|mid`` и обрабатываются через
        :meth:`_hidden_identities`.
        """
        hidden = self._user_hidden(user)
        result = {str(mid) for mid in hidden.get("mids", [])
                  if "|" not in str(mid)}
        kind, name = self.parse_target(target)
        if kind == "user" and name:
            direct = hidden.get("direct", {})
            for key, mids in direct.items():
                if self._key(key) == self._key(name) and isinstance(mids, list):
                    result.update(str(mid) for mid in mids if "|" not in str(mid))
        targets = hidden.get("targets", {})
        for key, mids in targets.items():
            if self._key(key) == self._key(target) and isinstance(mids, list):
                result.update(str(mid) for mid in mids if "|" not in str(mid))
        return result

    @staticmethod
    def _message_identity(item: Dict[str, Any]) -> str:
        """Составной ключ сообщения: разные авторы могут иметь один mid."""
        mid = str(item.get("mid", ""))
        if not mid:
            return ""
        return f"{str(item.get('user', '')).lower()}|{mid}"

    def _hidden_identities(self, user: str, target: str) -> set:
        """Возвращает пары ``автор|mid``, скрытые у пользователя.

        Старые записи содержат только mid. Их нельзя однозначно связать с
        автором, поэтому они остаются глобальными для совместимости.
        """
        hidden = self._user_hidden(user)
        identities = set()
        kind, name = self.parse_target(target)
        values: List[str] = []
        if kind == "user" and name:
            direct = hidden.get("direct", {})
            for key, mids in direct.items():
                if self._key(key) == self._key(name) and isinstance(mids, list):
                    values.extend(str(mid) for mid in mids)
        targets = hidden.get("targets", {})
        for key, mids in targets.items():
            if self._key(key) == self._key(target) and isinstance(mids, list):
                values.extend(str(mid) for mid in mids)
        for value in values:
            if "|" in value:
                identities.add(value.lower())
        return identities

    def hide_message(self, user: Dict[str, Any], target: str, mid: str,
                     author: str = "") -> Tuple[bool, Dict[str, Any]]:
        """Удаляет сообщение только у текущего пользователя и только в этом чате.

        Если указать ``author``, скрывается только сообщение этого автора с
        заданным mid. Без автора сохраняется старое поведение: скрывается
        весь mid в этом чате.
        """
        mid = str(mid or "")
        kind, name = self.parse_target(target)
        if not mid or not name or kind not in ("group", "user"):
            return False, {"error": "bad_target", "detail": "нужен корректный target и mid"}
        with self._lock:
            items, _, error = self._target_items(user, target)
            if items is None:
                return False, {"error": error, "detail": "сообщение не найдено"}
            matches = [item for item in items if str(item.get("mid", "")) == mid]
            if author:
                matches = [item for item in matches
                            if self._key(item.get("user", "")) == self._key(author)]
            if not matches:
                return False, {"error": "not_found", "detail": "сообщение не найдено"}
            hidden = self._user_hidden(user["user"])
            target_key = f"{kind}/{name}".lower()
            mids = hidden["targets"].setdefault(target_key, [])
            if not isinstance(mids, list):
                mids = []
                hidden["targets"][target_key] = mids
            for item in matches:
                identity = self._message_identity(item)
                if identity and identity not in mids:
                    mids.append(identity)
                elif not identity and mid not in mids:
                    mids.append(mid)
            self.messages.save()
            for item in matches:
                self._remove_unread_mid(
                    user["user"], target_key, mid,
                    str(item.get("user", "")) if author else "")
        return True, {"ok": True, "hidden": mid}

    def direct_clear_history(self, user: Dict[str, Any], peer: str) -> Tuple[bool, Dict[str, Any]]:
        """Скрывает личную историю только у текущего пользователя."""
        other = self.find_user(peer)
        if not other:
            return False, {"error": "user_not_found", "detail": f"пользователь {peer} не найден"}
        key = "|".join(sorted([self._key(user["user"]), self._key(other["user"])]))
        with self._lock:
            hidden = self._user_hidden(user["user"])
            visible = hidden["direct"].setdefault(self._key(other["user"]), [])
            if not isinstance(visible, list):
                visible = []
                hidden["direct"][self._key(other["user"])] = visible
            for item in self.messages.data.get("direct", {}).get(key, []):
                mid = str(item.get("mid", ""))
                identity = self._message_identity(item)
                if identity and identity not in hidden["mids"] and identity not in visible:
                    visible.append(identity)
                elif mid and not identity and mid not in hidden["mids"] and mid not in visible:
                    visible.append(mid)
            self.messages.save()
            self.mark_read(user["user"], f"user/{other['user']}")
        return True, {"ok": True}

    def group_list(self, user: Dict[str, Any]) -> Dict[str, Any]:
        mine = []
        with self._lock:
            for group in self.groups.data.get("groups", []):
                members = [self._key(m) for m in group.get("members", [])]
                if self._key(user["user"]) in members:
                    mine.append({
                        "id": group.get("id"),
                        "name": group.get("name"),
                        "owner": group.get("owner"),
                        "members": group.get("members", []),
                        "messages_count": len(group.get("messages", [])),
                        "avatar": group.get("avatar"),
                        "created": group.get("created"),
                    })
        return {"ok": True, "groups": mine}

    # -------------------------------------------------------------- contacts
    def user_list(self) -> Dict[str, Any]:
        """Список всех зарегистрированных — для вкладки «Контакты»."""
        people = []
        with self._lock:
            for record in self.users.data.get("users", []):
                people.append({
                    "id": record.get("id"),
                    "user": record.get("user"),
                    "created": record.get("created"),
                })
        return {"ok": True, "users": people}

    @staticmethod
    def _preview(item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Короткая сводка последнего сообщения для списка диалогов."""
        if not item:
            return None
        return {
            "user": item.get("user"),
            "text": str(item.get("message", ""))[:160],
            "time": item.get("time"),
        }

    def dialogs(self, user: Dict[str, Any]) -> Dict[str, Any]:
        """Всё, что нужно веб-клиенту для боковой панели — одним запросом."""
        me = user["user"]
        me_key = self._key(me)
        with self._lock:
            groups = []
            for group in self.groups.data.get("groups", []):
                members = [self._key(m) for m in group.get("members", [])]
                if me_key not in members:
                    continue
                items = group.get("messages", [])
                groups.append({
                    "id": group.get("id"),
                    "name": group.get("name"),
                    "owner": group.get("owner"),
                    "members": group.get("members", []),
                    "messages_count": len(items),
                    "avatar": group.get("avatar"),
                    "last": self._preview(items[-1] if items else None),
                    "unread": self.unread_count(me, f"group/{group.get('name')}"),
                })

            # Личные переписки: ключ бака "ник1|ник2" (в любом порядке).
            # Собеседника берём из ключа, а не из отправителя: иначе переписка,
            # где все сообщения отправил я, осталась бы незамеченной.
            direct = []
            for bucket_key, bucket in self.messages.data.get("direct", {}).items():
                names = [part for part in str(bucket_key).split("|") if part]
                # Показываем только переписки, в которых участвует текущий
                # пользователь. Иначе видны последние сообщения чужих чатов.
                if me_key not in [self._key(name) for name in names]:
                    continue
                peer_key = next((n for n in names if self._key(n) != me_key), None)
                if not peer_key:
                    continue
                peer = self.find_user(peer_key)
                peer_name = peer["user"] if peer else peer_key
                hidden = self._hidden_mids(me, f"user/{peer_name}")
                hidden_identities = self._hidden_identities(me, f"user/{peer_name}")
                items = [
                    item for item in bucket
                    if str(item.get("mid", "")) not in hidden
                    and self._message_identity(item) not in hidden_identities
                ]
                if not items:
                    # Пустой или полностью скрытый чат не показываем.
                    continue
                direct.append({
                    "peer": peer_name,
                    "peer_id": (peer or {}).get("id"),
                    "last": self._preview(items[-1]),
                    "unread": self.unread_count(me, f"user/{peer_name}"),
                })

        return {
            "ok": True,
            "me": {"id": user.get("id"), "user": me},
            "groups": groups,
            "direct": direct,
            "users": self.user_list().get("users", []),
        }

    # ------------------------------------------------------- default group
    def ensure_default_group(self, name: str = DEFAULT_GROUP) -> None:
        """Гарантирует существование общей группы (создаётся один раз)."""
        with self._lock:
            if self.find_group(name):
                return
            group = {
                "id": self.next_group_id(),
                "name": name,
                "owner": "system",
                "members": [],
                "created": now_iso(),
                "messages": [],
            }
            self.groups.data.setdefault("groups", []).append(group)
            self.groups.save()
            print(f"[groups] создана общая группа '{name}'")


# ===========================================================================
#  HTTP-обработчик
# ===========================================================================
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MeowMess/1.0"
    app: App = None  # type: ignore[assignment]
    quiet: bool = False

    # ------------------------------------------------------------ plumbing
    def log_message(self, fmt: str, *args) -> None:
        if not self.quiet:
            print(f"[http] {self.address_string()} {fmt % args}")

    def _discard_body(self, length: int) -> None:
        """Читает body без хранения, чтобы не портить keep-alive соединение."""
        remaining = max(0, int(length))
        discard_limit = min(remaining, MAX_DISCARD_BODY)
        discarded = 0
        while discarded < discard_limit:
            chunk = self.rfile.read(min(65536, discard_limit - discarded))
            if not chunk:
                break
            discarded += len(chunk)
        if discarded < discard_limit or remaining > MAX_DISCARD_BODY:
            # Очень большой body уже нельзя безопасно дочитать: закрываем
            # соединение, иначе его хвост будет разобран как новый запрос.
            self.close_connection = True

    def _read_body(self) -> Tuple[Dict[str, Any], str]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None or str(raw_length).strip() == "":
            return {}, ""
        try:
            length = int(str(raw_length))
        except (TypeError, ValueError):
            self.close_connection = True
            return {}, "bad_length"
        if length < 0:
            self.close_connection = True
            return {}, "bad_length"
        if length == 0:
            return {}, ""
        if length > MAX_JSON_BODY:
            self._discard_body(length)
            return {}, "too_large"
        raw = self.rfile.read(length)
        if len(raw) != length:
            self.close_connection = True
            return {}, "bad_length"
        if not raw:
            return {}, ""
        try:
            data = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}, "invalid_json"
        if not isinstance(data, dict):
            return {}, "invalid_json"
        return data, ""

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # localtunnel показывает interstitial-страницу; этот заголовок её отключает.
        self.send_header("bypass-tunnel-reminder", "true")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "Content-Type, Authorization, bypass-tunnel-reminder, "
                         "serveo-skip-browser-warning, X-Pinggy-No-Screen")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                pass

    def _send_bytes(self, data: bytes, content_type: str,
                    filename: str = "", status: int = 200,
                    inline: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        # Вложения загружаются клиентом через fetch с blob-URL. Это нужно
        # для публичного localtunnel: обычный <img src> не может добавить
        # служебный bypass-заголовок и получает защитную HTML-страницу.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
        self.send_header("bypass-tunnel-reminder", "true")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        if filename:
            ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_"
                                 for c in str(filename)).strip(" .") or "file"
            encoded = quote(str(filename))
            disposition = "inline" if inline else "attachment"
            self.send_header("Content-Disposition",
                             f'{disposition}; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}')
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                pass

    def _send_html(self, markup: str, status: int = 200) -> None:
        body = markup.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("bypass-tunnel-reminder", "true")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                pass

    def finish(self) -> None:
        try:
            super().finish()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass

    def _bearer(self) -> Optional[str]:
        header = self.headers.get("Authorization") or ""
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        return None

    def _creds(self, body: Dict[str, Any], query: Dict[str, list]) -> Tuple[str, str, Optional[str]]:
        user = body.get("user") or (query.get("user") or [""])[0]
        password = body.get("password")
        if password is None:
            password = (query.get("password") or [""])[0]
        return str(user or ""), str(password or ""), self._bearer()

    @staticmethod
    def _error_status(error: str) -> int:
        return {
            "rate_limited": 429,
            "too_large": 413,
            "bad_size": 413,
            "not_found": 404,
            "user_not_found": 404,
            "group_not_found": 404,
            "file_not_found": 404,
            "not_member": 403,
            "not_a_member": 403,
            "not_owner": 403,
            "not_author": 403,
            "owner_cannot_leave": 403,
            "cannot_remove_owner": 403,
            "user_exists": 409,
            "group_exists": 409,
            "file_is_attached": 409,
        }.get(str(error or ""), 400)

    def _send_result(self, result: Dict[str, Any], success_status: int = 200) -> None:
        if result.get("ok"):
            self._send_json(result, success_status)
        else:
            self._send_json(result, self._error_status(str(result.get("error", ""))))

    # --------------------------------------------------------------- routes
    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_json({"ok": True})

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        if route == "/":
            return self._route_landing()
        if route == "/health":
            return self._send_json({"ok": True, "server": self.app.config.get("server_name"),
                                    "time": now_iso()})
        if route == "/api/info":
            return self._send_json({
                "ok": True,
                "server": self.app.config.get("server_name"),
                "version": "1.0",
                "protocol": "json-http",
                "users": len(self.app.users.data.get("users", [])),
                "groups": len(self.app.groups.data.get("groups", [])),
                "time": now_iso(),
            })
        if route == "/api/public":
            info = read_json_file(os.path.join(DATA_DIR, "server.json"), {}) or {}
            return self._send_json({"ok": True, "public": info})
        if route == "/api/update":
            metadata = self.app.updates.metadata()
            status = 200 if metadata.get("ok") else 404
            return self._send_json(metadata, status)
        if route == "/api/update/download":
            return self._route_update_download()
        if route == "/api/inbox":
            return self._route_inbox(query)
        if route == "/api/history":
            return self._route_history(query)
        if route == "/api/groups":
            return self._route_groups(query)
        if route == "/api/users":
            return self._route_users(query)
        if route == "/api/dialogs":
            return self._route_dialogs(query)
        if route == "/api/files":
            return self._route_files(query)
        if route == "/api/file":
            return self._route_file(query)
        return self._send_json({"ok": False, "error": "not_found", "detail": f"нет роута {route}"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        # multipart нельзя читать как JSON — обрабатываем до _read_body().
        if route == "/api/upload":
            return self._route_upload(parse_qs(parsed.query))
        if route == "/api/group/avatar":
            return self._route_group_avatar(parse_qs(parsed.query))
        body, body_error = self._read_body()
        if body_error == "too_large":
            return self._send_json({"ok": False, "error": "too_large",
                                    "detail": "тело запроса больше 2 МБ"}, 413)
        if body_error == "bad_length":
            return self._send_json({"ok": False, "error": "bad_request",
                                    "detail": "некорректный Content-Length"}, 400)
        if body_error == "invalid_json":
            return self._send_json({"ok": False, "error": "invalid_json",
                                    "detail": "ожидался JSON-объект"}, 400)

        if route == "/api/register":
            return self._route_register(body)
        if route == "/api/login":
            return self._route_login(body)
        if route == "/api/logout":
            return self._route_logout()
        if route == "/api/send":
            return self._route_send(body)
        if route == "/api/message/edit":
            return self._route_message(body, "edit")
        if route == "/api/message/delete":
            return self._route_message(body, "delete")
        if route == "/api/message/read":
            return self._route_mark_read(body)
        if route == "/api/message/hide":
            return self._route_hide_message(body)
        if route == "/api/group/create":
            return self._route_group(body, "create")
        if route == "/api/group/join":
            return self._route_group(body, "join")
        if route == "/api/group/leave":
            return self._route_group(body, "leave")
        if route == "/api/group/rename":
            return self._route_group(body, "rename")
        if route == "/api/group/member/add":
            return self._route_group(body, "member_add")
        if route == "/api/group/member/remove":
            return self._route_group(body, "member_remove")
        if route == "/api/group/delete":
            return self._route_group(body, "delete")
        if route == "/api/group/clear_history":
            return self._route_group(body, "clear_history")
        if route == "/api/group/direct_clear_history":
            return self._route_group(body, "direct_clear_history")
        if route == "/api/file/delete":
            return self._route_file_delete(body)
        return self._send_json({"ok": False, "error": "not_found", "detail": f"нет роута {route}"}, 404)

    # --------------------------------------------------------- route impls
    def _route_update_download(self) -> None:
        """Отдаёт проверенный EXE обновления без помещения в HTML."""
        path, metadata = self.app.updates.download()
        if not path:
            return self._send_json(metadata, 404)
        try:
            size = os.path.getsize(path)
            fh = open(path, "rb")
        except OSError as exc:
            return self._send_json({
                "ok": False,
                "error": "update_unavailable",
                "detail": f"не удалось открыть файл обновления: {exc}",
            }, 404)

        try:
            filename = str(metadata.get("file") or "MeowMess.exe")
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.microsoft.portable-executable")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition",
                             f'attachment; filename="{filename}"')
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
            self.send_header("bypass-tunnel-reminder", "true")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("ETag", '"' + str(metadata.get("sha256") or "") + '"')
            self.end_headers()
            if self.command != "HEAD":
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass
        finally:
            fh.close()

    def _route_landing(self) -> None:
        """Главная страница сервера вместо JSON-404."""
        public = read_json_file(os.path.join(DATA_DIR, "server.json"), {}) or {}
        uptime = int(time.time() - START_TIME)
        hours, rest = divmod(uptime, 3600)
        minutes, seconds = divmod(rest, 60)
        if hours:
            uptime_text = f"{hours}ч {minutes:02d}м {seconds:02d}с"
        elif minutes:
            uptime_text = f"{minutes}м {seconds:02d}с"
        else:
            uptime_text = f"{seconds}с"

        markup = render_landing({
            "name": self.app.config.get("server_name", "MeowMess"),
            "version": "1.1",
            "time": now_iso(),
            "uptime": uptime_text,
            "public_url": public.get("public_url") or "туннель не поднят",
            "provider": public.get("provider") or "нет",
            "public_ip": public.get("public_ip") or "не определён",
            "users": len(self.app.users.data.get("users", [])),
            "groups": len(self.app.groups.data.get("groups", [])),
        })
        self._send_html(markup)

    def _route_register(self, body: Dict[str, Any]) -> None:
        ip = self.client_address[0] if self.client_address else "unknown"
        user = str(body.get("user", "")).strip()
        password = str(body.get("password", ""))
        # Некорректные запросы не расходуют общую квоту: через туннель все
        # клиенты приходят с одного IP.
        if not USER_RE.match(user) or len(password) < 4:
            ok, result = self.app.register(user, password)
            return self._send_result(result)
        if not self.app.registration_allowed(ip, user):
            return self._send_json({"ok": False, "error": "rate_limited",
                                    "detail": "слишком много регистраций, попробуйте позже"}, 429)
        ok, result = self.app.register(user, password)
        self._send_result(result)

    def _route_login(self, body: Dict[str, Any]) -> None:
        user, password, _ = self._creds(body, {})
        ip = self.client_address[0] if self.client_address else "unknown"
        if self.app.auth_rate_limited(ip, user):
            return self._send_json({"ok": False, "error": "rate_limited",
                                    "detail": "слишком много неудачных попыток входа"}, 429)
        ok, record, err = self.app.check_auth(user, password)
        if not ok:
            self.app.record_auth_failure(ip, user)
            return self._send_json({"ok": False, "error": err}, 401)
        self.app.clear_auth_failures(ip, user)
        token = self.app.sessions.issue(record["user"])
        self._send_json({"ok": True, "user": record["user"], "id": record["id"],
                         "token": token, "expires_in": self.app.sessions.expires_in})

    def _route_logout(self) -> None:
        token = self._bearer()
        if not token or not self.app.sessions.revoke(token):
            return self._send_json({"ok": False, "error": "invalid_token",
                                    "detail": "токен отсутствует или уже отозван"}, 401)
        self._send_json({"ok": True})

    def _route_send(self, body: Dict[str, Any]) -> None:
        user, password, token = self._creds(body, {})
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)

        sent_id = body.get("id")
        if sent_id and str(sent_id) != str(record["id"]):
            return self._send_json({"ok": False, "error": "id_mismatch",
                                    "detail": f"твой id={record['id']}, в сообщении {sent_id}"}, 400)

        ok, result = self.app.send(record, str(body.get("message2", "")),
                                   str(body.get("message", "")),
                                   body.get("mid"), body.get("file"), body.get("voice"))
        self._send_result(result)

    def _route_message(self, body: Dict[str, Any], action: str) -> None:
        user, password, token = self._creds(body, {})
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        target = str(body.get("message2") or body.get("target") or "")
        mid = str(body.get("mid") or "")
        if action == "edit":
            ok, result = self.app.message_edit(record, target, mid,
                                               str(body.get("message") or ""))
        else:
            author = str(body.get("author") or body.get("message_author") or "")
            ok, result = self.app.message_delete(record, target, mid, author)
        self._send_result(result)

    def _route_mark_read(self, body: Dict[str, Any]) -> None:
        user, password, token = self._creds(body, {})
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        target = str(body.get("message2") or body.get("target") or "")
        kind, name = self.app.parse_target(target)
        if not name or kind not in ("group", "user"):
            return self._send_json({"ok": False, "error": "bad_target"}, 400)
        allowed, target_error = self.app.can_access_target(record, target)
        if not allowed:
            return self._send_json({"ok": False, "error": target_error},
                                   self._error_status(target_error))
        self.app.mark_read(record["user"], f"{kind}/{name}")
        return self._send_json({"ok": True})

    def _route_hide_message(self, body: Dict[str, Any]) -> None:
        user, password, token = self._creds(body, {})
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        target = str(body.get("message2") or body.get("target") or "")
        mid = str(body.get("mid") or "")
        author = str(body.get("author") or body.get("message_author") or "")
        ok, result = self.app.hide_message(record, target, mid, author)
        return self._send_result(result)

    def _route_inbox(self, query: Dict[str, list]) -> None:
        user = (query.get("user") or [""])[0]
        password = (query.get("password") or [""])[0]
        token = self._bearer()
        try:
            wait = float((query.get("wait") or ["0"])[0])
        except (TypeError, ValueError):
            return self._send_json({"ok": False, "error": "invalid_wait",
                                    "detail": "wait должен быть числом"}, 400)
        wait = max(0.0, min(wait, 60.0))
        # Необязательный фильтр: ?message2=group/general — только эта ветка.
        only = (query.get("message2") or [""])[0].strip().lower()
        raw_after = (query.get("after") or [""])[0]
        try:
            after = int(raw_after) if raw_after != "" else None
        except (TypeError, ValueError):
            return self._send_json({"ok": False, "error": "invalid_cursor",
                                    "detail": "after должен быть целым числом"}, 400)

        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)

        deadline = time.time() + wait
        events: List[Dict[str, Any]] = []
        while True:
            if after is None:
                # Старый клиент без курсора использует отдельные ack- позиции
                # веток. Явный after всегда означает курсорный режим — даже
                # вместе с фильтром одного чата.
                events, cursor = self.app.legacy_inbox(record["user"], only)
            else:
                after = max(0, after)
                current = self.app.inbox_cursor(record["user"])
                if after > current:
                    # База сервера была пересоздана — старый курсор больше не имеет
                    # смысла, начинаем с начала журнала.
                    after = 0
                events = self.app.inbox_after(record["user"], after, only)
                cursor = max([after] + [int(item.get("seq", 0)) for item in events])
            if events or wait <= 0 or time.time() >= deadline:
                break
            remaining = max(0.01, deadline - time.time())
            self.app._inbox_event.wait(timeout=min(remaining, 0.5))
            self.app._inbox_event.clear()

        # Доставка в inbox сама по себе не означает прочтение. Счётчик снимает
        # история чата или явный POST /api/message/read.

        messages = [dict(item.get("envelope") or {}) for item in events]
        self._send_json({"ok": True, "messages": messages, "count": len(messages),
                         "cursor": cursor})

    def _route_history(self, query: Dict[str, list]) -> None:
        user = (query.get("user") or [""])[0]
        password = (query.get("password") or [""])[0]
        token = self._bearer()
        target = (query.get("with") or query.get("message2") or [""])[0]
        try:
            limit = int((query.get("limit") or ["100"])[0])
        except (TypeError, ValueError):
            limit = 100

        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        if not target:
            return self._send_json({"ok": False, "error": "bad_target",
                                    "detail": "нужен параметр ?with=user/<ник> или group/<имя>"}, 400)
        result = self.app.history(record["user"], target, limit)
        self._send_result(result)

    def _route_groups(self, query: Dict[str, list]) -> None:
        user = (query.get("user") or [""])[0]
        password = (query.get("password") or [""])[0]
        token = self._bearer()
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        self._send_json(self.app.group_list(record))

    def _route_users(self, query: Dict[str, list]) -> None:
        user = (query.get("user") or [""])[0]
        password = (query.get("password") or [""])[0]
        token = self._bearer()
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        self._send_json(self.app.user_list())

    def _route_dialogs(self, query: Dict[str, list]) -> None:
        user = (query.get("user") or [""])[0]
        password = (query.get("password") or [""])[0]
        token = self._bearer()
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        self._send_json(self.app.dialogs(record))

    def _route_group(self, body: Dict[str, Any], action: str) -> None:
        user, password, token = self._creds(body, {})
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        name = str(body.get("group") or body.get("name") or body.get("message2", ""))
        if "/" in name:
            name = name.split("/", 1)[1]

        if action == "create":
            ok, result = self.app.group_create(record, name)
        elif action == "join":
            ok, result = self.app.group_join(record, name)
        elif action == "leave":
            ok, result = self.app.group_leave(record, name)
        elif action == "rename":
            new_name = str(body.get("name") or "")
            ok, result = self.app.group_rename(record, name, new_name)
        elif action == "member_add":
            peer = str(body.get("peer") or "")
            ok, result = self.app.group_add_member(record, name, peer)
        elif action == "member_remove":
            peer = str(body.get("peer") or "")
            ok, result = self.app.group_remove_member(record, name, peer)
        elif action == "delete":
            ok, result = self.app.group_delete(record, name)
        elif action == "clear_history":
            ok, result = self.app.group_clear_history(record, name)
        elif action == "direct_clear_history":
            peer = str(body.get("peer") or "")
            ok, result = self.app.direct_clear_history(record, peer)
        else:
            return self._send_json({"ok": False, "error": "unknown_action", "detail": action}, 400)
        self._send_result(result)


    # --------------------------------------------------------------- files
    def _route_file_delete(self, body: Dict[str, Any]) -> None:
        user, password, token = self._creds(body, {})
        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        file_id = str(body.get("id") or "")
        info = self.app.files.get(file_id)
        if not info:
            return self._send_json({"ok": False, "error": "file_not_found"}, 404)
        if str(info.get("owner", "")).lower() != self.app._key(record["user"]):
            return self._send_json({"ok": False, "error": "not_owner"}, 403)
        if not info.get("pending"):
            return self._send_json({"ok": False, "error": "file_is_attached",
                                    "detail": "отправленный файл удаляется только вместе с сообщением"}, 409)
        self.app.files.delete(file_id, record["user"])
        return self._send_json({"ok": True})

    def _auth_query(self, query: Dict[str, list]):
        user = (query.get("user") or [""])[0]
        password = (query.get("password") or [""])[0]
        return self.app.check_auth(user, password, self._bearer())

    def _read_multipart_body(self, max_size: int) -> Tuple[bytes, str]:
        """Читает multipart-body с лимитом и не оставляет хвост в канале."""
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(str(raw_length or "0"))
        except (TypeError, ValueError):
            self.close_connection = True
            return b"", "bad_length"
        if length <= 0:
            return b"", "bad_size"
        if length > max_size:
            self._discard_body(length)
            return b"", "too_large"
        raw = self.rfile.read(length)
        if len(raw) != length:
            self.close_connection = True
            return b"", "bad_length"
        return raw, ""

    def _route_upload(self, query: Dict[str, list]) -> None:
        """POST multipart/form-data: поле file + ?user=&message2=."""
        ok, record, err = self._auth_query(query)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        target = (query.get("message2") or [""])[0].strip()
        if not target:
            return self._send_json({"ok": False, "error": "bad_target",
                                    "detail": "нужен параметр message2"}, 400)
        allowed, target_error = self.app.can_access_target(record, target)
        if not allowed:
            return self._send_json({"ok": False, "error": target_error,
                                    "detail": "нет доступа к этому чату"}, 403)
        self.app.files.gc_pending()
        if not self.app._allow_upload(record["user"]):
            return self._send_json({"ok": False, "error": "rate_limited",
                                    "detail": "слишком много загрузок, подождите немного"}, 429)

        raw, body_error = self._read_multipart_body(MAX_UPLOAD_BODY)
        if body_error:
            status = 413 if body_error == "too_large" else 400
            return self._send_json({"ok": False, "error": "bad_size",
                                    "detail": "файл больше 25 МБ"}, status)
        content_type = self.headers.get("Content-Type") or ""
        if "multipart/form-data" not in content_type:
            return self._send_json({"ok": False, "error": "bad_request",
                                    "detail": "нужен multipart/form-data"}, 400)
        try:
            fields, uploads = self.app.read_multipart(content_type, raw)
        except Exception as exc:
            return self._send_json({"ok": False, "error": "bad_multipart",
                                    "detail": str(exc)}, 400)
        if not uploads:
            return self._send_json({"ok": False, "error": "no_file",
                                    "detail": "файл не приложен"}, 400)

        _, filename, data, ctype = uploads[0]
        storage_target = self.app.file_target(record, target)
        try:
            info = self.app.files.put(filename, data, record["user"], storage_target, ctype)
        except ValueError as exc:
            return self._send_json({"ok": False, "error": "bad_file",
                                    "detail": str(exc)}, 400)

        info["url"] = f"/api/file?id={info['id']}"
        return self._send_json({"ok": True, "file": info})

    def _route_group_avatar(self, query: Dict[str, list]) -> None:
        """POST multipart/form-data: аватар группы (только создатель)."""
        ok, record, err = self._auth_query(query)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        name = (query.get("group") or [""])[0].strip()
        group = self.app.find_group(name)
        if not group:
            return self._send_json({"ok": False, "error": "group_not_found"}, 404)
        if self.app._key(group.get("owner", "")) != self.app._key(record["user"]):
            return self._send_json({"ok": False, "error": "not_owner",
                                    "detail": "только создатель может менять аватар"}, 403)
        self.app.files.gc_pending()
        if not self.app._allow_upload(record["user"]):
            return self._send_json({"ok": False, "error": "rate_limited",
                                    "detail": "слишком много загрузок, подождите немного"}, 429)

        raw, body_error = self._read_multipart_body(MAX_AVATAR_BODY)
        if body_error:
            status = 413 if body_error == "too_large" else 400
            return self._send_json({"ok": False, "error": "bad_size",
                                    "detail": "аватар больше 5 МБ"}, status)
        content_type = self.headers.get("Content-Type") or ""
        if "multipart/form-data" not in content_type:
            return self._send_json({"ok": False, "error": "bad_request",
                                    "detail": "нужен multipart/form-data"}, 400)
        try:
            _, uploads = self.app.read_multipart(content_type, raw)
        except Exception as exc:
            return self._send_json({"ok": False, "error": "bad_multipart",
                                    "detail": str(exc)}, 400)
        if not uploads:
            return self._send_json({"ok": False, "error": "no_file",
                                    "detail": "файл не приложен"}, 400)

        _, filename, data, ctype = uploads[0]
        if len(data) > MAX_AVATAR_SIZE:
            return self._send_json({"ok": False, "error": "bad_size",
                                    "detail": "аватар больше 5 МБ"}, 400)
        image_type = sniff_image_type(data)
        if not image_type:
            return self._send_json({"ok": False, "error": "bad_image",
                                    "detail": "нужен PNG, JPEG, GIF, WebP или BMP"}, 400)
        try:
            info = self.app.files.put(filename, data, record["user"],
                                      f"avatar/group/{name}", image_type)
        except ValueError as exc:
            return self._send_json({"ok": False, "error": "bad_file",
                                    "detail": str(exc)}, 400)
        self.app.files.mark_attached(str(info.get("id")))
        ok, result = self.app.group_set_avatar(record, name, info)
        if not ok:
            self.app.files.delete(str(info.get("id")))
        return self._send_json(result, 200 if ok else 400)

    def _route_files(self, query: Dict[str, list]) -> None:
        ok, record, err = self._auth_query(query)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        target = (query.get("with") or [""])[0].strip()
        if not target:
            return self._send_json({"ok": False, "error": "bad_target",
                                    "detail": "нужен параметр with"}, 400)
        allowed, target_error = self.app.can_access_target(record, target)
        if not allowed:
            return self._send_json({"ok": False, "error": target_error,
                                    "detail": "нет доступа к этому чату"}, 403)
        try:
            limit = int((query.get("limit") or ["100"])[0] or 100)
        except (TypeError, ValueError):
            limit = 100
        items = self.app.files.listed(self.app.file_target(record, target), limit,
                                      record["user"])
        for item in items:
            item["url"] = f"/api/file?id={item['id']}"
        return self._send_json({"ok": True, "files": items})

    def _route_file(self, query: Dict[str, list]) -> None:
        # id файла — случайный 32-символьный секрет, поэтому выдачу можно
        # не требовать токен: <img src> не умеет слать Authorization.
        file_id = (query.get("id") or [""])[0]
        info = self.app.files.get(file_id)
        path = self.app.files.path(file_id)
        if not info or not path:
            return self._send_json({"ok": False, "error": "file_not_found"}, 404)
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return self._send_json({"ok": False, "error": "file_not_found"}, 404)
        ctype = str(info.get("type") or "application/octet-stream").lower()
        inline_types = {
            "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp",
        }
        inline = ctype in inline_types or ctype.startswith("audio/") or ctype.startswith("video/")
        self._send_bytes(data, ctype, info.get("name", "file"), inline=inline)


# ===========================================================================
#  Запуск
# ===========================================================================
class MessengerHTTPServer(ThreadingHTTPServer):
    # На Windows allow_reuse_address=True позволяет тихо занять занятый порт:
    # второй экземпляр поднимается, но запросы уходят к первому. Поэтому False —
    # второй запуск честно падает с "порт уже занят".
    allow_reuse_address = False
    daemon_threads = True


def build_server(config: Dict[str, Any], quiet: bool = False) -> ThreadingHTTPServer:
    app = App(config)
    app.ensure_default_group()
    Handler.app = app
    Handler.quiet = quiet
    host = config.get("host", "127.0.0.1")
    port = int(config.get("port", 8080))
    try:
        httpd = MessengerHTTPServer((host, port), Handler)
    except Exception:
        app.close()
        raise
    httpd.daemon_threads = True
    return httpd


def main() -> None:
    import argparse

    from console import setup_console

    setup_console()
    parser = argparse.ArgumentParser(description="MeowMess server")
    parser.add_argument("--host", default=None, help="локальный адрес (по умолчанию 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="локальный порт (по умолчанию 8080)")
    parser.add_argument("--no-tunnel", action="store_true", help="не поднимать туннель")
    parser.add_argument("--tunnel-provider", default=None,
                        help="auto|cloudflare|serveo|pinggy|localtunnel|ngrok|bore")
    parser.add_argument("--quiet", action="store_true", help="меньше логов HTTP")
    args = parser.parse_args()

    config = load_config()
    if args.host:
        config["host"] = args.host
    if args.port:
        config["port"] = args.port
    if args.tunnel_provider:
        config["tunnel"]["provider"] = args.tunnel_provider
    if args.no_tunnel:
        config["tunnel"]["enabled"] = False

    os.makedirs(DATA_DIR, exist_ok=True)
    write_json_file(os.path.join(DATA_DIR, "server.json"),
                    read_json_file(os.path.join(DATA_DIR, "server.json"), {}) or {})

    httpd = build_server(config, quiet=args.quiet)
    host, port = httpd.server_address[0], httpd.server_address[1]
    print("=" * 62)
    print(f"  {config.get('server_name')} — сервер запущен")
    print(f"  локально:  http://{host}:{port}")
    print("=" * 62)

    manager = None
    if config["tunnel"].get("enabled"):
        try:
            from tunnel import TunnelManager

            manager = TunnelManager(config, port)
            threading.Thread(target=manager.run_forever, daemon=True).start()
        except Exception as exc:  # pragma: no cover
            print(f"[tunnel] не удалось запустить менеджер туннелей: {exc}")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[server] остановка...")
    finally:
        httpd.shutdown()
        httpd.server_close()
        if Handler.app is not None:
            Handler.app.close()
            Handler.app = None
        if manager is not None:
            manager.stop()


if __name__ == "__main__":
    main()
