# -*- coding: utf-8 -*-
"""
MeowMess · настольное приложение.

Поднимает локальный сервер с веб-интерфейсом и открывает его в отдельном
окне приложения (Edge/Chrome в режиме --app). Если установлен pywebview —
открывается настоящее нативное окно.

    py desktop.py                 # окно + локальный сервер интерфейса
    py desktop.py --port 8765     # другой порт для интерфейса
    py desktop.py --api http://127.0.0.1:8080
    py desktop.py --no-window      # только сервер, окно не открывать
    py desktop.py --no-server      # не поднимать сервер мессенджера

Если сервер мессенджера на 127.0.0.1:8080 не отвечает, он запускается
автоматически (--no-server отключает это).
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # PyInstaller --onefile распаковывает данные во временную папку.
    BASE_DIR = os.path.dirname(sys.executable)
    RESOURCE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
    WEB_DIR = os.path.join(RESOURCE_DIR, "web")
else:
    WEB_DIR = os.path.join(BASE_DIR, "web")
SERVER_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "Server"))
DEFAULT_API = "http://127.0.0.1:8080"

# Профиль браузера хранится в LOCALAPPDATA, а не в TEMP: так логин (токен
# в localStorage) сохраняется между перезапусками и обновлениями приложения.
PROFILE_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(),
    "MeowMess", "browser-profile",
)

# Кэш чатов — тоже в LOCALAPPDATA, папка chats/
CACHE_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(),
    "MeowMess", "chats",
)

CACHE_VERSION = 1

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


# ===========================================================================
#  Проверки
# ===========================================================================
def api_alive(api: str, timeout: float = 2.5) -> bool:
    """Отвечает ли сервер мессенджера."""
    try:
        req = urllib.request.Request(api.rstrip("/") + "/health",
                                     headers={"User-Agent": "MeowMess-desktop"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def log_line(text: str = "") -> None:
    """В windowed-сборке консоли нет — пишем в лог рядом с exe."""
    try:
        print(text)
    except Exception:
        pass
    if FROZEN:
        try:
            with open(os.path.join(BASE_DIR, "meowmess-launcher.log"), "a",
                      encoding="utf-8") as fh:
                fh.write(text + "\n")
        except Exception:
            pass


def find_browser() -> str | None:
    """Edge или Chrome — для окна в режиме приложения."""
    for path in BROWSERS:
        if os.path.isfile(path):
            return path
    found = shutil.which("msedge") or shutil.which("chrome")
    return found


SESSION_FILE = os.path.join(BASE_DIR, "web-session.json")


# ===========================================================================
#  Файловый кэш чатов (структура как у сервера)
# ===========================================================================
# Глобальные локи для файловых операций (на пользователя)
_file_locks: dict[str, threading.Lock] = {}
_file_locks_lock = threading.Lock()


def _safe_keys(obj: Any) -> list[str]:
    """Безопасно получить ключи объекта (только для dict)."""
    if isinstance(obj, dict):
        return list(obj.keys())
    return []


def _get_file_lock(path: str) -> threading.Lock:
    """Возвращает лок для конкретного файла (на пользователя)."""
    user_dir = os.path.dirname(os.path.dirname(os.path.abspath(path)))
    with _file_locks_lock:
        if user_dir not in _file_locks:
            _file_locks[user_dir] = threading.Lock()
        return _file_locks[user_dir]


def _atomic_write(path: str, payload: Any, max_retries: int = 5) -> None:
    """
    Атомарная запись с retry и file locking.
    На Windows os.replace может падать если файл занят — делаем retry с backoff.
    """
    lock = _get_file_lock(path)
    with lock:
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        tmp = f"{path}.tmp"
        
        for attempt in range(max_retries):
            try:
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False, indent=2)
                    fh.write("\n")
                os.replace(tmp, path)
                return
            except (OSError, PermissionError) as exc:
                if attempt == max_retries - 1:
                    raise
                # Exponential backoff с jitter
                wait_time = (0.1 * (2 ** attempt)) + (random.random() * 0.05)
                time.sleep(wait_time)
                # Попробуем удалить временный файл если он остался
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass


def _read_json(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return default


def _sanitize(name: str) -> str:
    return name.replace("/", "_").replace("\\", "_").replace(":", "_")


def _conv_key(user1: str, user2: str) -> str:
    """Ключ диалога как на сервере: отсортированные ники через |"""
    a, b = sorted([user1.lower(), user2.lower()])
    return f"{a}|{b}"


class CacheManager:
    """
    Файловый кэш чатов — 1 в 1 как на сервере:
    data/
      groups.json      — группы с вложенными messages (как на сервере)
      messages.json    — личные сообщения по ключу "user1|user2" (как на сервере)
    chat/
      group-<name>.txt — текстовый лог группы
      <user1>-<user2>.txt — текстовый лог ЛС
    files/
      index.json       — метаданные файлов (как cloude/files/index.json)
      <id>_<name>      — сами файлы (опционально, для офлайн)
    """

    def __init__(self, user: str):
        self.user = user
        self.base = os.path.join(CACHE_DIR, user)
        self.data_dir = os.path.join(self.base, "data")
        self.chat_dir = os.path.join(self.base, "chat")
        self.files_dir = os.path.join(self.base, "files")
        self._ensure_dirs()

    def _ensure_dirs(self) -> None:
        for d in (self.base, self.data_dir, self.chat_dir, self.files_dir):
            os.makedirs(d, exist_ok=True)

    # ===================== data/groups.json =====================
    def groups_path(self) -> str:
        return os.path.join(self.data_dir, "groups.json")

    def load_groups(self) -> list:
        """Возвращает список групп с вложенными messages (как на сервере)."""
        return _read_json(self.groups_path(), [])

    def save_groups(self, groups: list) -> None:
        _atomic_write(self.groups_path(), groups)

    def get_group(self, name: str) -> dict | None:
        for g in self.load_groups():
            if g.get("name") == name:
                return g
        return None

    def update_group(self, name: str, updates: dict) -> None:
        groups = self.load_groups()
        for g in groups:
            if g.get("name") == name:
                g.update(updates)
                break
        else:
            groups.append({"name": name, **updates})
        self.save_groups(groups)

    def append_group_message(self, name: str, msg: dict) -> None:
        groups = self.load_groups()
        for g in groups:
            if g.get("name") == name:
                msgs = g.setdefault("messages", [])
                msgs.append(msg)
                # Ограничение: последние 500 сообщений на группу
                if len(msgs) > 500:
                    g["messages"] = msgs[-500:]
                break
        else:
            groups.append({"name": name, "messages": [msg]})
        self.save_groups(groups)
        self._append_chat_log(f"group-{_sanitize(name)}.txt", msg)

    # ===================== data/messages.json =====================
    def messages_path(self) -> str:
        return os.path.join(self.data_dir, "messages.json")

    def load_all_direct(self) -> dict:
        """Возвращает { "user1|user2": [messages...] } как на сервере."""
        return _read_json(self.messages_path(), {})

    def save_all_direct(self, data: dict) -> None:
        _atomic_write(self.messages_path(), data)

    def load_direct(self, peer: str) -> list:
        key = _conv_key(self.user, peer)
        return self.load_all_direct().get(key, [])

    def append_direct_message(self, peer: str, msg: dict) -> None:
        key = _conv_key(self.user, peer)
        all_direct = self.load_all_direct()
        msgs = all_direct.setdefault(key, [])
        msgs.append(msg)
        if len(msgs) > 500:
            all_direct[key] = msgs[-500:]
        self.save_all_direct(all_direct)
        self._append_chat_log(f"{_sanitize(self.user)}-{_sanitize(peer)}.txt", msg)

    # ===================== chat/ (текстовые логи) =====================
    def _append_chat_log(self, filename: str, msg: dict) -> None:
        """Дописывает строку в текстовый лог чата (как cloude/chat/)."""
        try:
            path = os.path.join(self.chat_dir, filename)
            time_str = msg.get("time", "")
            user = msg.get("user", "")
            text = msg.get("message", "")
            file_info = ""
            if msg.get("file"):
                f = msg["file"]
                file_info = f"  [файл: {f.get('name', '')}]"
            line = f"[{time_str}] {user}: {text}{file_info}\n"
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
        except Exception:
            pass

    def load_chat_log(self, target: str) -> str:
        """Читает текстовый лог для отображения/поиска."""
        kind = targetKind(target) if 'targetKind' in globals() else target.split("/")[0]
        name = targetName(target) if 'targetName' in globals() else target.split("/")[-1]
        if kind == "group":
            fname = f"group-{_sanitize(name)}.txt"
        else:
            fname = f"{_sanitize(self.user)}-{_sanitize(name)}.txt"
        path = os.path.join(self.chat_dir, fname)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except Exception:
            return ""

    # ===================== files/index.json =====================
    def files_index_path(self) -> str:
        return os.path.join(self.files_dir, "index.json")

    def load_files_index(self) -> dict:
        return _read_json(self.files_index_path(), {"files": {}})

    def save_files_index(self, data: dict) -> None:
        _atomic_write(self.files_index_path(), data)

    def add_file(self, file_meta: dict) -> None:
        """Добавляет файл в индекс (как на сервере)."""
        idx = self.load_files_index()
        idx.setdefault("files", {})[file_meta["id"]] = file_meta
        self.save_files_index(idx)

    def get_file(self, file_id: str) -> dict | None:
        return self.load_files_index().get("files", {}).get(file_id)

    # ===================== known keys (дедупликация) =====================
    def known_path(self) -> str:
        return os.path.join(self.base, "known.json")

    def load_known(self) -> dict:
        return _read_json(self.known_path(), {})

    def save_known(self, data: dict) -> None:
        _atomic_write(self.known_path(), data)

    # ===================== meta =====================
    def meta_path(self) -> str:
        return os.path.join(self.base, "meta.json")

    def load_meta(self) -> dict:
        return _read_json(self.meta_path(), {"version": CACHE_VERSION, "user": self.user})

    def save_meta(self) -> None:
        _atomic_write(self.meta_path(), {"version": CACHE_VERSION, "user": self.user, "updated": time.time()})

    # ===================== compat API для старого кода =====================
    def dialogs_path(self) -> str:
        return os.path.join(self.base, "dialogs.json")

    def load_dialogs(self) -> dict:
        """Собирает dialogs из groups.json + messages.json для совместимости."""
        groups = self.load_groups()
        all_direct = self.load_all_direct()
        direct_list = []
        for key, msgs in all_direct.items():
            # key = "user1|user2", находим peer ≠ self.user
            u1, u2 = key.split("|")
            peer = u2 if u1 == self.user.lower() else u1
            last = msgs[-1] if msgs else None
            direct_list.append({
                "peer": peer,
                "last": {"user": last.get("user"), "text": last.get("message", ""), "time": last.get("time")} if last else None,
                "unread": 0
            })
        groups_list = []
        for g in groups:
            msgs = g.get("messages", [])
            last = msgs[-1] if msgs else None
            groups_list.append({
                "name": g.get("name"),
                "members": g.get("members", []),
                "last": {"user": last.get("user"), "text": last.get("message", ""), "time": last.get("time")} if last else None,
                "unread": 0
            })
        return {"groups": groups_list, "direct": direct_list, "users": [], "me": {"user": self.user}}

    def save_dialogs(self, data: dict) -> None:
        """Сохраняет dialogs в groups.json + messages.json."""
        # Группы
        for g in data.get("groups", []):
            self.update_group(g["name"], {
                "members": g.get("members", []),
                "owner": g.get("owner", self.user),
                "created": g.get("created", time.strftime("%Y-%m-%dT%H:%M:%S")),
            })
        # Прямые диалоги — ничего не делаем, они в messages.json

    def clear(self) -> None:
        """Удаляет весь кэш пользователя (при выходе)."""
        try:
            shutil.rmtree(self.base, ignore_errors=True)
        except Exception:
            pass


# ===========================================================================
#  Локальный сервер интерфейса
# ===========================================================================
_cache_manager: CacheManager | None = None

def get_cache_manager(user: str) -> CacheManager:
    global _cache_manager
    if _cache_manager is None or _cache_manager.user != user:
        _cache_manager = CacheManager(user)
    return _cache_manager


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Отдаёт файлы веб-интерфейса, хранит сессию и кэш чатов."""

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        pass

    def _send_data(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _parse_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def _require_user(self) -> str | None:
        """Получает пользователя из сессии или заголовка."""
        # Сначала пробуем из сессии
        try:
            with open(SESSION_FILE, "r", encoding="utf-8") as fh:
                session = json.load(fh)
                if session.get("user"):
                    return session["user"]
        except Exception:
            pass
        # Затем из заголовка (для API вызовов)
        return self.headers.get("X-MeowMess-User")

    def do_GET(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path

        if path == "/__session":
            try:
                with open(SESSION_FILE, "r", encoding="utf-8") as fh:
                    self._send_data(json.load(fh))
            except Exception:
                self._send_data({})
            return

        # ---- Cache API ----
        if path.startswith("/__cache/"):
            user = self._require_user()
            if not user:
                self._send_data({"ok": False, "error": "unauthorized"}, 401)
                return
            cm = get_cache_manager(user)

            # data/groups.json — группы с вложенными messages
            if path == "/__cache/groups":
                self._send_data({"ok": True, "data": cm.load_groups()})
                return

            # data/messages.json — все прямые сообщения { "user1|user2": [...] }
            if path == "/__cache/messages":
                self._send_data({"ok": True, "data": cm.load_all_direct()})
                return

            # data/messages.json для конкретного peer — GET
            if path.startswith("/__cache/messages/direct/") and self.command == "GET":
                peer = path.split("/__cache/messages/direct/")[1]
                try:
                    self._send_data({"ok": True, "data": cm.load_direct(peer)})
                except Exception as exc:
                    log_line(f"[cache] GET direct messages error: {exc}")
                    self._send_data({"ok": False, "error": "internal error"}, 500)
                return

            # data/groups.json для конкретной группы (только messages) — GET
            if path.startswith("/__cache/messages/group/") and self.command == "GET":
                name = path.split("/__cache/messages/group/")[1]
                try:
                    g = cm.get_group(name)
                    self._send_data({"ok": True, "data": g.get("messages", []) if g else []})
                except Exception as exc:
                    log_line(f"[cache] GET group messages error: {exc}")
                    self._send_data({"ok": False, "error": "internal error"}, 500)
                return

            # chat/ — текстовые логи
            if path.startswith("/__cache/chat/"):
                target = path.split("/__cache/chat/")[1]
                self._send_data({"ok": True, "data": cm.load_chat_log(target)})
                return

            # files/index.json
            if path == "/__cache/files":
                self._send_data({"ok": True, "data": cm.load_files_index()})
                return

            if path == "/__cache/meta":
                self._send_data({"ok": True, "data": cm.load_meta()})
                return

            if path == "/__cache/known":
                self._send_data({"ok": True, "data": cm.load_known()})
                return

            # compat: старый dialogs API
            if path == "/__cache/dialogs":
                self._send_data({"ok": True, "data": cm.load_dialogs()})
                return

            self._send_data({"ok": False, "error": "not found"}, 404)
            return

        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path

        if path == "/__session":
            try:
                data = self._parse_json_body()
                tmp = SESSION_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False)
                os.replace(tmp, SESSION_FILE)
                self._send_data({"ok": True})
            except Exception as exc:
                self._send_data({"ok": False, "error": str(exc)}, 400)
            return

        # ---- Cache API ----
        if path.startswith("/__cache/"):
            user = self._require_user()
            if not user:
                self._send_data({"ok": False, "error": "unauthorized"}, 401)
                return
            cm = get_cache_manager(user)

            try:
                data = self._parse_json_body()
            except Exception as exc:
                log_line(f"[cache] JSON parse error: {exc}")
                self._send_data({"ok": False, "error": "invalid json"}, 400)
                return

            try:
                log_line(f"[cache] POST {path} user={user} data_keys={_safe_keys(data)}")
                # data/groups.json — полная замена групп
                if path == "/__cache/groups":
                    cm.save_groups(data)
                    cm.save_meta()
                    self._send_data({"ok": True})
                    return

                # data/messages.json — полная замена прямых сообщений
                if path == "/__cache/messages":
                    cm.save_all_direct(data)
                    self._send_data({"ok": True})
                    return

                # data/messages.json — добавить одно сообщение в ЛС
                if path == "/__cache/messages/direct/append":
                    peer = data.get("peer")
                    msg = data.get("message")
                    log_line(f"[cache] append direct: peer={peer}, msg_keys={_safe_keys(msg)}")
                    if peer and msg:
                        cm.append_direct_message(peer, msg)
                    self._send_data({"ok": True})
                    return

                # data/groups.json — добавить одно сообщение в группу
                if path == "/__cache/messages/group/append":
                    name = data.get("name")
                    msg = data.get("message")
                    log_line(f"[cache] append group: name={name}, msg_keys={_safe_keys(msg)}")
                    if name and msg:
                        cm.append_group_message(name, msg)
                    self._send_data({"ok": True})
                    return

                # files/index.json
                if path == "/__cache/files":
                    cm.save_files_index(data)
                    self._send_data({"ok": True})
                    return

                if path == "/__cache/known":
                    cm.save_known(data)
                    self._send_data({"ok": True})
                    return

                # compat: старый dialogs API
                if path == "/__cache/dialogs":
                    cm.save_dialogs(data)
                    cm.save_meta()
                    self._send_data({"ok": True})
                    return

                # Старый API: полная замена сообщений peer — POST
                if path.startswith("/__cache/messages/direct/") and self.command == "POST":
                    peer = path.split("/__cache/messages/direct/")[1]
                    try:
                        if isinstance(data, list):
                            messages = data
                        elif isinstance(data, dict) and "messages" in data:
                            messages = data["messages"]
                        else:
                            messages = []
                        all_direct = cm.load_all_direct()
                        all_direct[_conv_key(user, peer)] = messages
                        cm.save_all_direct(all_direct)
                        self._send_data({"ok": True})
                    except Exception as exc:
                        log_line(f"[cache] POST direct messages replace error: {exc}")
                        self._send_data({"ok": False, "error": "internal error"}, 500)
                    return

                # Старый API: полная замена сообщений группы — POST
                if path.startswith("/__cache/messages/group/") and self.command == "POST":
                    name = path.split("/__cache/messages/group/")[1]
                    try:
                        if isinstance(data, list):
                            messages = data
                        elif isinstance(data, dict) and "messages" in data:
                            messages = data["messages"]
                        else:
                            messages = []
                        groups = cm.load_groups()
                        for g in groups:
                            if g.get("name") == name:
                                g["messages"] = messages
                                break
                        cm.save_groups(groups)
                        self._send_data({"ok": True})
                    except Exception as exc:
                        log_line(f"[cache] POST group messages replace error: {exc}")
                        self._send_data({"ok": False, "error": "internal error"}, 500)
                    return

                if path == "/__cache/clear":
                    cm.clear()
                    _cache_manager = None
                    self._send_data({"ok": True})
                    return

                self._send_data({"ok": False, "error": "not found"}, 404)
                return

            except Exception as exc:
                log_line(f"[cache] handler error: {exc}")
                self._send_data({"ok": False, "error": "internal error"}, 500)
                return

        super().do_POST()


def serve_web(host: str = "127.0.0.1", port: int = 0):
    """Поднимает статический сервер с папкой web/.

    port=0 — свободный порт выбирает система.
    """
    handler = functools.partial(QuietHandler, directory=WEB_DIR)
    httpd = http.server.ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]


