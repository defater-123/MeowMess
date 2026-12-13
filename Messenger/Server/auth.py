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
import secrets
import time
from typing import Dict, Optional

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
    """Простые in-memory сессии: token -> (user, ttl)."""

    def __init__(self, ttl: int = SESSION_TTL) -> None:
        self._sessions: Dict[str, tuple] = {}
        self._ttl = ttl

    def issue(self, user: str) -> str:
        token = secrets.token_urlsafe(32)
        self._sessions[token] = (user, time.time() + self._ttl)
        return token

    def resolve(self, token: str) -> Optional[str]:
        if not token:
            return None
        entry = self._sessions.get(token)
        if not entry:
            return None
        user, expires = entry
        if expires < time.time():
            self._sessions.pop(token, None)
            return None
        return user

    def revoke(self, token: str) -> None:
        self._sessions.pop(token, None)

    def cleanup(self) -> None:
        now = time.time()
        for token, (_, expires) in list(self._sessions.items()):
            if expires < now:
                self._sessions.pop(token, None)
