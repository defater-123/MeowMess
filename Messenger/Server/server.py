# -*- coding: utf-8 -*-
"""
MeowMess — сервер мессенджера.

Протокол: HTTP/1.1 + JSON (только стандартная библиотека Python 3.8+).

Формат сообщения — ровно тот, что ты описал:

    {
      "user":    "Mognul",
      "id":      "0001",
      "password":"0194POIAFJK092384",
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
    GET  /health            healthcheck

Запуск:  python run.py
"""

from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse

from archive import ChatArchive
from auth import SessionStore, hash_password, is_prehashed, verify_prehashed, verify_password
from file_store import FileStore
from landing import render as render_landing
from storage import JSONStore, read_json_file, write_json_file

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

MASKED = "***"
USER_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,32}$")
DEFAULT_GROUP = "general"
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
        self.users = JSONStore(os.path.join(DATA_DIR, "users.json"), {"users": []})
        self.groups = JSONStore(os.path.join(DATA_DIR, "groups.json"), {"groups": []})
        self.messages = JSONStore(os.path.join(DATA_DIR, "messages.json"), {"direct": {}})
        self.sessions = SessionStore()
        self._lock = threading.RLock()
        self._inboxes: Dict[str, "queue.Queue"] = {}
        self._inbox_lock = threading.Lock()
        # Непрочитанные: ключ "юзер|ветка" (group/general, user/sigma).
        self._unread: Dict[str, int] = {}

        # Текстовые копии переписки в cloude/chat/*.txt.
        self.archive = ChatArchive(self.users, self.groups, self.messages)
        count = self.archive.sync()
        print(f"[archive] в cloude/chat: {count} файлов")
        self.files = FileStore()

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
        with self._lock:
            if self.find_user(user):
                return False, {"error": "user_exists", "detail": f"ник {user} уже занят"}
            record = {
                "id": self.next_user_id(),
                "user": user,
                "password": hash_password(str(password)),
                "created": now_iso(),
            }
            self.users.data.setdefault("users", []).append(record)
            self.users.save()
        return True, {"ok": True, "user": record["user"], "id": record["id"]}

    # ----------------------------------------------------------------- auth
    def check_auth(self, user: str, password: str,
                   token: Optional[str] = None) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        """Проверяет пару (user, password) либо Bearer-токен.

        Токен живёт в памяти и слетает при перезапуске сервера. Если он
        протух, но клиент прислал верный пароль — пускаем по паролю.
        """
        if token:
            resolved = self.sessions.resolve(token)
            if resolved:
                record = self.find_user(resolved)
                if record:
                    return True, record, ""
            # Токен передан но невалидный — пробуем авторизоваться по паролю ниже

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

    # ------------------------------------------------------------ messages
    @staticmethod
    def parse_target(message2: str) -> Tuple[str, str]:
        raw = (message2 or "").strip()
        if "/" in raw:
            kind, _, name = raw.partition("/")
            return kind.strip().lower(), name.strip()
        return "user", raw

    def inbox(self, user: str) -> "queue.Queue":
        with self._inbox_lock:
            key = self._key(user)
            if key not in self._inboxes:
                self._inboxes[key] = queue.Queue()
            return self._inboxes[key]

    def deliver(self, user: str, envelope: Dict[str, Any],
                unread: bool = True) -> None:
        """Кладёт сообщение в очередь получателя.

        unread=False — для эха отправителю: он и так видит своё сообщение
        сразу, непрочитанным оно считаться не должно.
        """
        self.inbox(user).put(envelope)
        if unread:
            with self._lock:
                key = f"{self._key(user)}|{str(envelope.get('message2', '')).lower()}"
                self._unread[key] = self._unread.get(key, 0) + 1

    def mark_read(self, user: str, items: List[Dict[str, Any]]) -> None:
        """Снимает счётчик непрочитанных по доставленным сообщениям."""
        if not items:
            return
        with self._lock:
            for item in items:
                key = f"{self._key(user)}|{str(item.get('message2', '')).lower()}"
                left = self._unread.get(key, 0) - 1
                if left > 0:
                    self._unread[key] = left
                else:
                    self._unread.pop(key, None)

    def unread_count(self, user: str, branch: str) -> int:
        with self._lock:
            return int(self._unread.get(f"{self._key(user)}|{branch.lower()}", 0))

    def send(self, sender: Dict[str, Any], message2: str,
             text: str, mid: Optional[str] = None,
             attachment: Optional[Dict[str, Any]] = None,
             voice: Optional[Dict[str, Any]] = None) -> Tuple[bool, Dict[str, Any]]:
        kind, name = self.parse_target(message2)
        if not name:
            return False, {"error": "bad_target", "detail": "message2 должен быть user/<ник> или group/<имя>"}
        text = str(text or "")
        if not text.strip():
            return False, {"error": "empty_message", "detail": "текст сообщения пуст"}
        if len(text) > 8000:
            return False, {"error": "message_too_long", "detail": "максимум 8000 символов"}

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
        if attachment and isinstance(attachment, dict) and attachment.get("id"):
            envelope["file"] = {
                "id": str(attachment.get("id")),
                "name": str(attachment.get("name", "файл")),
                "size": int(attachment.get("size") or 0),
                "type": str(attachment.get("type") or ""),
                "image": bool(attachment.get("image")),
            }
        if voice and isinstance(voice, dict):
            envelope["voice"] = {
                "duration": int(voice.get("duration") or 0),
                "mime": str(voice.get("mime") or ""),
            }

        with self._lock:
            if kind == "group":
                group = self.find_group(name)
                if not group:
                    return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
                if self._key(sender["user"]) not in [self._key(m) for m in group.get("members", [])]:
                    return False, {"error": "not_a_member", "detail": "вы не состоите в этой группе"}
                # Повтор той же отправки (mid) не сохраняем дважды.
                if mid and self._has_mid(group.get("messages", []), str(mid)):
                    return True, {"ok": True, "duplicate": True,
                                  "delivered_to": group.get("members", []),
                                  "message2": envelope["message2"], "message": envelope}
                group.setdefault("messages", []).append(envelope)
                self.groups.save()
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
            key = "|".join(sorted([self._key(sender["user"]), self._key(recipient["user"])]))
            bucket = self.messages.data.setdefault("direct", {})
            items = bucket.setdefault(key, [])
            if mid and self._has_mid(items, str(mid)):
                return True, {"ok": True, "duplicate": True,
                              "delivered_to": recipient["user"],
                              "message2": envelope["message2"], "message": envelope}
            items.append(envelope)
            self.messages.save()
            self.archive.append("user", name, envelope)
            self.deliver(recipient["user"], envelope)
            self.deliver(sender["user"], envelope, unread=False)  # эхо, не непрочитанное
            return True, {"ok": True, "delivered_to": recipient["user"],
                          "message2": envelope["message2"], "message": envelope}

    @staticmethod
    def _has_mid(items: List[Dict[str, Any]], mid: str) -> bool:
        """Есть ли среди сохранённых сообщений такое же id отправки."""
        for item in items[-200:]:
            if str(item.get("mid", "")) == mid:
                return True
        return False

    # -------------------------------------------------------------- history
    def history(self, user: str, target: str, limit: int = 100) -> Dict[str, Any]:
        kind, name = self.parse_target(target)
        limit = max(1, min(int(limit or 100), 1000))
        with self._lock:
            if kind == "group":
                group = self.find_group(name)
                if not group:
                    return {"error": "group_not_found"}
                items = list(group.get("messages", []))
            else:
                other = self.find_user(name)
                if not other:
                    return {"error": "user_not_found"}
                key = "|".join(sorted([self._key(user), self._key(other["user"])]))
                items = list(self.messages.data.get("direct", {}).get(key, []))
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
            members = [m for m in group.get("members", []) if self._key(m) != self._key(user["user"])]
            group["members"] = members
            self.groups.save()
        return True, {"ok": True, "group": group}

    def group_rename(self, owner: Dict[str, Any], old_name: str, new_name: str) -> Tuple[bool, Dict[str, Any]]:
        new_name = (new_name or "").strip()
        if not USER_RE.match(new_name):
            return False, {"error": "invalid_group", "detail": "имя группы: 2-32 символа, латиница/цифры/._-"}
        with self._lock:
            group = self.find_group(old_name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {old_name} не существует"}
            if group["owner"] != owner["user"]:
                return False, {"error": "not_owner", "detail": "только создатель может переименовать группу"}
            if self.find_group(new_name):
                return False, {"error": "group_exists", "detail": f"группа {new_name} уже есть"}
            group["name"] = new_name
            self.groups.save()
        return True, {"ok": True, "group": group}

    def group_add_member(self, owner: Dict[str, Any], name: str, peer: str) -> Tuple[bool, Dict[str, Any]]:
        peer = (peer or "").strip()
        if not USER_RE.match(peer):
            return False, {"error": "invalid_user", "detail": "ник: 2-32 символа, латиница/цифры/._-"}
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            if group["owner"] != owner["user"]:
                return False, {"error": "not_owner", "detail": "только создатель может добавлять участников"}
            # Проверяем существование пользователя
            user_rec = self.find_user(peer)
            if not user_rec:
                return False, {"error": "user_not_found", "detail": f"пользователь {peer} не найден"}
            members = group.setdefault("members", [])
            if self._key(peer) not in [self._key(m) for m in members]:
                members.append(peer)
                self.groups.save()
        return True, {"ok": True, "group": group}

    def group_remove_member(self, owner: Dict[str, Any], name: str, peer: str) -> Tuple[bool, Dict[str, Any]]:
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            if group["owner"] != owner["user"]:
                return False, {"error": "not_owner", "detail": "только создатель может удалять участников"}
            if self._key(peer) == self._key(group["owner"]):
                return False, {"error": "cannot_remove_owner", "detail": "нельзя удалить создателя"}
            members = [m for m in group.get("members", []) if self._key(m) != self._key(peer)]
            group["members"] = members
            self.groups.save()
        return True, {"ok": True, "group": group}

    def group_delete(self, owner: Dict[str, Any], name: str) -> Tuple[bool, Dict[str, Any]]:
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            if group["owner"] != owner["user"]:
                return False, {"error": "not_owner", "detail": "только создатель может удалить группу"}
            groups = self.groups.data.get("groups", [])
            self.groups.data["groups"] = [g for g in groups if self._key(g["name"]) != self._key(name)]
            self.groups.save()
        return True, {"ok": True}

    def group_clear_history(self, user: Dict[str, Any], name: str) -> Tuple[bool, Dict[str, Any]]:
        """Очищает историю сообщений группы (только для участников)."""
        with self._lock:
            group = self.find_group(name)
            if not group:
                return False, {"error": "group_not_found", "detail": f"группа {name} не существует"}
            # Проверяем, что пользователь участник группы
            members = group.get("members", [])
            if self._key(user["user"]) not in [self._key(m) for m in members]:
                return False, {"error": "not_member", "detail": "вы не состоите в этой группе"}
            group["messages"] = []
            self.groups.save()
        return True, {"ok": True}

    def direct_clear_history(self, user: Dict[str, Any], peer: str) -> Tuple[bool, Dict[str, Any]]:
        """Очищает историю личной переписки."""
        other = self.find_user(peer)
        if not other:
            return False, {"error": "user_not_found", "detail": f"пользователь {peer} не найден"}
        key = "|".join(sorted([self._key(user["user"]), self._key(other["user"])]))
        with self._lock:
            bucket = self.messages.data.get("direct", {})
            if key in bucket:
                bucket[key] = []
                self.messages.save()
        return True, {"ok": True}

    def group_list(self, user: Dict[str, Any]) -> Dict[str, Any]:
        mine = []
        for group in self.groups.data.get("groups", []):
            members = [self._key(m) for m in group.get("members", [])]
            if self._key(user["user"]) in members:
                mine.append({
                    "id": group.get("id"),
                    "name": group.get("name"),
                    "owner": group.get("owner"),
                    "members": group.get("members", []),
                    "messages_count": len(group.get("messages", [])),
                    "created": group.get("created"),
                })
        return {"ok": True, "groups": mine}

    # -------------------------------------------------------------- contacts
    def user_list(self) -> Dict[str, Any]:
        """Список всех зарегистрированных — для вкладки «Контакты»."""
        people = []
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
                    "last": self._preview(items[-1] if items else None),
                    "unread": self.unread_count(me, f"group/{group.get('name')}"),
                })

            # Личные переписки: ключ бака "ник1|ник2" (в любом порядке).
            # Собеседника берём из ключа, а не из отправителя: иначе переписка,
            # где все сообщения отправил я, осталась бы незамеченной.
            direct = []
            for bucket_key, bucket in self.messages.data.get("direct", {}).items():
                names = [part for part in str(bucket_key).split("|") if part]
                peer_key = next((n for n in names if n != me_key), None)
                if not peer_key:
                    continue
                peer = self.find_user(peer_key)
                peer_name = peer["user"] if peer else peer_key
                items = list(bucket)
                direct.append({
                    "peer": peer_name,
                    "peer_id": (peer or {}).get("id"),
                    "last": self._preview(items[-1] if items else None),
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

    def _read_body(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {"data": data}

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
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_bytes(self, data: bytes, content_type: str,
                    filename: str = "", status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("bypass-tunnel-reminder", "true")
        if filename:
            ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_"
                                 for c in str(filename)).strip(" .") or "file"
            encoded = quote(str(filename))
            self.send_header("Content-Disposition",
                             f'inline; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}')
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_html(self, markup: str, status: int = 200) -> None:
        body = markup.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("bypass-tunnel-reminder", "true")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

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
        body = self._read_body()

        if route == "/api/register":
            return self._route_register(body)
        if route == "/api/login":
            return self._route_login(body)
        if route == "/api/send":
            return self._route_send(body)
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
        return self._send_json({"ok": False, "error": "not_found", "detail": f"нет роута {route}"}, 404)

    # --------------------------------------------------------- route impls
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
        ok, result = self.app.register(str(body.get("user", "")), str(body.get("password", "")))
        self._send_json(result, 200 if ok else 400)

    def _route_login(self, body: Dict[str, Any]) -> None:
        user, password, _ = self._creds(body, {})
        ok, record, err = self.app.check_auth(user, password)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        token = self.app.sessions.issue(record["user"])
        self._send_json({"ok": True, "user": record["user"], "id": record["id"],
                         "token": token, "expires_in": 43200})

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
        self._send_json(result, 200 if ok else 400)

    def _route_inbox(self, query: Dict[str, list]) -> None:
        user = (query.get("user") or [""])[0]
        password = (query.get("password") or [""])[0]
        token = self._bearer()
        try:
            wait = float((query.get("wait") or ["0"])[0])
        except (TypeError, ValueError):
            wait = 0.0
        wait = max(0.0, min(wait, 60.0))
        # Необязательный фильтр: ?message2=group/general — только эта ветка.
        only = (query.get("message2") or [""])[0].strip().lower()

        ok, record, err = self.app.check_auth(user, password, token)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)

        inbox = self.app.inbox(record["user"])
        batch: list = []
        deadline = time.time() + wait
        while len(batch) < 100:
            timeout = max(0.0, deadline - time.time()) if wait > 0 else 0.0
            try:
                item = inbox.get(timeout=timeout)
            except queue.Empty:
                break
            if only and str(item.get("message2", "")).lower() != only:
                continue  # сообщение не из той ветки — выкидываем, ждём дальше
            batch.append(item)
            if wait <= 0:
                continue
            # Long-poll должен вернуться сразу, как только пришло сообщение.
            # Без break get() ждёт до конца окна wait (25 с) и сообщение
            # «залипает». Добираем уже накопившееся без ожидания и отдаём ответ.
            while len(batch) < 100:
                try:
                    extra = inbox.get_nowait()
                except queue.Empty:
                    break
                if only and str(extra.get("message2", "")).lower() != only:
                    continue
                batch.append(extra)
            break
        self.app.mark_read(record["user"], batch)
        self._send_json({"ok": True, "messages": batch, "count": len(batch)})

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
        self._send_json(result, 200 if result.get("ok") else 404)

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
        self._send_json(result, 200 if ok else 400)


    # --------------------------------------------------------------- files
    def _auth_query(self, query: Dict[str, list]):
        user = (query.get("user") or [""])[0]
        password = (query.get("password") or [""])[0]
        return self.app.check_auth(user, password, self._bearer())

    def _route_upload(self, query: Dict[str, list]) -> None:
        """POST multipart/form-data: поле file + ?user=&message2=."""
        ok, record, err = self._auth_query(query)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        target = (query.get("message2") or [""])[0] or "group/general"

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 30 * 1024 * 1024:
            return self._send_json({"ok": False, "error": "bad_size",
                                    "detail": "файл больше 25 МБ"}, 400)
        raw = self.rfile.read(length)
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
        try:
            info = self.app.files.put(filename, data, record["user"], target, ctype)
        except ValueError as exc:
            return self._send_json({"ok": False, "error": "bad_file",
                                    "detail": str(exc)}, 400)

        info["url"] = f"/api/file?id={info['id']}"
        return self._send_json({"ok": True, "file": info})

    def _route_files(self, query: Dict[str, list]) -> None:
        ok, record, err = self._auth_query(query)
        if not ok:
            return self._send_json({"ok": False, "error": err}, 401)
        target = (query.get("with") or [""])[0]
        limit = int((query.get("limit") or ["100"])[0] or 100)
        items = self.app.files.listed(target, limit)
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
        self._send_bytes(data, info.get("type") or "application/octet-stream",
                         info.get("name", "file"))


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
    httpd = MessengerHTTPServer((host, port), Handler)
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


if __name__ == "__main__":
    main()