# ===========================================================================
#  Окно
# ===========================================================================
def open_window(url: str, width: int = 1280, height: int = 860):
    """Открывает интерфейс в отдельном окне приложения."""
    browser = find_browser()
    if not browser:
        print("  Edge или Chrome не найдены — открываю в обычном браузере.")
        import webbrowser
        webbrowser.open(url)
        return None

    cmd = [
        browser,
        f"--app={url}",
        f"--window-size={width},{height}",
        f"--user-data-dir={PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,MediaRouter",
    ]
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(cmd, creationflags=flags)


def hidden_console() -> dict:
    """Флаги дочернего процесса, чтобы не мигало чёрное окно консоли."""
    if os.name != "nt":
        return {}
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        "startupinfo": info,
    }


def app_window_alive() -> bool:
    """Живо ли окно приложения.

    Edge/Chrome часто передают --app уже запущенному браузеру: процесс,
    который мы создали, тут же завершается, а окно остаётся. Waiting на нём
    закрывало бы сервер интерфейса. Поэтому смотрим на выделенный профиль —
    все процессы этого окна живут с ним.
    """
    if os.name != "nt":
        return True
    try:
        ps = (
            "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' OR "
            "Name='chrome.exe'\" | Where-Object { $_.CommandLine -like '*"
            + PROFILE_DIR + "*' } | Measure-Object | "
            "Select-Object -ExpandProperty Count"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=8,
            **hidden_console(),
        )
        return int((result.stdout or "0").strip() or 0) > 0
    except Exception:
        # Не смогли проверить — лучше оставить сервер живым.
        return True


