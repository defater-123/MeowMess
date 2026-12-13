# -*- coding: utf-8 -*-
"""Переключает консоль Windows на UTF-8, чтобы русский текст печатался нормально."""

from __future__ import annotations

import os
import sys


def setup_console() -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            # Кодовую страницу ВВОДА не меняем: Python определяет кодировку
            # sys.stdin при запуске, и смена CP на 65001 позже делает ввод
            # кириллицы нечитаемым. Напрямую её трогать не нужно.
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
