# -*- coding: utf-8 -*-
"""
Зеркальная запись всей переписки в обычные текстовые файлы.

    Messenger/Server/cloude/chat/
        group-general.txt       сообщения группы general
        group-test.txt          сообщения группы test
        direct-mognul~sigma.txt личная переписка Mognul ↔ sigma

При запуске папка пересоздаётся из JSON-базы (полная история), затем каждое
новое сообщение дописывается в конец соответствующего файла. Файлы можно
открыть в любом текстовом редакторе — это просто плоский текст.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Dict
from urllib.parse import quote

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHAT_DIR = os.path.join(BASE_DIR, "cloude", "chat")

# Компоненты имени кодируются, а не заменяются произвольным символом: иначе
# ``a-b+c`` и ``a+b-c`` (и разные пары участников) могли бы получить одно имя.
_NAME_SAFE = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-"
_COMPONENT_SEPARATOR = "~"


def safe_name(value: str) -> str:
    """Обратимо кодирует компонент имени файла.

    ``~`` используется как разделитель пары в direct-файлах, поэтому он и любые
    спецсимволы кодируются. Пустое имя получает отдельный маркер ``~``.
    """
    text = str(value or "").lower()
    if not text:
        return "~"
    # quote всегда оставляет ``~`` неизменным (RFC 3986 unreserved), хотя он
    # используется как разделитель пары. Кодируем его вручную, иначе имена
    # ``a~b`` + ``c`` и ``a`` + ``b~c`` получили бы один файл.
    encoded = quote(text, safe=_NAME_SAFE, encoding="utf-8", errors="strict")
    return encoded.replace("~", "%7E")


def group_file(name: str) -> str:
    return "group-" + safe_name(name) + ".txt"


def direct_file(a: str, b: str) -> str:
    names = sorted([safe_name(a), safe_name(b)])
    return "direct-" + _COMPONENT_SEPARATOR.join(names) + ".txt"


def line_of(item: Dict[str, Any]) -> str:
    stamp = str(item.get("time", ""))
    who = str(item.get("user", ""))
    text = str(item.get("message", "")).replace("\r\n", " ").replace("\n", " ")
    attached = item.get("file")
    if isinstance(attached, dict) and attached.get("name"):
        if item.get("voice"):
            text += f"  [голосовое: {attached.get('name')}]"
        else:
            text += f"  [файл: {attached.get('name')}]"
    return f"[{stamp}] {who}: {text}\n"


class ChatArchive:
    """Хранит сообщения в текстовых файлах рядом с JSON-базой."""

    def __init__(self, users: Any, groups: Any, messages: Any) -> None:
        self.users = users
        self.groups = groups
        self.messages = messages
        self._lock = threading.Lock()
        os.makedirs(CHAT_DIR, exist_ok=True)

    def _write(self, filename: str, lines: list) -> None:
        path = os.path.join(CHAT_DIR, filename)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.writelines(lines)
        os.replace(tmp, path)

    def sync(self) -> int:
        """Пересоздаёт файлы из JSON — полная история без дублей."""
        with self._lock:
            files: Dict[str, list] = {}
            for group in self.groups.data.get("groups", []):
                name = group.get("name", "")
                items = group.get("messages", [])
                files[group_file(name)] = [line_of(item) for item in items]
            for key, items in (self.messages.data.get("direct", {}) or {}).items():
                names = [n for n in str(key).split("|") if n]
                if len(names) < 2:
                    # Редкий случай: один собеседник неизвестен — ищем по базе.
                    other = self._other_from_items(items, names[0] if names else "")
                    names = [names[0] if names else "unknown", other]
                files[direct_file(names[0], names[1])] = [
                    line_of(item) for item in items
                ]

            # Чистим старые файлы, которых больше нет в базе.
            for existing in os.listdir(CHAT_DIR):
                if existing.endswith(".txt") and existing not in files:
                    try:
                        os.remove(os.path.join(CHAT_DIR, existing))
                    except OSError:
                        pass
            for filename, lines in files.items():
                self._write(filename, lines)
            return len(files)

    @staticmethod
    def _other_from_items(items: list, me: str) -> str:
        for item in items:
            who = str(item.get("user", ""))
            if who and who.lower() != me.lower():
                return who
        return "unknown"

    def append(self, kind: str, name: str, envelope: Dict[str, Any]) -> None:
        """Дописывает одно сообщение в нужный файл."""
        filename = (group_file(name) if str(kind).lower() == "group"
                    else direct_file(name, self._my_name(envelope, name)))
        with self._lock:
            path = os.path.join(CHAT_DIR, filename)
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line_of(envelope))

    def _my_name(self, envelope: Dict[str, Any], peer: str) -> str:
        # Для личных сообщений имя второго участника — отправитель, если это
        # не сам собеседник. Обычно это и есть нужный «я ↔ peer».
        who = str(envelope.get("user", ""))
        return who if who.lower() != peer.lower() else peer