def wait_app_window() -> None:
    """Ждём появления и закрытия окна приложения."""
    deadline = time.time() + 25
    while time.time() < deadline:
        if app_window_alive():
            break
        time.sleep(1)
    try:
        while app_window_alive():
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    """Настоящее нативное окно через pywebview (если пакет установлен)."""
    try:
        import webview  # type: ignore
    except Exception:
        return False
    try:
        webview.create_window(title, url, width=1280, height=860, min_size=(720, 520))
        webview.start()
        return True
    except Exception as exc:
        print(f"  pywebview не смог открыть окно: {exc}")
        return False


# ===========================================================================
#  Сервер мессенджера
# ===========================================================================
def start_api_server(api: str) -> subprocess.Popen | None:
    """Запускает Server/run.py, если сервер ещё не отвечает."""
    if api_alive(api):
        return None
    if not os.path.isfile(os.path.join(SERVER_DIR, "run.py")):
        print(f"  не найден {os.path.join(SERVER_DIR, 'run.py')} — сервер не поднят")
        return None
    print("  сервер мессенджера не отвечает — запускаю его...")
    cmd = [sys.executable, "-u", os.path.join(SERVER_DIR, "run.py")]
    return subprocess.Popen(cmd, cwd=SERVER_DIR)


# ===========================================================================
#  main
# ===========================================================================
def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="MeowMess — настольное приложение")
    parser.add_argument("--port", type=int, default=0,
                        help="порт локального сервера интерфейса (0 — свободный)")
    parser.add_argument("--api", default=DEFAULT_API,
                        help="адрес сервера мессенджера")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=860)
    parser.add_argument("--no-window", action="store_true",
                        help="не открывать окно, только сервер интерфейса")
    parser.add_argument("--no-server", action="store_true",
                        help="не запускать сервер мессенджера")
    parser.add_argument("--native", action="store_true",
                        help="только нативное окно pywebview (без браузера)")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    if sys.platform == "win32":
        try:
            if sys.stdout is None:
                sys.stdout = open(os.devnull, "w", encoding="utf-8")
            else:
                sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    args = parse_args(argv)
    api = args.api.rstrip("/")

    if FROZEN:
        log_path = os.path.join(BASE_DIR, "meowmess-launcher.log")
        try:
            open(log_path, "w", encoding="utf-8").close()
        except Exception:
            pass

    if not os.path.isdir(WEB_DIR):
        log_line(f"  не найдена папка интерфейса: {WEB_DIR}")
        return 1

    api_proc = None
    if not args.no_server and os.path.isfile(os.path.join(SERVER_DIR, "run.py")):
        api_proc = start_api_server(api)
        if api_proc is not None:
            for _ in range(40):
                if api_alive(api, timeout=1.0):
                    break
                time.sleep(0.5)

    httpd, port = serve_web(port=args.port)

    # Ждём, пока сервер начнёт принимать соединения (важно для frozen EXE)
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=0.5) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.05)

    if FROZEN:
        # В exe нет файлов сервера рядом — пусть веб-клиент сам выберет
        # локальный сервер (если он запущен) или постоянный публичный адрес.
        url = f"http://127.0.0.1:{port}/"
    else:
        url = f"http://127.0.0.1:{port}/" + "?" + urllib.parse.urlencode({"api": api})

    log_line("=" * 64)
    log_line("  MeowMess — настольное приложение")
    log_line("=" * 64)
    log_line(f"  интерфейс   : {url}")
    if FROZEN:
        log_line("  сервер      : определяется интерфейсом (локальный или постоянный)")
    else:
        log_line(f"  сервер      : {api}" + ("" if api_alive(api) else "  (не отвечает)"))
    log_line("  Закрой окно или нажми Ctrl+C, чтобы выйти.")
    log_line("=" * 64)

    if args.no_window:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    elif args.native and open_native_window(url):
        pass
    else:
        open_window(url, args.width, args.height)
        wait_app_window()

    httpd.shutdown()
    httpd.server_close()
    if api_proc is not None and api_proc.poll() is None:
        try:
            api_proc.terminate()
            api_proc.wait(timeout=5)
        except Exception:
            pass
    log_line("\n  закрыто.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
