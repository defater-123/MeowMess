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
from typing import Any, Dict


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


def write_json_file(path: str, payload: Any) -> None:
    """Записывает произвольный JSON (например, server.json с публичным адресом)."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def read_json_file(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return default
