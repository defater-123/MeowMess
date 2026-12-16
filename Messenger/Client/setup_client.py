# -*- coding: utf-8 -*-
"""Установщик клиента MeowMess.

Собирается в отдельный MeowMess-Setup.exe:

    py build_setup.py

Установка без прав администратора: копирует MeowMess.exe в папку приложения,
создаёт ярлыки на рабочем столе и в меню Пуск, регистрирует удаление в
«Программы и компоненты».Профиль браузера с сохранённым входом лежит отдельно
и не затрагивается при обновлении.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import winreg
from typing import List

from version import APP_VERSION

APP_NAME = "MeowMess"
VERSION = APP_VERSION
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MeowMess"


def local_appdata() -> str:
    return os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")


def default_dir() -> str:
    return os.path.join(local_appdata(), APP_NAME, "app")


def hide_flags() -> dict:
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": info}


def bundled_exe(name: str = "MeowMess.exe") -> str:
    if getattr(sys, "frozen", False):
        return os.path.join(getattr(sys, "_MEIPASS", ""), name)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist", name)


def desktop_dir() -> str:
    return os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")


def start_dir() -> str:
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                        "Start Menu", "Programs")


def make_shortcut(path: str, target: str, workdir: str) -> None:
    ps = (
        "$w = New-Object -ComObject WScript.Shell; "
        "$s = $w.CreateShortcut('" + path.replace("'", "''") + "'); "
        "$s.TargetPath = '" + target.replace("'", "''") + "'; "
        "$s.WorkingDirectory = '" + workdir.replace("'", "''") + "'; "
        "$s.IconLocation = '" + target.replace("'", "''") + ",0'; "
        "$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=20, **hide_flags())


def register_uninstall(install_dir: str, exe: str) -> None:
    try:
        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, VERSION)
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, install_dir)
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ,
                          f'"{os.path.join(install_dir, "uninstall.bat")}"')
        winreg.CloseKey(key)
    except Exception as exc:
        print("не удалось записать uninstall:", exc)


def write_uninstaller(install_dir: str, shortcuts: List[str]) -> None:
    lines = [
        "@echo off",
        'title MeowMess - удаление',
        'echo Удаление MeowMess...',
    ]
    for path in shortcuts:
        lines.append(f'del /f /q "{path}" 2>nul')
    lines += [
        f'reg delete "HKCU\\{UNINSTALL_KEY}" /f >nul 2>&1',
        f'rmdir /s /q "{os.path.join(local_appdata(), APP_NAME, "browser-profile")}" 2>nul',
        f'start "" /b powershell -NoProfile -Command "Start-Sleep -Seconds 2; '
        f'Remove-Item -Recurse -Force -LiteralPath \'{install_dir}\' -ErrorAction SilentlyContinue"',
        'echo Готово.',
    ]
    with open(os.path.join(install_dir, "uninstall.bat"), "w", encoding="cp1251") as fh:
        fh.write("\r\n".join(lines) + "\r\n")


def install(install_dir: str, want_desktop: bool, want_start: bool, run: bool) -> str:
    src = bundled_exe("MeowMess.exe")
    updater_src = bundled_exe("Updater.exe")
    if not os.path.isfile(src):
        raise FileNotFoundError(f"Не найден MeowMess.exe: {src}")
    if not os.path.isfile(updater_src):
        raise FileNotFoundError(f"Не найден Updater.exe: {updater_src}")

    os.makedirs(install_dir, exist_ok=True)
    target = os.path.join(install_dir, "MeowMess.exe")
    shutil.copy2(src, target)
    shutil.copy2(updater_src, os.path.join(install_dir, "Updater.exe"))

    shortcuts = []
    if want_desktop:
        p = os.path.join(desktop_dir(), "MeowMess.lnk")
        if os.path.isdir(desktop_dir()):
            make_shortcut(p, target, install_dir)
            shortcuts.append(p)
    if want_start:
        p = os.path.join(start_dir(), "MeowMess.lnk")
        if os.path.isdir(start_dir()):
            make_shortcut(p, target, install_dir)
            shortcuts.append(p)

    register_uninstall(install_dir, target)
    write_uninstaller(install_dir, shortcuts)

    if run:
        subprocess.Popen([target], cwd=install_dir, creationflags=subprocess.CREATE_NO_WINDOW)
    return install_dir


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Установка MeowMess")
    p.add_argument("--dir", default=default_dir(), help="папка установки")
    p.add_argument("--silent", action="store_true", help="без окон и вопросов")
    p.add_argument("--no-desktop", action="store_true", help="без ярлыка на столе")
    p.add_argument("--no-start", action="store_true", help="без ярлыка в меню Пуск")
    p.add_argument("--run", action="store_true", help="запустить после установки")
    return p.parse_args(argv)


def show_gui(args) -> int:
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title("MeowMess — установка")
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=18)
    frame.grid(sticky="nsew")
    ttk.Label(frame, text="MeowMess", font=("Segoe UI", 18, "bold")).grid(
        row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(frame, text="Установка клиента мессенджера").grid(
        row=1, column=0, columnspan=2, sticky="w", pady=(0, 12))

    ttk.Label(frame, text="Папка установки:").grid(row=2, column=0, sticky="w")
    path = tk.StringVar(value=args.dir)
    ttk.Entry(frame, textvariable=path, width=52).grid(row=2, column=1, sticky="ew", padx=(8, 0))

    desktop = tk.BooleanVar(value=not args.no_desktop)
    start = tk.BooleanVar(value=not args.no_start)
    run = tk.BooleanVar(value=args.run)
    ttk.Checkbutton(frame, text="Ярлык на рабочем столе", variable=desktop).grid(
        row=3, column=1, sticky="w", pady=(10, 0))
    ttk.Checkbutton(frame, text="Ярлык в меню Пуск", variable=start).grid(
        row=4, column=1, sticky="w")
    ttk.Checkbutton(frame, text="Запустить после установки", variable=run).grid(
        row=5, column=1, sticky="w")

    result = {"ok": False}

    def do_install():
        try:
            install(path.get().strip(), desktop.get(), start.get(), run.get())
            result["ok"] = True
            root.destroy()
        except Exception as exc:
            messagebox.showerror("Ошибка установки", str(exc), parent=root)

    ttk.Button(frame, text="Установить", command=do_install).grid(
        row=6, column=0, columnspan=2, pady=(16, 0))
    root.mainloop()
    return 0 if result["ok"] else 1


def main(argv=None) -> int:
    if sys.platform != "win32":
        print("Установщик предназначен для Windows.")
        return 1
    args = parse_args(argv)
    if not args.silent:
        try:
            return show_gui(args)
        except Exception:
            pass  # нет графики — тихая установка
    try:
        where = install(args.dir, not args.no_desktop, not args.no_start, args.run)
        print(f"MeowMess установлен: {where}")
        return 0
    except Exception as exc:
        print(f"Ошибка установки: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
