# -*- coding: utf-8 -*-
"""Сборка отдельного обновлятеля Updater.exe.

    py build_updater.py

Результат: ``dist/Updater.exe``. Он должен лежать рядом с ``MeowMess.exe``;
настольный клиент запускает его в фоне автоматически.
"""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "Updater"
DIST = os.path.join(HERE, "dist")
BUILD = os.path.join(HERE, "build-updater")


def main() -> int:
    if not os.path.isfile(os.path.join(HERE, "updater.py")):
        print("Нет файла updater.py — нечего упаковывать.")
        return 1
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", NAME,
        "--hidden-import", "tkinter",
        "--hidden-import", "tkinter.ttk",
        "--hidden-import", "tkinter.messagebox",
        "--distpath", DIST,
        "--workpath", BUILD,
        "--specpath", HERE,
        "updater.py",
    ]
    print("Сборка обновлятеля:", " ".join(cmd))
    result = subprocess.run(cmd, cwd=HERE)
    if result.returncode != 0:
        print("Сборка обновлятеля не удалась.")
        return result.returncode

    exe = os.path.join(DIST, NAME + ".exe")
    print("\n" + "=" * 64)
    print(f"  Готово: {exe}")
    if os.path.isfile(exe):
        print(f"  Размер: {os.path.getsize(exe) / 1024 / 1024:.1f} МБ")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    sys.exit(main())
