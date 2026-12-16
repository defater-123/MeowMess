# -*- coding: utf-8 -*-
"""Сборка клиента в один EXE.

    py build_exe.py

Результат: dist/MeowMess.exe — переносимый клиент и dist/Updater.exe —
отдельный фоновый обновлятор. Внутри клиента лежат Python, веб-интерфейс
и локальный HTTP-сервер. Внешние зависимости: установленный Edge или Chrome
(в них открывается окно приложения) и сам сервер MeowMess (локальный или
постоянный публичный адрес — клиент определит его сам).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "MeowMess"
DIST = os.path.join(HERE, "dist")
BUILD = os.path.join(HERE, "build")


def main() -> int:
    if not os.path.isdir(os.path.join(HERE, "web")):
        print("Нет папки web/ — нечего упаковывать.")
        return 1

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", NAME,
        "--add-data", os.path.join("web", os.pathsep + "web"),
        "--distpath", DIST,
        "--workpath", BUILD,
        "--specpath", HERE,
        "desktop.py",
    ]
    print("Сборка:", " ".join(cmd))
    result = subprocess.run(cmd, cwd=HERE)
    if result.returncode != 0:
        print("Сборка не удалась.")
        return result.returncode

    exe = os.path.join(DIST, NAME + ".exe")
    print("\n" + "=" * 64)
    print(f"  Готово: {exe}")
    if os.path.isfile(exe):
        print(f"  Размер: {os.path.getsize(exe) / 1024 / 1024:.1f} МБ")
    print("=" * 64)

    from build_updater import main as build_updater
    return build_updater()


if __name__ == "__main__":
    sys.exit(main())
