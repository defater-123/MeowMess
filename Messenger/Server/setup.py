# -*- coding: utf-8 -*-
"""
Подготовка окружения.

    python setup.py            # скачать cloudflared, создать data/, проверить сеть
    python setup.py --check    # только проверить, ничего не меняя

Скрипт:
  1) проверяет версию Python;
  2) создаёт папку data/ и недостающие JSON-файлы;
  3) скачивает cloudflared (если нет) — основной туннель, работает из РФ;
  4) проверяет доступность туннель-сервисов и сервиса определения публичного IP.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
import urllib.request

from console import setup_console

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
BIN_DIR = os.path.join(BASE_DIR, "bin")

DEFAULTS = {
    "users.json": {"users": []},
    "groups.json": {"groups": []},
    "messages.json": {"direct": {}},
    "server.json": {},
}


def check_python() -> bool:
    ok = sys.version_info >= (3, 8)
    print(f"  Python {sys.version.split()[0]} — {'OK' if ok else 'нужен 3.8+'}")
    return ok


def ensure_data() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    for name, payload in DEFAULTS.items():
        path = os.path.join(DATA_DIR, name)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            print(f"  создан {name}")
    os.makedirs(BIN_DIR, exist_ok=True)


def ensure_cloudflared() -> bool:
    from tunnel import ensure_cloudflared as _ensure

    path = _ensure()
    if path:
        print(f"  cloudflared: {path}")
        return True
    print("  cloudflared: НЕ ПОЛУЧИЛОСЬ (сервер поднимется, но без туннеля)")
    return False


def tcp_check(host: str, port: int, timeout: float = 6.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def http_check(url: str, timeout: float = 12.0) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "MeowMess-check"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status < 500
    except Exception:
        return False


def check_network() -> None:
    print("\n  Проверка сети (из вашей точки подключения):")
    checks = [
        ("serveo.net:22 (SSH)", lambda: tcp_check("serveo.net", 22)),
        ("bore.pub:7835 (control)", lambda: tcp_check("bore.pub", 7835)),
        ("loca.lt:443 (localtunnel)", lambda: tcp_check("loca.lt", 443)),
        ("a.pinggy.io:443 (pinggy)", lambda: tcp_check("a.pinggy.io", 443)),
        ("api.ipify.org (public IP)", lambda: http_check("https://api.ipify.org?format=json")),
        ("api.github.com (cloudflared)", lambda: http_check("https://api.github.com")),
    ]
    for name, fn in checks:
        try:
            ok = fn()
        except Exception:
            ok = False
        print(f"    {'ДОСТУПЕН ' if ok else 'НЕДОСТУПЕН'}  {name}")


def main() -> int:
    setup_console()
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="только проверка")
    args = parser.parse_args()

    print("=" * 60)
    print("  MeowMess — подготовка окружения")
    print("=" * 60)

    ok = check_python()
    if not ok:
        return 1

    if not args.check:
        print("\n  Файлы данных:")
        ensure_data()
        print("\n  Туннель:")
        ensure_cloudflared()
    else:
        found = shutil.which("cloudflared") or os.path.join(BIN_DIR, "cloudflared.exe")
        print(f"\n  cloudflared: {found if os.path.isfile(found) else 'НЕ НАЙДЕН'}")

    check_network()
    print("\n  Готово. Запуск:  python run.py\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
