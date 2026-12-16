# -*- coding: utf-8 -*-
"""Сборка установщика: py build_setup.py → dist/MeowMess-Setup.exe."""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT_EXE = os.path.join(HERE, "dist", "MeowMess.exe")
UPDATER_EXE = os.path.join(HERE, "dist", "Updater.exe")
DIST = os.path.join(HERE, "dist")


def main() -> int:
    if not os.path.isfile(CLIENT_EXE):
        print("Сначала собери клиент: py build_exe.py")
        return 1
    if not os.path.isfile(UPDATER_EXE):
        print("Сначала собери обновлятель: py build_updater.py")
        return 1
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--onefile", "--windowed", "--name", "MeowMess-Setup",
        "--add-data", CLIENT_EXE + os.pathsep + ".",
        "--add-data", UPDATER_EXE + os.pathsep + ".",
        "--distpath", DIST,
        "--workpath", os.path.join(HERE, "build-setup"),
        "--specpath", HERE,
        "setup_client.py",
    ]
    result = subprocess.run(cmd, cwd=HERE)
    if result.returncode != 0:
        return result.returncode
    exe = os.path.join(DIST, "MeowMess-Setup.exe")
    print(f"\nГотово: {exe} ({os.path.getsize(exe)/1024/1024:.1f} МБ)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
