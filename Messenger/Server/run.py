# -*- coding: utf-8 -*-
"""
Точка входа MeowMess.

    python run.py                 # сервер + туннель (Cloudflare и т.д.)
    python run.py --no-tunnel     # только локально
    python run.py --provider serveo
    python run.py --port 9000

Поднимает HTTP-сервер и, если включено, менеджер туннелей. Публичный адрес
пишется в data/server.json и печатается в консоль.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading

from console import setup_console
from server import DATA_DIR, Handler, build_server, load_config
from storage import read_json_file, write_json_file


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="MeowMess — сервер мессенджера")
    parser.add_argument("--host", default=None, help="локальный адрес (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="локальный порт (default 8080)")
    parser.add_argument("--no-tunnel", action="store_true", help="не поднимать туннель")
    parser.add_argument("--provider", default=None,
                        help="auto|cloudflare|serveo|pinggy|localtunnel|ngrok|bore")
    parser.add_argument("--quiet", action="store_true", help="меньше логов HTTP")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    setup_console()
    args = parse_args(argv)

    config = load_config()
    if args.host:
        config["host"] = args.host
    if args.port:
        config["port"] = args.port
    if args.provider:
        config["tunnel"]["provider"] = args.provider
    if args.no_tunnel:
        config["tunnel"]["enabled"] = False

    os.makedirs(DATA_DIR, exist_ok=True)
    write_json_file(os.path.join(DATA_DIR, "server.json"),
                    read_json_file(os.path.join(DATA_DIR, "server.json"), {}) or {})

    try:
        httpd = build_server(config, quiet=args.quiet)
    except OSError as exc:
        print(f"[server] НЕ УДАЛОСЬ ЗАПУСТИТЬСЯ: {exc}")
        print(f"         Порт {config.get('port')} уже занят — закрой старый сервер "
              f"или запусти с --port {int(config.get('port', 8080)) + 1}")
        return 1
    host, port = httpd.server_address[0], httpd.server_address[1]

    print("=" * 64)
    print(f"  {config.get('server_name')} v1.0 — сервер мессенджера")
    print(f"  локальный адрес : http://{host}:{port}")
    print(f"  healthcheck     : http://{host}:{port}/health")
    print(f"  данные          : {DATA_DIR}")
    print("=" * 64)

    manager = None
    if config["tunnel"].get("enabled"):
        try:
            from tunnel import TunnelManager

            manager = TunnelManager(config, port)
            threading.Thread(target=manager.run_forever, daemon=True).start()
        except Exception as exc:
            print(f"[tunnel] не удалось запустить туннели: {exc}")
    else:
        print("[tunnel] туннель выключен (--no-tunnel)")

    print("[server] работает. Ctrl+C — остановить.\n")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[server] останавливаюсь...")
    finally:
        httpd.shutdown()
        httpd.server_close()
        if Handler.app is not None:
            Handler.app.close()
            Handler.app = None
        if manager is not None:
            manager.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
