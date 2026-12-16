# -*- coding: utf-8 -*-
"""Публикация собранного MeowMess.exe на сервере обновлений.

    py publish_update.py
    py publish_update.py --notes "Исправлены сообщения и обновление"

Скрипт копирует ``dist/MeowMess.exe`` в ``../Server/updates/`` и создаёт
манифест с версией, размером и SHA-256. Сам EXE остаётся вне Git и также
публикуется отдельным GitHub Release asset.
"""

from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT_DIR = HERE
SERVER_DIR = os.path.abspath(os.path.join(HERE, "..", "Server"))
DIST = os.path.join(HERE, "dist")
DEFAULT_EXE = os.path.join(DIST, "MeowMess.exe")
DEFAULT_TARGET = os.path.join(SERVER_DIR, "updates")

sys.path.insert(0, SERVER_DIR)
from update_store import publish  # noqa: E402

try:
    from version import APP_VERSION
except ImportError:  # pragma: no cover
    APP_VERSION = "0"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Публикация EXE на сервере MeowMess")
    parser.add_argument("--exe", default=DEFAULT_EXE, help="путь к MeowMess.exe")
    parser.add_argument("--version", default=APP_VERSION, help="версия клиента")
    parser.add_argument("--notes", default="", help="краткое описание изменения")
    parser.add_argument("--target-dir", default=DEFAULT_TARGET,
                        help="папка обновлений на сервере")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        payload = publish(args.exe, args.version, args.notes, args.target_dir)
    except Exception as exc:
        print(f"Не удалось опубликовать обновление: {exc}")
        return 1
    print("=" * 64)
    print(f"  Версия:    {payload['version']}")
    print(f"  Размер:    {payload['size']} байт")
    print(f"  SHA-256:   {payload['sha256']}")
    print(f"  Опубликовано: {args.target_dir}")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    sys.exit(main())
