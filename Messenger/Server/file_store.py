# -*- coding: utf-8 -*-
"""
Хранилище вложений MeowMess.

Все файлы из групп и личных чатов лежат в одном месте:

    Messenger/Server/cloude/files/
        <id>_<оригинальное имя>
        index.json        кто, когда и в какой чат отправил

Имена на диске начинаются с уникального id, чтобы не перезаписывать
одноимённые файлы из разных чатов.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import threading
import uuid
from typing import Any, Dict, List

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FILES_DIR = os.path.join(BASE_DIR, "cloude", "files")
INDEX_FILE = os.path.join(FILES_DIR, "index.json")

MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 МБ на файл

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str) -> str:
    """Убираем только символы, запрещённые в именах файлов Windows."""
    cleaned = _UNSAFE.sub("_", str(name or "unknown")).strip(" .")
    return (cleaned or "file")[:120]


def is_image(content_type: str, filename: str) -> bool:
    if str(content_type).lower().startswith("image/"):
        return True
    return os.path.splitext(str(filename).lower())[1] in (
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"
    )


class FileStore:
    def __init__(self) -> None:
        os.makedirs(FILES_DIR, exist_ok=True)
        self._lock = threading.Lock()
        self.index: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        try:
            with open(INDEX_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("files"), dict):
                return data
        except Exception:
            pass
        return {"files": {}}

    def _save_index(self) -> None:
        tmp = INDEX_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.index, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, INDEX_FILE)

    def put(self, filename: str, data: bytes, owner: str, target: str,
            content_type: str = "") -> Dict[str, Any]:
        """Сохраняет файл и возвращает описание для сообщения."""
        if not data:
            raise ValueError("пустой файл")
        if len(data) > MAX_FILE_SIZE:
            raise ValueError("файл больше 25 МБ")
        file_id = uuid.uuid4().hex
        original = safe_name(filename)
        stored = f"{file_id}_{original}"
        guessed = mimetypes.guess_type(original)[0] or "application/octet-stream"
        ctype = content_type or guessed

        with self._lock:
            with open(os.path.join(FILES_DIR, stored), "wb") as fh:
                fh.write(data)
            info = {
                "id": file_id,
                "name": original,
                "file": stored,
                "size": len(data),
                "type": ctype,
                "owner": owner,
                "target": str(target or ""),
                "image": is_image(ctype, original),
                "time": __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc).astimezone().isoformat(timespec="seconds"),
            }
            self.index["files"][file_id] = info
            self._save_index()
        return info

    def get(self, file_id: str) -> Dict[str, Any] | None:
        with self._lock:
            info = self.index["files"].get(str(file_id))
            return dict(info) if info else None

    def path(self, file_id: str) -> str | None:
        info = self.get(file_id)
        if not info:
            return None
        path = os.path.join(FILES_DIR, str(info["file"]))
        return path if os.path.isfile(path) else None

    def listed(self, target: str = "", limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self.index["files"].values())
        if target:
            items = [i for i in items if i.get("target") == target]
        items.sort(key=lambda i: i.get("time", ""), reverse=True)
        return items[:max(1, min(int(limit or 100), 500))]
