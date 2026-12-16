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
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FILES_DIR = os.path.join(BASE_DIR, "cloude", "files")
INDEX_FILE = os.path.join(FILES_DIR, "index.json")

MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 МБ на файл
MAX_AVATAR_SIZE = 5 * 1024 * 1024  # 5 МБ на аватар группы

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ACTIVE_TYPES = {
    "text/html", "application/xhtml+xml", "image/svg+xml",
    "text/xml", "application/xml", "text/javascript",
    "application/javascript", "application/ecmascript",
}
_SAFE_IMAGE_TYPES = {
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp",
}


def safe_name(name: str) -> str:
    """Убираем только символы, запрещённые в именах файлов Windows."""
    cleaned = _UNSAFE.sub("_", str(name or "unknown")).strip(" .")
    return (cleaned or "file")[:120]


def sniff_image_type(data: bytes) -> str:
    """Определяет реальный растровый формат по сигнатуре файла.

    SVG не принимается: это активный документ, а не безопасная картинка.
    """
    raw = bytes(data[:32])
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"BM"):
        return "image/bmp"
    return ""


def is_image(content_type: str, filename: str) -> bool:
    """Картинкой считается только файл с подтверждённым растровым MIME."""
    ctype = str(content_type or "").lower().split(";", 1)[0].strip()
    return ctype in _SAFE_IMAGE_TYPES


def safe_content_type(content_type: str, filename: str, data: bytes = b"") -> str:
    """Не позволяет выдавать активные HTML/SVG-файлы как исполняемый контент.

    MIME-тип, присланный клиентом, не считается доказательством: изображением
    файл становится только после проверки сигнатуры. Иначе HTML, названный
    ``photo.png``, получил бы ``image/png`` и inline-режим отображения.
    """
    supplied = str(content_type or "").lower().split(";", 1)[0].strip()
    guessed = mimetypes.guess_type(str(filename or ""))[0] or ""
    sniffed = sniff_image_type(data)
    if sniffed:
        return sniffed
    if supplied in _ACTIVE_TYPES or guessed in _ACTIVE_TYPES:
        return "application/octet-stream"
    if supplied in _SAFE_IMAGE_TYPES or guessed in _SAFE_IMAGE_TYPES:
        return "application/octet-stream"
    if supplied.startswith("image/svg+xml"):
        return "application/octet-stream"
    return supplied or guessed or "application/octet-stream"


class FileStore:
    def __init__(self) -> None:
        os.makedirs(FILES_DIR, exist_ok=True)
        self._lock = threading.Lock()
        self.index_error = ""
        self.index: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        if not os.path.exists(INDEX_FILE):
            return {"files": {}}
        try:
            with open(INDEX_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("files"), dict):
                return data
            raise ValueError("нет раздела files")
        except Exception as exc:
            # Не перезаписываем повреждённый индекс пустым: иначе все записи
            # о физически существующих файлах будут потеряны.
            self.index_error = str(exc)
            broken = f"{INDEX_FILE}.broken-{os.getpid()}"
            try:
                os.replace(INDEX_FILE, broken)
            except OSError:
                pass
            print(f"[files] индекс повреждён ({exc}). Копия: {broken}. "
                  f"Загрузка новых файлов запрещена.")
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
        if self.index_error:
            raise ValueError(f"индекс вложений повреждён: {self.index_error}")
        if not data:
            raise ValueError("пустой файл")
        if len(data) > MAX_FILE_SIZE:
            raise ValueError("файл больше 25 МБ")
        file_id = uuid.uuid4().hex
        original = safe_name(filename)
        stored = f"{file_id}_{original}"
        ctype = safe_content_type(content_type, original, data)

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
                "pending": True,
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

    def listed(self, target: str = "", limit: int = 100,
               owner: str = "") -> List[Dict[str, Any]]:
        with self._lock:
            # Загруженные, но не отправленные файлы видны только загрузившему:
            # остальным они не должны попадаться в списке вложений чата.
            items = [
                i for i in self.index["files"].values()
                if not i.get("pending") or
                (owner and str(i.get("owner", "")).lower() == str(owner).lower())
            ]
        if target:
            items = [i for i in items if i.get("target") == target]
        items.sort(key=lambda i: i.get("time", ""), reverse=True)
        return items[:max(1, min(int(limit or 100), 500))]

    def delete(self, file_id: str, owner: str = "") -> bool:
        """Удаляет файл и его запись из индекса."""
        file_id = str(file_id)
        with self._lock:
            info = self.index["files"].get(file_id)
            if not info:
                return False
            if owner and str(info.get("owner", "")).lower() != str(owner).lower():
                return False
            self.index["files"].pop(file_id, None)
            path = os.path.join(FILES_DIR, str(info.get("file", "")))
            try:
                if path and os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass
            self._save_index()
            return True

    def retarget(self, file_id: str, target: str) -> bool:
        """Переносит привязку файла к другому чату (например, после rename)."""
        file_id = str(file_id)
        with self._lock:
            info = self.index["files"].get(file_id)
            if not info:
                return False
            info["target"] = str(target or "")
            self._save_index()
            return True

    def retarget_prefix(self, old_prefix: str, new_prefix: str) -> int:
        """Переносит все файлы одного чата на новое имя группы."""
        old_prefix = str(old_prefix or "").lower()
        new_prefix = str(new_prefix or "")
        changed = 0
        with self._lock:
            for info in self.index["files"].values():
                target = str(info.get("target", ""))
                if target.lower() == old_prefix or target.lower().startswith(old_prefix + "/"):
                    info["target"] = new_prefix + target[len(old_prefix):]
                    changed += 1
            if changed:
                self._save_index()
        return changed

    def mark_attached(self, file_id: str) -> bool:
        """Отмечает файл как отправленный сообщением или аватаром."""
        with self._lock:
            info = self.index["files"].get(str(file_id))
            if not info:
                return False
            if info.get("pending"):
                info["pending"] = False
                info["attached_at"] = datetime.now(
                    __import__("datetime").timezone.utc).astimezone().isoformat(timespec="seconds")
                self._save_index()
            return True

    def migrate_targets(self, mapping: Dict[str, str]) -> int:
        """Приводит старые target-значения к каноническим."""
        changed = 0
        with self._lock:
            for file_id, target in mapping.items():
                info = self.index["files"].get(str(file_id))
                if info and info.get("target") != target:
                    info["target"] = target
                    changed += 1
            if changed:
                self._save_index()
        return changed

    def gc_pending(self, max_age: float = 86400.0) -> int:
        """Удаляет файлы, загруженные, но так и не отправленные."""
        removed = 0
        now = time.time()
        with self._lock:
            for file_id, info in list(self.index["files"].items()):
                if not info.get("pending"):
                    continue
                try:
                    stamp = datetime.fromisoformat(str(info.get("time", ""))).timestamp()
                except (ValueError, TypeError):
                    stamp = 0
                if stamp and now - stamp < max_age:
                    continue
                path = os.path.join(FILES_DIR, str(info.get("file", "")))
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                except OSError:
                    pass
                self.index["files"].pop(file_id, None)
                removed += 1
            if removed:
                self._save_index()
        return removed
