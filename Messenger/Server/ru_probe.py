# -*- coding: utf-8 -*-
"""
Проверка доступности адреса из России.

Опрашивает публичный URL с четырёх российских узлов check-host.net
(Москва/Питер, реальные IP в РФ) и печатает, что увидели на каждом узле.

    python ru_probe.py https://xxx.loca.lt

Как читать результат:

  404 Not Found  — это НАШ сервер (он отвечает 404 на неизвестный путь).
                   Значит туннель работает из РФ end-to-end.
  200 OK         — туннель жив, но по этому пути отдалась заглушка
                   (interstitial localtunnel/serveo).
  502 Bad Gateway— прокси не смог достучаться до клиента.
  530            — Cloudflare не видит туннель (типичная блокировка в РФ).

Проверяется специально несуществующий путь (/ru-probe-nonexistent-path),
чтобы отличить ответ нашего сервера от служебных страниц туннелей.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://check-host.net"
HEADERS = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
RU_NODES = ["ru2.node.check-host.net", "ru3.node.check-host.net",
            "ru4.node.check-host.net", "ru5.node.check-host.net"]
PROBE_PATH = "/ru-probe-nonexistent-path"


def http_get(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def ask_ru(url: str, attempts: int = 6) -> dict:
    query = urllib.parse.urlencode({"host": url})
    for node in RU_NODES:
        query += "&node=" + node

    raw = ""
    for _ in range(attempts):
        raw = http_get(f"{API}/check-http?{query}")
        if "limit_exceeded" not in raw:
            break
        print("  check-host лимитирует частоту, жду 20 с...")
        time.sleep(20)

    data = json.loads(raw)
    request_id = data.get("request_id")
    if not request_id:
        return {"error": raw[:200]}

    nodes = {}
    deadline = time.time() + 90
    while time.time() < deadline:
        try:
            result = json.loads(http_get(f"{API}/check-result/{request_id}"))
        except Exception:
            time.sleep(3)
            continue
        if not result:
            time.sleep(3)
            continue
        if "results" in result:
            nodes = result.get("results", {})
        elif "requests" in result:
            nodes = result.get("requests", {})
        else:
            nodes = {k: v for k, v in result.items()
                     if k.endswith(".node.check-host.net")}
        if nodes and all(v for v in nodes.values()):
            break
        time.sleep(3)
    return {"request_id": request_id, "nodes": nodes}


def main() -> int:
    from console import setup_console

    setup_console()
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    base = sys.argv[1].rstrip("/")
    target = base + PROBE_PATH
    print(f"Проверяю из РФ: {target}")
    result = ask_ru(target)
    if "error" in result:
        print("  не получилось:", result["error"])
        return 1
    ok = 0
    for node, value in (result.get("nodes") or {}).items():
        if not value:
            print(f"  {node}: таймаут")
            continue
        item = value[0]
        if item is None:
            print(f"  {node}: нет ответа")
            continue
        if isinstance(item, dict):
            print(f"  {node}: ошибка {item}")
            continue
        if not isinstance(item, (list, tuple)):
            print(f"  {node}: неожиданный ответ {item!r}")
            continue
        code = item[3] if len(item) > 3 else None
        msg = item[2] if len(item) > 2 else ""
        print(f"  {node}: {code} {msg}")
        if str(code) == "404":   # наш сервер ответил — туннель работает
            ok += 1
    total = len(result.get("nodes") or {})
    print(f"\nИтог: {ok}/{total} узлов достучались до нашего сервера.")
    if ok == total and total:
        print("  ✅ адрес доступен из России")
    elif ok:
        print("  ⚠️ работает не везде — часть узлов не достучалась")
    else:
        print("  ❌ из России не работает")
    return 0


if __name__ == "__main__":
    sys.exit(main())
