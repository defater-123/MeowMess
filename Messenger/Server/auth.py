# -*- coding: utf-8 -*-
"""
Пароли и токены.

Пароль НИКОГДА не хранится в открытом виде. В users.json лежит только
PBKDF2-HMAC-SHA256 с индивидуальной солью:

    pbkdf2_sha256$200000$<salt>$<hex-digest>

Клиент может:
  1) прислать пароль как есть (обязательно через HTTPS — туннели дают HTTPS);
  2) заранее посчитать хеш у себя и прислать строку с префиксом "pbkdf2_sha256$"
     — тогда сервер сравнит хеши напрямую, не имея пароля в руках.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import Dict, Optional

from storage import read_json_file, write_json_file

ALGO = "pbkdf2_sha256"
ITERATIONS = 200_000
SESSION_TTL = 60 * 60 * 12  # 12 часов


def hash_password(password: str, salt: Optional[str] = None,
                  iterations: int = ITERATIONS) -> str:
    """Хеширует пароль в формат pbkdf2_sha256$iterations$salt$digest."""
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        str(password).encode("utf-8"),
        salt.encode("utf-8"),
        int(iterations),
    )
    return f"{ALGO}${iterations}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Сверяет присланный пароль с сохранённым хешем."""
    if not stored or not isinstance(stored, str):
        return False
    try:
        algo, iterations, salt, digest = stored.split("$", 3)
    except ValueError:
        return False
    if algo != ALGO:
        return False
    try:
        iterations_int = int(iterations)
    except ValueError:
        return False
    calc = hashlib.pbkdf2_hmac(
        "sha256",
        str(password).encode("utf-8"),
        salt.encode("utf-8"),
        iterations_int,
    )
    return hmac.compare_digest(calc.hex(), digest)


def is_prehashed(value: str) -> bool:
    """Клиент прислал уже готовый хеш (а не сам пароль)."""
    return isinstance(value, str) and value.startswith(f"{ALGO}$")


def verify_prehashed(candidate_hash: str, stored: str) -> bool:
    """Сравнивает присланный готовый хеш с сохранённым (постоянное время)."""
    if not stored or not isinstance(stored, str):
        return False
    return hmac.compare_digest(str(candidate_hash), str(stored))


class SessionStore:
    """Сессии token -> (user, ttl), сохраняемые в JSON-файле.

    Хранение на диске нужно, чтобы вход клиента не слетал после перезапуска
    сервера. Пароли при этом по-прежнему не сохраняются: клиент держит только
    bearer-токен, который можно отозвать и у которого есть срок действия.
    """

    def __init__(self, ttl: int = SESSION_TTL, path: Optional[str] = None) -> None:
        self._sessions: Dict[str, tuple] = {}
        self._ttl = max(0, int(ttl))
        self._path = path
        self._lock = threading.RLock()
        self._load()

    @property
    def expires_in(self) -> int:
        """TTL нового токена в секундах."""
        return self._ttl

    def _load(self) -> None:
        if not self._path:
            return
        payload = read_json_file(self._path, {}) or {}
        raw = payload.get("sessions", {}) if isinstance(payload, dict) else {}
        if not isinstance(raw, dict):
            return
        now = time.time()
        with self._lock:
            for token, entry in raw.items():
                try:
                    user = str(entry[0])
                    expires = float(entry[1])
                except (KeyError, TypeError, ValueError, IndexError):
                    continue
                if user and expires > now:
                    self._sessions[str(token)] = (user, expires)

    def _save(self) -> None:
        if not self._path:
            return
        payload = {
            "version": 1,
            "sessions": {
                token: [user, expires]
                for token, (user, expires) in self._sessions.items()
            },
        }
        write_json_file(self._path, payload)
        try:
            # На POSIX токены не должны быть доступны другим пользователям.
            os.chmod(self._path, 0o600)
        except OSError:
            pass

    def issue(self, user: str) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = time.time()
            expired = [key for key, (_, expires) in self._sessions.items() if expires <= now]
            for key in expired:
                self._sessions.pop(key, None)
            self._sessions[token] = (str(user), now + self._ttl)
            self._save()
        return token

    def resolve(self, token: str) -> Optional[str]:
        if not token:
            return None
        with self._lock:
            entry = self._sessions.get(token)
            if not entry:
                return None
            user, expires = entry
            if expires <= time.time():
                self._sessions.pop(token, None)
                self._save()
                return None
            return user

    def revoke(self, token: str) -> bool:
        """Отзывает токен. Возвращает False, если его уже не было."""
        if not token:
            return False
        with self._lock:
            if self._sessions.pop(token, None) is None:
                return False
            self._save()
            return True

    def cleanup(self) -> None:
        now = time.time()
        with self._lock:
            expired = [
                token for token, (_, expires) in self._sessions.items()
                if expires <= now
            ]
            for token in expired:
                self._sessions.pop(token, None)
            if expired:
                self._save()
