# -*- coding: utf-8 -*-
"""
MeowMess · настольное приложение.

Поднимает локальный сервер с веб-интерфейсом и открывает его в отдельном
окне приложения (Edge/Chrome в режиме --app).

    py desktop.py                 # окно + локальный сервер интерфейса
    py desktop.py --port 8765     # другой порт для интерфейса
    py desktop.py --api http://127.0.0.1:8080
    py desktop.py --no-window      # только сервер, окно не открывать
    py desktop.py --no-server      # не запускать сервер мессенджера

Если сервер мессенджера на 127.0.0.1:8080 не отвечает, он запускается
автоматически (--no-server отключает это).
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from version import APP_VERSION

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
PUBLIC_API = "https://meowmess-opak6-2026.loca.lt"

# Профиль браузера хранится в LOCALAPPDATA, а не в TEMP: так логин (токен
# в localStorage) сохраняется между перезапусками и обновлениями приложения.
PROFILE_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(),
    "MeowMess", "browser-profile",
)

SESSION_FILE = os.path.join(PROFILE_DIR, "web-session.json")
LEGACY_SESSION_FILE = os.path.join(BASE_DIR, "web-session.json")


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
    for path in [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]:
        if os.path.isfile(path):
            return path
    found = shutil.which("msedge") or shutil.which("chrome")
    return found


# ===========================================================================
#  Локальный сервер интерфейса (только статика + сессия)
# ===========================================================================
SESSION_FILE_PATH = SESSION_FILE
_SESSION_LOCK = threading.Lock()


def _write_session(payload: dict) -> None:
    """Атомарно сохраняет очищенную сессию в профиле приложения."""
    with _SESSION_LOCK:
        os.makedirs(os.path.dirname(SESSION_FILE_PATH), exist_ok=True)
        tmp = SESSION_FILE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, SESSION_FILE_PATH)


def migrate_legacy_session() -> None:
    """Переносит старую web-session.json и удаляет из неё пароль."""
    if os.path.abspath(LEGACY_SESSION_FILE) == os.path.abspath(SESSION_FILE_PATH):
        return
    legacy = None
    try:
        with open(LEGACY_SESSION_FILE, "r", encoding="utf-8") as fh:
            legacy = json.load(fh)
    except Exception:
        legacy = None
    if isinstance(legacy, dict):
        clean = {key: value for key, value in legacy.items() if key != "password"}
        if not os.path.exists(SESSION_FILE_PATH):
            try:
                _write_session(clean)
            except Exception:
                pass
    try:
        if os.path.isfile(LEGACY_SESSION_FILE):
            os.remove(LEGACY_SESSION_FILE)
    except OSError:
        pass


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Отдаёт файлы веб-интерфейса и хранит сессию в web-session.json.
    Больше никакого кэш-API — клиент общается напрямую с /api/* сервера.
    """

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        pass

    def end_headers(self) -> None:
        # EXE часто обновляется на месте. Без запрета кэша браузер мог бы
        # оставить старую версию app.js/api.js и продолжить показывать прежние
        # ошибки даже после успешной пересборки.
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "microphone=(self)")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; connect-src http: https:; "
            "img-src 'self' blob: data: http: https:; "
            "media-src 'self' blob: http: https:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )
        super().end_headers()

    def _send_data(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        if path == "/__session":
            try:
                with open(SESSION_FILE_PATH, "r", encoding="utf-8") as fh:
                    self._send_data(json.load(fh))
            except Exception:
                self._send_data({})
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        if path == "/__session":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8")
                data = json.loads(raw) if raw else {}
                if not isinstance(data, dict):
                    raise ValueError("сессия должна быть объектом")
                data.pop("password", None)
                _write_session(data)
                self._send_data({"ok": True})
            except Exception as exc:
                self._send_data({"ok": False, "error": str(exc)}, 400)
            return
        super().do_POST()


def serve_web(host: str = "127.0.0.1", port: int = 0):
    """Поднимает статический сервер с папкой web/."""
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


def updater_api_candidates(api: str) -> list[str]:
    """Адреса, которые updater проверяет при запуске клиента."""
    candidates: list[str] = []

    def add(value: str) -> None:
        value = str(value or "").strip().rstrip("/")
        if not value:
            return
        if not value.startswith(("http://", "https://")):
            value = "http://" + value
        if value not in candidates:
            candidates.append(value)

    add(api)
    try:
        with open(SESSION_FILE_PATH, "r", encoding="utf-8") as fh:
            session = json.load(fh)
        if isinstance(session, dict):
            add(str(session.get("base") or ""))
    except Exception:
        pass
    add(DEFAULT_API)
    add(PUBLIC_API)
    return candidates


def start_updater(api: str) -> subprocess.Popen | None:
    """Запускает отдельный Updater.exe рядом с настольным клиентом."""
    if FROZEN:
        command = [os.path.join(BASE_DIR, "Updater.exe")]
        target = os.path.abspath(sys.executable)
    else:
        command = [sys.executable, "-u", os.path.join(BASE_DIR, "updater.py")]
        target = os.path.abspath(os.path.join(BASE_DIR, "dist", "MeowMess.exe"))

    if FROZEN and not os.path.isfile(command[0]):
        log_line("  Updater.exe не найден рядом с клиентом — обновление отключено")
        return None

    for candidate in updater_api_candidates(api):
        command.extend(["--api", candidate])
    command.extend([
        "--current-version", APP_VERSION,
        "--client-pid", str(os.getpid()),
        "--target-exe", target,
    ])

    flags = 0
    if os.name == "nt":
        if FROZEN:
            flags = (getattr(subprocess, "DETACHED_PROCESS", 0) |
                     getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        else:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        process = subprocess.Popen(
            command,
            cwd=BASE_DIR,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        log_line(f"  обновлятор запущен (PID {process.pid})")
        return process
    except Exception as exc:
        log_line(f"  не удалось запустить обновлятор: {exc}")
        return None


def app_window_alive() -> bool:
    """Живо ли окно приложения."""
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


# ===========================================================================
#  Сервер мессенджера
# ===========================================================================
def start_api_server(api: str) -> subprocess.Popen | None:
    """Запускает Server/run.py на адресе из --api, если сервер не отвечает."""
    if api_alive(api):
        return None
    if not os.path.isfile(os.path.join(SERVER_DIR, "run.py")):
        print(f"  не найден {os.path.join(SERVER_DIR, 'run.py')} — сервер не поднят")
        return None
    parsed = urllib.parse.urlparse(api)
    host = parsed.hostname or "127.0.0.1"
    if host not in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        print(f"  {api} — удалённый сервер, локальный не запускаю")
        return None
    port = parsed.port or 8080
    print(f"  сервер мессенджера не отвечает — запускаю его на {host}:{port}...")
    cmd = [sys.executable, "-u", os.path.join(SERVER_DIR, "run.py"),
           "--host", host, "--port", str(port)]
    return subprocess.Popen(cmd, cwd=SERVER_DIR)


# ===========================================================================
#  main
# ===========================================================================
def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="MeowMess — настольное приложение")
    parser.add_argument("--port", type=int, default=0,
                        help="порт локального сервера интерфейса (0 — свободный)")
    parser.add_argument("--api", default=None,
                        help="адрес сервера мессенджера (по умолчанию — автоопределение)")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=860)
    parser.add_argument("--no-window", action="store_true",
                        help="не открывать окно, только сервер интерфейса")
    parser.add_argument("--no-server", action="store_true",
                        help="не запускать сервер мессенджера")
    parser.add_argument("--native", action="store_true",
                        help="только нативное окно pywebview (без браузера)")
    parser.add_argument("--no-updater", action="store_true",
                        help="не запускать отдельный обновлятор")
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
    explicit_api = str(args.api or "").strip().rstrip("/")
    if explicit_api and not explicit_api.startswith(("http://", "https://")):
        explicit_api = "http://" + explicit_api
    api = explicit_api or DEFAULT_API
    migrate_legacy_session()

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

    if FROZEN and not explicit_api:
        # Переносимый клиент без явно указанного адреса сам выбирает локальный
        # или публичный сервер. Явный --api всегда имеет приоритет.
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
    else:
        if not args.no_updater:
            start_updater(api)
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