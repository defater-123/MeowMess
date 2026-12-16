# -*- coding: utf-8 -*-
"""Фоновый обновлятор настольного клиента MeowMess.

MeowMess.exe запускает Updater.exe рядом с собой и передаёт адреса API,
текущую версию и PID клиента. Updater проверяет ``/api/update``, заранее
скачивает новый EXE и показывает окно с вариантами:

* «Позже» / крестик — обновление установится после закрытия мессенджера;
* «Скачать» — мессенджер закрывается, обновление устанавливается сразу,
  затем клиент запускается заново.

Модуль не требует сторонних пакетов: сеть, SHA-256 и процессы реализованы
стандартной библиотекой Python.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

try:
    from version import APP_VERSION
except ImportError:  # pragma: no cover - запасной путь для отдельного запуска
    APP_VERSION = "0"


APP_NAME = "MeowMess"
MAX_UPDATE_SIZE = 150 * 1024 * 1024
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_API = "http://127.0.0.1:8080"
PUBLIC_API = "https://meowmess-opak6-2026.loca.lt"
USER_AGENT = "MeowMess-Updater/1.0"


def app_data_dir() -> str:
    root = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(root, APP_NAME)


def update_dir() -> str:
    return os.path.join(app_data_dir(), "updates")


def log_path() -> str:
    return os.path.join(app_data_dir(), "updater.log")


def write_log(message: str) -> None:
    try:
        os.makedirs(app_data_dir(), exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path(), "a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except Exception:
        pass


def emit_json(payload: dict) -> None:
    """Выводит диагностический JSON и в консоль, и в updater.log.

    В windowed-сборке ``sys.stdout`` равен None, поэтому обычный ``print``
    завершил бы проверку обновления ошибкой. В этом режиме результат всё равно
    остаётся в логе, а процесс возвращает корректный код завершения.
    """
    text = json.dumps(payload, ensure_ascii=False)
    try:
        if sys.stdout is not None:
            print(text, file=sys.stdout, flush=True)
    except Exception:
        pass
    write_log(text)


def normalize_api(value: str) -> str:
    base = str(value or "").strip()
    if not base:
        base = DEFAULT_API
    if not re.match(r"^https?://", base, re.IGNORECASE):
        base = "http://" + base
    return base.rstrip("/")


def api_candidates(values: Iterable[str]) -> List[str]:
    """Нормализует список адресов и убирает повторы."""
    result: List[str] = []
    for raw in values:
        for item in str(raw or "").split(","):
            candidate = normalize_api(item)
            if candidate and candidate not in result:
                result.append(candidate)
    return result


def saved_session_api() -> str:
    """Читает адрес сервера из постоянной desktop-сессии."""
    path = os.path.join(app_data_dir(), "browser-profile", "web-session.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("base"):
            return normalize_api(str(data["base"]))
    except Exception:
        pass
    return ""


def version_tuple(value: str) -> Tuple[int, ...]:
    """Сравнивает обычные числовые версии 1.2 / 1.2.0 / v1.2.1."""
    match = re.match(r"^\s*v?(\d+(?:\.\d+){0,3})", str(value or ""))
    if not match:
        return (0,)
    parts = [int(part) for part in match.group(1).split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def is_newer(latest: str, current: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def resolve_url(api: str, value: str) -> str:
    url = str(value or "").strip()
    if re.match(r"^https?://", url, re.IGNORECASE):
        return url
    parsed = urllib.parse.urlsplit(normalize_api(api))
    if url.startswith("/"):
        path = url
    else:
        path = parsed.path.rstrip("/") + "/" + url
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


@dataclass
class UpdateInfo:
    version: str
    url: str
    sha256: str = ""
    size: int = 0
    notes: str = ""
    published_at: str = ""
    source_api: str = ""

    @property
    def filename(self) -> str:
        safe_version = re.sub(r"[^A-Za-z0-9._-]+", "_", self.version)
        return f"MeowMess-{safe_version}.exe"


def fetch_update(api: str, timeout: float = 10.0) -> UpdateInfo:
    """Получает манифест обновления с одного сервера."""
    source = normalize_api(api)
    url = source + "/api/update"
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "bypass-tunnel-reminder": "true",
        "serveo-skip-browser-warning": "true",
        "X-Pinggy-No-Screen": "true",
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read(1024 * 1024)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("сервер обновлений вернул некорректный ответ") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        detail = ""
        if isinstance(data, dict):
            detail = str(data.get("detail") or data.get("error") or "")
        raise RuntimeError(detail or "обновление не найдено")
    version = str(data.get("version") or "").strip()
    download_url = str(data.get("url") or "").strip()
    if not version or not download_url:
        raise RuntimeError("в ответе сервера нет версии или ссылки на файл")
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return UpdateInfo(
        version=version,
        url=resolve_url(source, download_url),
        sha256=str(data.get("sha256") or "").strip().lower(),
        size=max(0, size),
        notes=str(data.get("notes") or ""),
        published_at=str(data.get("published_at") or ""),
        source_api=source,
    )


def fetch_best_update(candidates: Sequence[str], timeout: float = 10.0
                      ) -> Tuple[Optional[UpdateInfo], List[str]]:
    """Проверяет несколько серверов и выбирает самую новую версию."""
    found: List[UpdateInfo] = []
    errors: List[str] = []
    for candidate in api_candidates(candidates):
        try:
            found.append(fetch_update(candidate, timeout=timeout))
        except Exception as exc:
            errors.append(f"{candidate}: {exc}")
    if not found:
        return None, errors
    return max(found, key=lambda item: version_tuple(item.version)), errors


def download_update(info: UpdateInfo, destination_dir: str,
                    timeout: float = 180.0) -> str:
    """Скачивает EXE и независимо проверяет размер, SHA-256 и PE/MZ.

    Размер и хеш обязательны: без них сервер не может подтвердить, что
    загружен именно опубликованный файл, и updater не должен доверять
    одному лишь ответу ``Content-Length``.
    """
    if not info.sha256 or not SHA256_RE.match(info.sha256):
        raise RuntimeError("сервер не передал корректный SHA-256 обновления")
    if info.size <= 0 or info.size > MAX_UPDATE_SIZE:
        raise RuntimeError("сервер не передал корректный размер обновления")

    os.makedirs(destination_dir, exist_ok=True)
    final_path = os.path.join(destination_dir, info.filename)
    part_path = final_path + ".part"
    req = urllib.request.Request(info.url, headers={
        "Accept": "application/octet-stream, application/vnd.microsoft.portable-executable",
        "User-Agent": USER_AGENT,
        "bypass-tunnel-reminder": "true",
        "serveo-skip-browser-warning": "true",
        "X-Pinggy-No-Screen": "true",
    })
    digest = hashlib.sha256()
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            length_header = response.headers.get("Content-Length")
            try:
                expected_length = int(length_header or 0)
            except (TypeError, ValueError):
                expected_length = 0
            if expected_length > MAX_UPDATE_SIZE:
                raise RuntimeError("файл обновления слишком большой")
            with open(part_path, "wb") as fh:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_UPDATE_SIZE:
                        raise RuntimeError("файл обновления слишком большой")
                    digest.update(chunk)
                    fh.write(chunk)
        if total < 1024:
            raise RuntimeError("файл обновления пустой или повреждён")
        if total != info.size:
            raise RuntimeError("размер скачанного файла не совпадает с сервером")
        actual_hash = digest.hexdigest()
        if actual_hash != info.sha256:
            raise RuntimeError("контрольная сумма скачанного файла не совпадает")
        with open(part_path, "rb") as fh:
            if fh.read(2) != b"MZ":
                raise RuntimeError("сервер вернул не EXE-файл")
        os.replace(part_path, final_path)
        return final_path
    except Exception:
        try:
            if os.path.isfile(part_path):
                os.remove(part_path)
        except OSError:
            pass
        raise


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_for_process(pid: int, timeout: float = 0.0) -> None:
    """Ждёт завершения процесса.

    ``timeout=0`` означает «ждать без предельного срока». Раньше условие
    ``if deadline`` срабатывало и при нулевом timeout, поэтому ветка «Позже»
    успевала установить обновление, не дождавшись закрытия клиента.
    """
    deadline = time.time() + max(0.0, timeout) if timeout > 0 else 0.0
    while process_alive(pid):
        if deadline and time.time() >= deadline:
            return
        time.sleep(0.5)


def stop_client(pid: int) -> None:
    """Закрывает окно и только затем принудительно завершает клиент."""
    close_profile_window()
    if not process_alive(pid):
        return
    wait_for_process(pid, timeout=5)
    if not process_alive(pid):
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    wait_for_process(pid, timeout=8)


def close_profile_window() -> None:
    """Закрывает только окно MeowMess с его отдельным профилем браузера."""
    if os.name != "nt":
        return
    profile = os.path.join(app_data_dir(), "browser-profile").replace("'", "''")
    script = (
        "$profile='" + profile + "'; "
        "$p=Get-CimInstance Win32_Process | Where-Object { "
        "$_.CommandLine -and $_.CommandLine.Contains($profile) }; "
        "$p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
        "-ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=12, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


def install_downloaded(downloaded: str, target_exe: str,
                       attempts: int = 30) -> None:
    """Атомарно заменяет MeowMess.exe скачанной версией."""
    if not os.path.isfile(downloaded):
        raise RuntimeError("скачанный файл обновления не найден")
    target = os.path.abspath(target_exe)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    staged = target + ".new"
    try:
        shutil.copy2(downloaded, staged)
        last_error = ""
        for _ in range(max(1, attempts)):
            try:
                os.replace(staged, target)
                return
            except OSError as exc:
                last_error = str(exc)
                time.sleep(0.5)
        raise RuntimeError("не удалось заменить клиент: " + last_error)
    finally:
        try:
            if os.path.isfile(staged):
                os.remove(staged)
        except OSError:
            pass


def restart_client(target_exe: str, api: str) -> None:
    if not os.path.isfile(target_exe):
        return
    flags = 0
    if os.name == "nt":
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0) |
                 getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        # Не передаём --api: адрес, выбранный пользователем, хранится в
        # профиле браузера и должен иметь приоритет. Иначе перезапуск после
        # обновления мог бы молча переключить пользователя на другой сервер.
        subprocess.Popen([target_exe],
                         cwd=os.path.dirname(os.path.abspath(target_exe)),
                         creationflags=flags)
    except Exception as exc:
        write_log("не удалось перезапустить клиент: " + str(exc))


def acquire_named_mutex(name: str, wait_seconds: int = 0):
    """Создаёт Windows-мьютекс; ``None`` означает, что он уже занят."""
    if os.name != "nt":
        return object()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.SetLastError.argtypes = [wintypes.DWORD]
    kernel32.SetLastError.restype = None
    # CreateMutexW не очищает LastError, если mutex создан заново. Без явного
    # сброса устаревшее ERROR_ALREADY_EXISTS иногда приводило к выходу
    # обновлятора сразу, ещё до записи в лог.
    kernel32.SetLastError(0)
    handle = kernel32.CreateMutexW(None, True, name)
    if not handle:
        raise RuntimeError("не удалось создать системный мьютекс обновлятора")
    error = ctypes.get_last_error()
    if error == 183:  # ERROR_ALREADY_EXISTS
        if wait_seconds > 0:
            wait_result = kernel32.WaitForSingleObject(handle, wait_seconds * 1000)
            if wait_result in (0, 0x80):
                return handle
        kernel32.CloseHandle(handle)
        return None
    return handle


def release_named_mutex(handle) -> None:
    if handle is None or os.name != "nt":
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.ReleaseMutex.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    try:
        kernel32.ReleaseMutex(handle)
    finally:
        kernel32.CloseHandle(handle)


def acquire_single_instance(client_pid: int):
    """Один updater на каждый процесс клиента."""
    return acquire_named_mutex(f"Local\\MeowMessDesktopUpdater-{int(client_pid)}")


def show_update_window(info: UpdateInfo, current_version: str) -> str:
    """Показывает окно; возвращает ``install`` или ``later``."""
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("Обновление MeowMess")
    root.resizable(False, False)
    root.configure(background="#f4f4ef")
    root.attributes("-topmost", True)

    frame = ttk.Frame(root, padding=24)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="Обновление доступно",
              font=("Segoe UI", 16, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(
        frame,
        text=(f"Установлена версия {current_version}.\n"
              f"Доступна версия {info.version}.\n\n"
              "Новый клиент уже скачан. Нажмите «Скачать», чтобы "
              "перезагрузить мессенджер, или «Позже» — тогда обновление "
              "установится после закрытия мессенджера."),
        wraplength=460, justify="left",
    ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(12, 18))
    if info.notes:
        ttk.Label(frame, text=info.notes[:500], wraplength=460,
                  foreground="#555555").grid(row=2, column=0, columnspan=2, sticky="w")

    result = {"action": "later"}

    def choose(action: str) -> None:
        result["action"] = action
        root.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(22, 0))
    ttk.Button(buttons, text="Позже", command=lambda: choose("later")).grid(
        row=0, column=0, padx=(0, 8))
    ttk.Button(buttons, text="Скачать", command=lambda: choose("install")).grid(
        row=0, column=1)

    root.protocol("WM_DELETE_WINDOW", lambda: choose("later"))
    root.update_idletasks()
    width = root.winfo_reqwidth()
    height = root.winfo_reqheight()
    x = max(0, (root.winfo_screenwidth() - width) // 2)
    y = max(0, (root.winfo_screenheight() - height) // 3)
    root.geometry(f"{width}x{height}+{x}+{y}")
    root.lift()
    root.focus_force()
    root.mainloop()
    return result["action"]


def show_error(message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("MeowMess — обновление", message, parent=root)
        root.destroy()
    except Exception:
        write_log("ошибка: " + message)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Фоновый обновлятор MeowMess")
    parser.add_argument("--api", action="append", default=[],
                        help="адрес API; ключ можно повторить для запасных серверов")
    parser.add_argument("--current-version", default=APP_VERSION)
    parser.add_argument("--client-pid", type=int, default=0)
    parser.add_argument("--target-exe", default="")
    parser.add_argument("--check-only", action="store_true",
                        help="только показать метаданные обновления")
    parser.add_argument("--download-only", action="store_true",
                        help="скачать обновление без открытия окна")
    return parser.parse_args(argv)


def target_executable(explicit: str = "") -> str:
    if explicit:
        return os.path.abspath(explicit)
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(os.path.abspath(sys.executable)),
                            APP_NAME + ".exe")
    return os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "dist", APP_NAME + ".exe"))


def main(argv=None) -> int:
    args = parse_args(argv)
    current = str(args.current_version or APP_VERSION)
    target_exe = target_executable(args.target_exe)

    raw_candidates = list(args.api or [])
    if raw_candidates:
        # Явно переданные адреса уже задают полный набор кандидатов. Это важно
        # для выборочного подключения к серверу и не заставляет ждать публичный
        # туннель, если он недоступен.
        candidates = api_candidates(raw_candidates)
    else:
        raw_candidates = []
        env_api = os.environ.get("MEOWMESS_API", "")
        session_api = saved_session_api()
        if env_api:
            raw_candidates.append(env_api)
        if session_api:
            raw_candidates.append(session_api)
        raw_candidates.extend([DEFAULT_API, PUBLIC_API])
        candidates = api_candidates(raw_candidates)
    if not candidates:
        candidates = [DEFAULT_API]

    mutex = acquire_single_instance(args.client_pid)
    if mutex is None:
        return 0

    try:
        info, errors = fetch_best_update(candidates)
        if info is None:
            write_log("проверка обновления не удалась: " + "; ".join(errors))
            if args.check_only:
                emit_json({"ok": False, "error": "update_unavailable",
                           "details": errors})
                return 1
            return 0

        if args.check_only:
            emit_json({
                "ok": True,
                "current": current,
                "latest": info.version,
                "newer": is_newer(info.version, current),
                "url": info.url,
                "sha256": info.sha256,
                "size": info.size,
                "source": info.source_api,
            })
            return 0
        if not is_newer(info.version, current):
            write_log(f"обновлений нет: установлена {current}, сервер {info.version}")
            return 0

        try:
            downloaded = download_update(info, update_dir())
        except Exception as exc:
            write_log("скачивание обновления не удалось: " + str(exc))
            if args.download_only:
                emit_json({"ok": False, "error": str(exc)})
                return 1
            show_error("Не удалось скачать обновление:\n" + str(exc))
            return 1
        write_log(f"обновление {info.version} скачано: {downloaded}")
        if args.download_only:
            emit_json({"ok": True, "path": downloaded, "version": info.version})
            return 0

        try:
            action = show_update_window(info, current)
        except Exception as exc:
            write_log("не удалось показать окно обновления: " + str(exc))
            action = "later"

        if action == "install":
            stop_client(args.client_pid)
            install_mutex = acquire_named_mutex(
                "Local\\MeowMessDesktopUpdaterInstall", wait_seconds=30)
            if install_mutex is None:
                raise RuntimeError("другая установка обновления ещё выполняется")
            try:
                install_downloaded(downloaded, target_exe)
            finally:
                release_named_mutex(install_mutex)
            write_log(f"обновление {info.version} установлено")
            # Новый клиент должен получить собственный updater, поэтому старый
            # мьютекс освобождаем до запуска нового процесса.
            release_named_mutex(mutex)
            mutex = None
            restart_client(target_exe, info.source_api)
            return 0

        # «Позже» и крестик: ждём закрытия клиента, затем ставим обновление.
        if not args.client_pid:
            write_log("обновление отложено, но PID клиента не задан")
            return 0
        write_log(f"обновление отложено до закрытия клиента PID {args.client_pid}")
        wait_for_process(args.client_pid)
        install_mutex = acquire_named_mutex(
            "Local\\MeowMessDesktopUpdaterInstall", wait_seconds=30)
        if install_mutex is None:
            write_log("не удалось установить отложенное обновление: занят другой процесс")
            return 1
        try:
            install_downloaded(downloaded, target_exe)
        except Exception as exc:
            write_log("отложенная установка не удалась: " + str(exc))
            show_error("Не удалось установить отложенное обновление:\n" + str(exc))
            return 1
        finally:
            release_named_mutex(install_mutex)
        write_log(f"отложенное обновление {info.version} установлено")
        return 0
    except Exception as exc:
        write_log("ошибка обновления: " + str(exc))
        if args.check_only or args.download_only:
            emit_json({"ok": False, "error": str(exc)})
        else:
            show_error("Не удалось обновить MeowMess:\n" + str(exc))
        return 1
    finally:
        if mutex is not None:
            release_named_mutex(mutex)


if __name__ == "__main__":
    sys.exit(main())
