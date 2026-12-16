# -*- coding: utf-8 -*-
"""
Хранилище на JSON-файлах с атомарной записью и блокировкой потоков.

Каждая "таблица" (пользователи, группы, сообщения) лежит в своём .json файле
в папке data/. Запись идёт через временный файл + os.replace(), поэтому файл
никогда не остаётся в «полусломанном» состоянии, даже если сервер убьют
посреди записи.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from typing import Any, Dict, Optional

try:  # pragma: no cover - зависит от ОС
    import fcntl
except ImportError:  # Windows
    fcntl = None
try:  # pragma: no cover
    import msvcrt
except ImportError:
    msvcrt = None


# Общая блокировка для всех независимых JSON-файлов. Нужна, когда один и тот же
# файл пишут разные части приложения (например, server.json из туннеля).
_WRITE_LOCK = threading.RLock()


class JSONStore:
    """Потокобезопасная обёртка над одним JSON-файлом."""

    def __init__(self, path: str, default: Any = None) -> None:
        self.path = os.path.abspath(path)
        self._lock = threading.RLock()
        self._default = {} if default is None else default
        self._data: Any = None

    # ------------------------------------------------------------------ read
    def _read(self) -> Any:
        if not os.path.exists(self.path):
            return json.loads(json.dumps(self._default))
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (json.JSONDecodeError, OSError) as exc:
            # Битый файл не роняет сервер: отодвигаем его в .broken и стартуем с дефолта.
            broken = f"{self.path}.broken-{os.getpid()}"
            try:
                shutil.copy2(self.path, broken)
            except OSError:
                pass
            print(f"[storage] не удалось прочитать {self.path}: {exc}. Копия: {broken}")
            return json.loads(json.dumps(self._default))

    @property
    def data(self) -> Any:
        with self._lock:
            if self._data is None:
                self._data = self._read()
            return self._data

    # ----------------------------------------------------------------- write
    def save(self) -> None:
        """Сбрасывает кэш на диск (атомарно)."""
        with self._lock:
            with _WRITE_LOCK:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                tmp = f"{self.path}.tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self._data, fh, ensure_ascii=False, indent=2)
                    fh.write("\n")
                os.replace(tmp, self.path)

    # --------------------------------------------------------------- helpers
    def section(self, key: str) -> Any:
        """Возвращает секцию (список/словарь) внутри корневого объекта."""
        with self._lock:
            root = self.data
            if not isinstance(root, dict):
                root = {}
                self._data = root
            default = self._default.get(key, {}) if isinstance(self._default, dict) else {}
            if key not in root or not isinstance(root[key], type(default)):
                root[key] = json.loads(json.dumps(default))
            return root[key]

    def reload(self) -> None:
        with self._lock:
            self._data = None

    def __repr__(self) -> str:  # pragma: no cover
        return f"<JSONStore {self.path}>"


_PROCESS_LOCKS: Dict[str, "DataDirectoryLock"] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


class DataDirectoryLock:
    """Запрещает двум процессам работать с одной папкой данных.

    JSONStore держит кэш в памяти. Два сервера с одним data-dir перезаписывали
    бы изменения друг друга, даже имея разные порты. Блокировка файла делает
    такой запуск невозможным, а скрытые гонки — исключёнными.
    """

    def __init__(self, directory: str) -> None:
        self.directory = os.path.abspath(directory)
        self.path = os.path.join(self.directory, "server.lock")
        self._fh = None

    @staticmethod
    def _key(directory: str) -> str:
        # realpath закрывает обход блокировки через другой путь/symlink.
        return os.path.normcase(os.path.realpath(os.path.abspath(directory)))

    def acquire(self) -> "DataDirectoryLock":
        key = self._key(self.directory)
        with _PROCESS_LOCKS_GUARD:
            if key in _PROCESS_LOCKS:
                raise RuntimeError(
                    f"папка данных {self.directory} уже используется другим процессом"
                )
            os.makedirs(self.directory, exist_ok=True)
            fh = open(self.path, "a+b")
            try:
                if msvcrt is not None:
                    # msvcrt.locking работает с байтами, поэтому пустой lock-файл
                    # должен содержать хотя бы один байт.
                    fh.seek(0, os.SEEK_END)
                    if fh.tell() == 0:
                        fh.write(b"\0")
                        fh.flush()
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except Exception as exc:
                fh.close()
                raise RuntimeError(
                    f"папка данных {self.directory} уже используется другим процессом"
                ) from exc
            self._fh = fh
            _PROCESS_LOCKS[key] = self
            return self

    def release(self) -> None:
        fh = self._fh
        if fh is None:
            return
        self._fh = None
        with _PROCESS_LOCKS_GUARD:
            try:
                if msvcrt is not None:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            finally:
                try:
                    fh.close()
                except Exception:
                    pass
                _PROCESS_LOCKS.pop(self._key(self.directory), None)


def write_json_file(path: str, payload: Any) -> None:
    """Записывает произвольный JSON (например, server.json с публичным адресом)."""
    absolute = os.path.abspath(path)
    directory = os.path.dirname(absolute)
    with _WRITE_LOCK:
        os.makedirs(directory, exist_ok=True)
        tmp = f"{absolute}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, absolute)


def read_json_file(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return default
