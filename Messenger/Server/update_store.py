# -*- coding: utf-8 -*-
"""Хранилище файла обновления настольного клиента.

Сервер отдаёт две публичные точки:

* ``GET /api/update`` — версия, размер и SHA-256 клиента;
* ``GET /api/update/download`` — сам ``MeowMess.exe``.

Манифест и EXE лежат в ``Messenger/Server/updates/``. Готовый EXE не попадает
в Git: его собирает клиент, а затем копирует ``publish_update.py`` вместе с
манифестом. Перед выдачей сервер сверяет размер и хеш файла, поэтому старый
или повреждённый бинарник не будет ошибочно предложен как обновление.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPDATE_DIR = os.path.join(BASE_DIR, "updates")
MANIFEST_FILE = os.path.join(UPDATE_DIR, "manifest.json")
MAX_UPDATE_SIZE = 150 * 1024 * 1024

_VERSION_RE = re.compile(r"^\s*v?\d+(?:\.\d+){0,3}\s*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_FILE_RE = re.compile(r"^[A-Za-z0-9._-]+\.exe$")


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class UpdateStore:
    """Читает и проверяет локальный пакет обновления."""

    def __init__(self, directory: Optional[str] = None) -> None:
        self.directory = os.path.abspath(directory or UPDATE_DIR)
        self.manifest_path = os.path.join(self.directory, "manifest.json")

    def _read_manifest(self) -> Dict[str, Any]:
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return {}
        except Exception as exc:
            return {"_error": f"не удалось прочитать манифест: {exc}"}
        return data if isinstance(data, dict) else {"_error": "манифест должен быть объектом"}

    def _package_path(self, filename: str) -> Optional[str]:
        # Имя файла задаётся локальным манифестом, но не должно позволять выйти
        # из папки updates через ``..`` или абсолютный путь.
        safe = os.path.basename(str(filename or "").strip())
        if not safe or safe in (".", ".."):
            return None
        path = os.path.abspath(os.path.join(self.directory, safe))
        try:
            if os.path.commonpath([self.directory, path]) != self.directory:
                return None
        except ValueError:
            return None
        return path

    def metadata(self) -> Dict[str, Any]:
        """Возвращает публичные метаданные или описание ошибки."""
        manifest = self._read_manifest()
        error = str(manifest.get("_error") or "")
        if error:
            return {"ok": False, "error": "update_unavailable", "detail": error}
        if not manifest:
            return {
                "ok": False,
                "error": "update_unavailable",
                "detail": "на сервере пока нет файла обновления",
            }

        version = str(manifest.get("version") or "").strip()
        filename = str(manifest.get("file") or "MeowMess.exe").strip()
        expected_hash = str(manifest.get("sha256") or "").strip().lower()
        try:
            expected_size = int(manifest.get("size") or 0)
        except (TypeError, ValueError):
            expected_size = 0

        if not _VERSION_RE.match(version):
            return {"ok": False, "error": "update_invalid",
                    "detail": "некорректная версия в манифесте обновления"}
        if not _SHA256_RE.match(expected_hash):
            return {"ok": False, "error": "update_invalid",
                    "detail": "некорректная SHA-256 в манифесте обновления"}
        if not _FILE_RE.match(filename):
            return {"ok": False, "error": "update_invalid",
                    "detail": "небезопасное имя файла обновления"}
        if expected_size <= 0 or expected_size > MAX_UPDATE_SIZE:
            return {"ok": False, "error": "update_invalid",
                    "detail": "некорректный размер файла обновления"}

        path = self._package_path(filename)
        if not path:
            return {"ok": False, "error": "update_invalid",
                    "detail": "небезопасное имя файла обновления"}
        if not os.path.isfile(path):
            return {"ok": False, "error": "update_unavailable",
                    "detail": "файл обновления не найден на сервере"}
        try:
            actual_size = os.path.getsize(path)
            if actual_size != expected_size:
                return {"ok": False, "error": "update_invalid",
                        "detail": "размер файла обновления не совпадает с манифестом"}
            actual_hash = sha256_file(path)
        except OSError as exc:
            return {"ok": False, "error": "update_unavailable",
                    "detail": f"не удалось проверить файл обновления: {exc}"}
        if actual_hash != expected_hash:
            return {"ok": False, "error": "update_invalid",
                    "detail": "контрольная сумма файла обновления не совпадает"}

        return {
            "ok": True,
            "version": version,
            "url": "/api/update/download",
            "file": os.path.basename(filename),
            "sha256": expected_hash,
            "size": expected_size,
            "notes": str(manifest.get("notes") or ""),
            "published_at": str(manifest.get("published_at") or ""),
        }

    def download(self) -> Tuple[Optional[str], Dict[str, Any]]:
        """Возвращает путь к проверенному EXE и метаданные."""
        metadata = self.metadata()
        if not metadata.get("ok"):
            return None, metadata
        manifest = self._read_manifest()
        path = self._package_path(str(manifest.get("file") or "MeowMess.exe"))
        if not path or not os.path.isfile(path):
            return None, {
                "ok": False,
                "error": "update_unavailable",
                "detail": "файл обновления не найден на сервере",
            }
        return path, metadata


def publish(executable: str, version: str, notes: str = "",
            directory: Optional[str] = None) -> Dict[str, Any]:
    """Копирует EXE в папку сервера и атомарно создаёт манифест."""
    source = os.path.abspath(executable)
    target_dir = os.path.abspath(directory or UPDATE_DIR)
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Не найден MeowMess.exe: {source}")
    if not _VERSION_RE.match(str(version or "").strip()):
        raise ValueError("Некорректная версия обновления")
    size = os.path.getsize(source)
    if size < 1024 or size > MAX_UPDATE_SIZE:
        raise ValueError("Размер EXE находится за допустимыми пределами")
    with open(source, "rb") as fh:
        if fh.read(2) != b"MZ":
            raise ValueError("Файл обновления не является Windows EXE")

    os.makedirs(target_dir, exist_ok=True)
    target = os.path.join(target_dir, "MeowMess.exe")
    staged = target + ".new"
    shutil.copy2(source, staged)
    os.replace(staged, target)

    payload = {
        "version": str(version).strip(),
        "file": "MeowMess.exe",
        "sha256": sha256_file(target),
        "size": size,
        "published_at": _now_iso(),
        "notes": str(notes or "").strip(),
    }
    manifest_path = os.path.join(target_dir, "manifest.json")
    tmp = manifest_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, manifest_path)
    return payload
