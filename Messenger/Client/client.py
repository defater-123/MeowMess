# -*- coding: utf-8 -*-
"""
MeowMess — консольный мессенджер.

Общая группа ("general") + личные сообщения. Сервер выбирается из списка
адресов: клиент перебирает кандидатов и цепляется к первому живому.

    python client.py                          # сам найдёт сервер
    python client.py --server https://xxx.loca.lt
    python client.py --user Mognul --password 0194POIAFJK092384
    python client.py --group general --local  # только локальный сервер

Команды в чате:
    /msg <ник> <текст>  личное сообщение (или просто "@ник текст")
    /history [ник]      история группы или личной переписки с ником
    /users              кто сейчас в группе
    /server             какой адрес используется
    /raw                показать последнее сообщение в сыром JSON
    /help               список команд
    /quit               выход
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from console import setup_console

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SESSION_FILE = os.path.join(BASE_DIR, "session.json")
SERVERS_FILE = os.path.join(BASE_DIR, "servers.json")
DEFAULT_GROUP = "general"

# Постоянный публичный адрес сервера (закреплённый поддомен localtunnel).
# Он не меняется при перезапуске сервера, поэтому клиент может подключаться
# к нему даже вне локальной сети — без доступа к Server/data/server.json.
PUBLIC_URL = "https://meowmess-opak6-2026.loca.lt"

# ------------------------------------------------------------------ polling
# Через туннель long-polling не работает: localtunnel держит всего пару
# одновременных соединений, и висящий long-poll занимает слот на все 25 секунд.
# Тогда отправка сообщения встаёт в очередь, ждёт 50+ секунд и падает с 502.
# Замеры (2 клиента, 90 с):
#     long-poll 25 с  -> 1-2 ошибки 502, задержка до 53 с
#     long-poll  5 с  -> 2 ошибки 502,  задержка до 55 с
#     short-poll 1 с  -> 0 ошибок,     задержка до 3.3 с
# Поэтому через публичный туннель опрашиваем короткими запросами, а локально
# (127.0.0.1) — обычным long-poll, там задержка мгновенная.
POLL_LONG_WAIT = "25"       # окно ожидания для локального сервера, секунды
POLL_TUNNEL_WAIT = "0"      # через туннель — забираем сразу без ожидания
POLL_TUNNEL_SLEEP = 1.0     # пауза между короткими опросами, секунды


def is_local_url(url: str) -> bool:
    """Локальный ли адрес (без туннеля)?"""
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "[::1]")


# ===========================================================================
#  Работа с JSON API
# ===========================================================================
class Api:
    """Тонкая обёртка над HTTP/JSON.

    Туннели бывают капризными (localtunnel периодически отдаёт 502), поэтому
    запросы повторяются, а перед повтором клиент подхватывает новый публичный
    адрес сервера, если тот переподнял туннель.
    """

    RETRY_CODES = {502, 503, 504}

    def __init__(self, base_url: str, timeout: float = 35.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.token: Optional[str] = None
        # Колбэк на повторный вход: сервер мог перезапуститься и забыть токен.
        self.relogin: Optional[Any] = None
        self._in_relogin = False

    def refresh(self) -> bool:
        """Подхватывает новый адрес, если сервер переподнял туннель."""
        url = server_public_url()
        if url and url.rstrip("/") != self.base_url:
            self.base_url = url.rstrip("/")
            return True
        return False

    def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None,
                 payload: Optional[Dict[str, Any]] = None,
                 timeout: Optional[float] = None,
                 retries: int = 3) -> Tuple[int, Dict[str, Any]]:
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        for attempt in range(retries + 1):
            headers = {
                "bypass-tunnel-reminder": "true",  # иначе localtunnel покажет заглушку
                "serveo-skip-browser-warning": "true",  # interstitial serveo
                "X-Pinggy-No-Screen": "true",  # экран pinggy
                "Accept": "application/json",
                "User-Agent": "MeowMess-console",
            }
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            if data is not None:
                headers["Content-Type"] = "application/json"

            url = self.base_url + path
            if params:
                url += "?" + urlencode({k: v for k, v in params.items() if v is not None})
            req = Request(url, data=data, headers=headers, method=method)
            try:
                with urlopen(req, timeout=timeout or self.timeout) as resp:
                    body = resp.read().decode("utf-8", "replace")
                    return resp.status, (json.loads(body) if body else {})
            except HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                try:
                    parsed = json.loads(body) if body else {}
                except json.JSONDecodeError:
                    parsed = {"raw": body[:400]}
                # Токен протух (сервер перезапустился) — входим заново и повторяем.
                if (exc.code == 401 and self.relogin and not self._in_relogin
                        and parsed.get("error") in ("invalid_token", "unknown_user")):
                    self._in_relogin = True
                    try:
                        self.relogin()
                    finally:
                        self._in_relogin = False
                    continue
                if exc.code in self.RETRY_CODES and attempt < retries:
                    self.refresh()
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return exc.code, parsed
            except (URLError, OSError, TimeoutError) as exc:
                if attempt < retries:
                    self.refresh()
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return 0, {"error": "network", "detail": str(exc)}
            except json.JSONDecodeError:
                return 0, {"error": "bad_json", "detail": "сервер вернул не-JSON"}
        return 0, {"error": "network", "detail": "все попытки исчерпаны"}

    def get(self, path: str, params: Optional[Dict[str, Any]] = None,
            timeout: Optional[float] = None) -> Tuple[int, Dict[str, Any]]:
        return self._request("GET", path, params=params, timeout=timeout)

    def post(self, path: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        return self._request("POST", path, payload=payload)

    def alive(self, timeout: float = 6.0) -> bool:
        """Живой ли сервер.

        Проверяем не только код 200, но и тело ответа: туннели-перехватчики
        (localtunnel/serveo/pinggy) любят отдавать свою HTML-заглушку с кодом
        200. Наш сервер отвечает JSON с "ok": true — только такой ответ
        считаем настоящим MeowMess-сервером.
        """
        status, data = self.get("/health", timeout=timeout)
        if status != 200:
            return False
        if isinstance(data, dict):
            return bool(data.get("ok")) and ("server" in data or "time" in data)
        return False


def read_json(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return default


def write_json(path: str, payload: Any) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def server_public_url() -> Optional[str]:
    """Публичный адрес, который сервер записал в data/server.json.

    Сервер переподнимает туннель при обрыве и пишет новый адрес сюда —
    клиент подхватывает его при следующей неудачной попытке.
    """
    server_json = os.path.join(BASE_DIR, "..", "Server", "data", "server.json")
    return (read_json(server_json, {}) or {}).get("public_url")


# ===========================================================================
#  Ввод с клавиатуры (живой вывод входящих поверх набора текста)
# ===========================================================================
class LineEditor:
    """Читает строку через обычный input().

    Раньше ввод читался собственным циклом на msvcrt (Windows) / termios
    (POSIX) с ручной перерисовкой строки. В части терминалов Windows
    (ConPTY, встроенные терминалы IDE, удалённые консоли) msvcrt.kbhit()
    работает нестабильно: ввод «залипал» после пары символов, не срабатывали
    Backspace и Enter. Системный input() использует штатную обработку строки
    и одинаково работает везде: Backspace, стрелки, вставка и кириллица.

    Входящие сообщения печатаются отдельной строкой — они не сбивают текст,
    который пользователь набирает.
    """

    def __init__(self, prompt: str = "> ") -> None:
        self.prompt = prompt
        self.lock = threading.RLock()
        self.interactive = sys.stdin is not None and sys.stdin.isatty()

    def _write(self, text: str) -> None:
        with self.lock:
            sys.stdout.write(text)
            sys.stdout.flush()

    def notify(self, text: str) -> None:
        """Печатает сообщение из другого потока, не трогая строку ввода."""
        self._write("\n" + text + "\n")

    def say(self, text: str) -> None:
        self._write(text + "\n")

    def readline(self) -> str:
        return input(self.prompt).rstrip("\r\n")


# ===========================================================================
#  Выбор сервера
# ===========================================================================
def candidate_servers(explicit: Optional[str] = None, local_only: bool = False) -> List[str]:
    """Собирает список адресов, которые клиент перебирает по очереди."""
    candidates: List[str] = []

    def add(url: Optional[str]) -> None:
        if not url:
            return
        url = url.strip().rstrip("/")
        if not url:
            return
        if not url.startswith("http://") and not url.startswith("https://"):
            url = "https://" + url
        if url not in candidates:
            candidates.append(url)

    add(explicit)

    if not local_only:
        config = read_json(SERVERS_FILE, {}) or {}
        for item in config.get("servers", []):
            add(item if isinstance(item, str) else item.get("url"))

        # текущий туннель этой машины
        add(server_public_url())

    add("http://127.0.0.1:8080")

    if not local_only:
        # Постоянный адрес — последний в списке: локально быстрее своего,
        # а удалённому клиенту localhost не ответит и он дойдёт сюда.
        add(PUBLIC_URL)
    return candidates


def pick_server(candidates: List[str], editor: LineEditor) -> Optional[Api]:
    """Подключается к первому живому серверу из списка."""
    editor.say("  ищу сервер...")
    for url in candidates:
        api = Api(url)
        if api.alive(timeout=7.0):
            editor.say(f"  сервер: {url}")
            return api
        editor.say(f"  {url} — не отвечает, пробую дальше")
    return None


# ===========================================================================
#  Авторизация
# ===========================================================================
def obtain_credentials(api: Api, user: Optional[str], password: Optional[str]) -> Tuple[str, str, str]:
    """Возвращает (ник, id, пароль). Регистрирует или входит."""
    saved = read_json(SESSION_FILE, {}) or {}
    if not user and saved.get("user"):
        user = saved["user"]
    if not password and saved.get("password"):
        password = saved["password"]

    if not user:
        try:
            user = input("Ник: ").strip()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit(0)
    if not password:
        try:
            password = getpass.getpass("Пароль: ")
        except (EOFError, KeyboardInterrupt):
            raise SystemExit(0)
        except Exception:
            password = input("Пароль: ").strip()

    for _ in range(3):
        status, data = api.post("/api/register", {"user": user, "password": password})
        if status == 200:
            return user, data.get("id", ""), password

        if data.get("error") == "user_exists":
            status, data = api.post("/api/login", {"user": user, "password": password})
            if status == 200:
                api.token = data.get("token")
                return user, data.get("id", ""), password

        print(f"  вход не удался: {data.get('error', status)} — {data.get('detail', '')}")
        try:
            password = getpass.getpass("Пароль ещё раз: ")
        except Exception:
            password = input("Пароль ещё раз: ").strip()

    raise SystemExit("Не удалось войти в сервер.")


def relogin(api: Api, user: str, password: str) -> bool:
    """Повторный вход: токен мог протухнуть после перезапуска сервера."""
    status, data = api.post("/api/login", {"user": user, "password": password})
    if status == 200:
        api.token = data.get("token")
        return True
    return False


def join_group(api: Api, user: str, password: str, group: str) -> bool:
    """Вступает в общую группу, создавая её при необходимости."""
    status, data = api.post("/api/group/join",
                             {"user": user, "password": password, "group": group})
    if status == 200:
        return True
    if data.get("error") == "group_not_found":
        status, data = api.post("/api/group/create",
                                 {"user": user, "password": password, "group": group})
        if status == 200:
            return True
    print(f"  группа '{group}': {data.get('error', status)}")
    return False


# ===========================================================================
#  Чат
# ===========================================================================
class Chat:
    def __init__(self, api: Api, editor: LineEditor, user: str, uid: str,
                 password: str, group: str) -> None:
        self.api = api
        self.editor = editor
        self.user = user
        self.uid = uid
        self.password = password
        self.group = group
        self.running = True
        self.last_raw: Dict[str, Any] = {}
        self.outbox: List[Dict[str, Any]] = []  # сообщения, которые не ушли
        self.outbox_lock = threading.Lock()
        self.thread = threading.Thread(target=self._receiver, daemon=True)

    # ------------------------------------------------------------ приём
    def _poll_mode(self) -> Tuple[str, float]:
        """Как опрашивать сервер: long-poll локально, частый short-poll через туннель.

        Возвращает (окно ожидания, пауза между запросами).
        """
        if is_local_url(self.api.base_url):
            return POLL_LONG_WAIT, 0.0
        return POLL_TUNNEL_WAIT, POLL_TUNNEL_SLEEP

    def _receiver(self) -> None:
        while self.running:
            # Без фильтра message2: приходят и сообщения группы, и личные.
            wait, pause = self._poll_mode()
            status, data = self.api.get(
                "/api/inbox",
                {"user": self.user, "wait": wait},
                timeout=45.0,
            )
            if status != 200:
                time.sleep(2.0)
                continue
            self.flush_outbox()
            for item in data.get("messages", []):
                # Сервер кладёт эхо отправителю в inbox, но мы показали своё
                # сообщение сразу при отправке — второй раз печатать не надо.
                if str(item.get("user", "")).lower() == self.user.lower():
                    continue
                self.last_raw = item
                stamp = datetime.now().strftime("%H:%M:%S")
                kind = str(item.get("message2", "")).split("/", 1)[0].lower()
                label = f"[ЛС] {item.get('user', '?')}" if kind == "user" else item.get("user", "?")
                self.editor.notify(f"[{stamp}] {label}: {item.get('message', '')}")
            if pause:
                time.sleep(pause)

    # ------------------------------------------------------------ отправка
    def send(self, text: str, target: Optional[str] = None) -> None:
        """target=None — в общую группу, иначе личное сообщение этому нику."""
        direct = bool(target)
        envelope = {
            "user": self.user,
            "id": self.uid,
            "password": self.password,
            "message2": f"user/{target}" if direct else f"group/{self.group}",
            "message": text,
            # id отправки: сервер не сохранит сообщение дважды, если клиент
            # повторит запрос после обрыва туннеля.
            "mid": uuid.uuid4().hex,
        }
        status, data = self.api.post("/api/send", envelope)
        if status != 200:
            reason = data.get("error", status)
            # Обрыв связи (5xx/сеть) — message попадёт в очередь и уйдёт позже.
            if status == 0 or status in (500, 502, 503, 504):
                with self.outbox_lock:
                    self.outbox.append(envelope)
                self.editor.say(f"  ! не отправлено ({reason}) — поставлено в очередь, "
                                f"отправлю при восстановлении связи")
            else:
                self.editor.say(f"  ! не отправлено: {reason} {data.get('detail', '')}")
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        label = f"я → {target}" if direct else self.user
        self.editor.notify(f"[{stamp}] {label}: {text}")

    def flush_outbox(self) -> None:
        """Пытается дослать сообщения, застрявшие из-за обрыва туннеля."""
        with self.outbox_lock:
            pending = list(self.outbox)
        for envelope in pending:
            status, data = self.api.post("/api/send", envelope)
            if status == 200:
                with self.outbox_lock:
                    if envelope in self.outbox:
                        self.outbox.remove(envelope)
                stamp = datetime.now().strftime("%H:%M:%S")
                self.editor.notify(f"[{stamp}] дослано: {envelope.get('message', '')}")
            else:
                break  # связь всё ещё плохая — попробуем позже

    # ------------------------------------------------------------ команды
    def open_web(self) -> None:
        """Открывает настольное приложение (веб-интерфейс в отдельном окне)."""
        launcher = os.path.join(BASE_DIR, "desktop.py")
        if not os.path.isfile(launcher):
            self.editor.say("  не найден desktop.py рядом с клиентом")
            return
        try:
            subprocess.Popen([sys.executable, "-u", launcher],
                             cwd=BASE_DIR,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                             if os.name == "nt" else 0)
        except Exception as exc:
            self.editor.say(f"  не удалось открыть окно: {exc}")
            return
        self.editor.say("  настольное приложение запущено (отдельное окно)")

    def command(self, raw: str) -> bool:
        parts = raw.strip().split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        if cmd in ("/quit", "/exit", "/q"):
            return False
        if cmd in ("/help", "/h", "/?"):
            self.editor.say(
                "  /msg <ник> <текст>   личное сообщение (или '@ник текст')\n"
                "  /history [ник]       история группы или личной переписки\n"
                "  /web                 открыть настольное приложение (окно)\n"
                "  /users  /server  /raw  /me  /quit\n"
                "  любой другой текст — сообщение в общую группу"
            )
        elif cmd == "/web":
            self.open_web()
        elif cmd in ("/msg", "/dm", "/m"):
            parts = arg.split(maxsplit=1)
            if len(parts) < 2 or not parts[1].strip():
                self.editor.say("  формат: /msg <ник> <текст>")
            else:
                self.send(parts[1].strip(), target=parts[0].strip())
        elif cmd == "/history":
            nick = arg.strip().split()[0] if arg.strip() else ""
            target = f"user/{nick}" if nick else f"group/{self.group}"
            status, data = self.api.get(
                "/api/history",
                {"user": self.user, "with": target, "limit": "20"},
            )
            if status == 200:
                title = f"личное с {nick}" if nick else f"группа {self.group}"
                self.editor.say(f"  история: {title}")
                for item in data.get("messages", []):
                    stamp = str(item.get("time", ""))[11:19]
                    self.editor.say(f"  [{stamp}] {item.get('user', '?')}: "
                                    f"{item.get('message', '')}")
            else:
                self.editor.say(f"  ! {data.get('error', status)}")
        elif cmd == "/users":
            status, data = self.api.get("/api/groups", {"user": self.user})
            if status == 200:
                for group in data.get("groups", []):
                    if group.get("name") == self.group:
                        self.editor.say("  в группе: " + ", ".join(group.get("members", [])))
                        break
                else:
                    self.editor.say("  группа не найдена")
            else:
                self.editor.say(f"  ! {data.get('error', status)}")
        elif cmd == "/server":
            self.editor.say(f"  {self.api.base_url}  (группа {self.group})")
        elif cmd == "/raw":
            if self.last_raw:
                self.editor.say(json.dumps(self.last_raw, ensure_ascii=False, indent=2))
            else:
                self.editor.say("  пока нет входящих")
        elif cmd == "/me":
            self.editor.say(f"  {self.user} (id {self.uid})")
        elif arg:
            self.send(arg)
        return True

    # -------------------------------------------------------------- цикл
    def run(self) -> None:
        self.thread.start()
        while self.running:
            try:
                line = self.editor.readline()
            except (KeyboardInterrupt, EOFError):
                break
            if not line.strip():
                continue
            if line.strip().startswith("/"):
                if not self.command(line):
                    break
            elif line.strip().startswith("@"):
                parts = line.strip()[1:].split(maxsplit=1)
                if len(parts) == 2 and parts[1].strip():
                    self.send(parts[1].strip(), target=parts[0].strip())
                else:
                    self.editor.say("  формат: @ник текст")
            else:
                self.send(line)
        self.running = False


# ===========================================================================
#  main
# ===========================================================================
def main(argv=None) -> int:
    setup_console()
    parser = argparse.ArgumentParser(description="MeowMess — консольный мессенджер")
    parser.add_argument("--server", default=None, help="адрес сервера (по умолчанию ищется сам)")
    parser.add_argument("--user", default=None, help="ник")
    parser.add_argument("--password", default=None, help="пароль")
    parser.add_argument("--group", default=DEFAULT_GROUP, help="имя общей группы")
    parser.add_argument("--local", action="store_true", help="только локальный сервер")
    parser.add_argument("--list", action="store_true", help="показать список серверов и выйти")
    args = parser.parse_args(argv)

    editor = LineEditor()
    candidates = candidate_servers(args.server, args.local)

    if args.list:
        print("Кандидаты серверов (проверяются по очереди):")
        for url in candidates:
            print(f"  - {url}")
        return 0

    print("=" * 64)
    print("  MeowMess — консольный мессенджер")
    print("=" * 64)

    api = pick_server(candidates, editor)
    if not api:
        print("  Ни один сервер не ответил.")
        print("  Запусти сервер:  python ../Server/run.py")
        print("  Или укажи адрес:  python client.py --server https://xxx.loca.lt")
        return 1

    try:
        user, uid, password = obtain_credentials(api, args.user, args.password)
    except SystemExit as exc:
        if exc.code not in (0, None):
            print(f"  {exc}")
            return 1
        return 0

    status, data = api.post("/api/login", {"user": user, "password": password})
    if status == 200:
        api.token = data.get("token")
        uid = data.get("id", uid)
    # Если сервер перезапустится и забудет токен — клиент войдёт заново сам.
    api.relogin = lambda: relogin(api, user, password)

    if not join_group(api, user, password, args.group):
        print(f"  не удалось войти в группу '{args.group}'")
        return 1

    write_json(SESSION_FILE, {"user": user, "id": uid, "password": password,
                              "server": api.base_url, "group": args.group})

    print("-" * 64)
    print(f"  сервер : {api.base_url}")
    print(f"  ник    : {user} (id {uid})")
    print(f"  группа : {args.group}")
    print("  /help — команды, /msg <ник> <текст> — личное, /quit — выход")
    print("-" * 64)

    chat = Chat(api, editor, user, uid, password, args.group)
    try:
        chat.run()
    except KeyboardInterrupt:
        pass
    finally:
        chat.running = False
        print("\n  выход.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print()
        sys.exit(0)
