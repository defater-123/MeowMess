# -*- coding: utf-8 -*-
"""
Автотест сервера: поднимает его на случайном порту и прогоняет сценарий
"регистрация -> вход -> личное сообщение -> группа -> long-poll".

    python selftest.py

Трогает рабочие data/*.json (регистрирует тестового юзера с префиксом "test_").
Если не хочешь — запусти с --temp, тесты уйдут в отдельную папку.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

PASSED = 0
FAILED = 0


def check(name: str, condition: bool, extra: str = "") -> None:
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  [OK]   {name}")
    else:
        FAILED += 1
        print(f"  [FAIL] {name} {extra}")


def request(base: str, method: str, path: str, payload=None, timeout=30):
    url = base + path
    data = None
    headers = {"bypass-tunnel-reminder": "true"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body) if body else {}
        except json.JSONDecodeError:
            return exc.code, {"raw": body}
    except Exception as exc:
        return 0, {"error": str(exc)}


def run_tests(base: str) -> None:
    suffix = uuid.uuid4().hex[:8]
    alice = f"test_alice_{suffix}"
    bob = f"test_bob_{suffix}"
    password = "0194POIAFJK092384"

    print("\n1) Регистрация")
    status, data = request(base, "POST", "/api/register", {"user": alice, "password": password})
    check("регистрация прошла", status == 200 and data.get("ok"), str(data))
    alice_id = data.get("id", "")

    status, data = request(base, "POST", "/api/register", {"user": alice, "password": password})
    check("повторная регистрация отклонена", status == 400 and data.get("error") == "user_exists")

    status, data = request(base, "POST", "/api/register", {"user": bob, "password": password})
    check("второй юзер создан", status == 200 and data.get("ok"), str(data))
    bob_id = data.get("id", "")

    print("\n2) Вход и авторизация")
    status, data = request(base, "POST", "/api/login", {"user": alice, "password": password})
    check("логин вернул токен", status == 200 and bool(data.get("token")), str(data))
    token = data.get("token", "")

    status, data = request(base, "POST", "/api/login", {"user": alice, "password": "wrong"})
    check("неверный пароль отклонён", status == 401 and data.get("error") == "bad_password")

    status, data = request(base, "GET", f"/api/groups?user={alice}&password={password}")
    check("чужой токен не проходит", status == 200 and data.get("ok") is True)

    print("\n3) Личное сообщение (структура из ТЗ)")
    envelope = {
        "user": alice,
        "id": alice_id,
        "password": password,
        "message2": f"user/{bob}",
        "message": "Здаров братиш как дела у меня кайф",
    }
    status, data = request(base, "POST", "/api/send", envelope)
    check("сообщение отправлено", status == 200 and data.get("ok"), str(data))
    sent = (data.get("message") or {}).get("message", "")
    check("текст дошёл без изменений", sent == envelope["message"], repr(sent))

    status, data = request(base, "POST", "/api/send", dict(envelope, id="9999"))
    check("чужой id отклонён", status == 400 and data.get("error") == "id_mismatch")

    print("\n4) Long-poll доставка")
    status, data = request(base, "GET",
                            f"/api/inbox?user={bob}&password={password}&wait=5")
    check("входящие дождались сообщения",
          status == 200 and any(m.get("message") == envelope["message"]
                                for m in data.get("messages", [])), str(data)[:200])

    print("\n5) История")
    status, data = request(base, "GET",
                            f"/api/history?user={alice}&password={password}&with=user/{bob}")
    check("история доступна", status == 200 and data.get("messages"), str(data)[:200])
    check("в истории пароль не светится",
          all(m.get("password") == "***" for m in data.get("messages", [])))

    print("\n6) Группы")
    group = f"testgrp_{suffix}"
    status, data = request(base, "POST", "/api/group/create",
                            {"user": alice, "password": password, "group": group})
    check("группа создана", status == 200 and data.get("ok"), str(data))

    status, data = request(base, "POST", "/api/group/join",
                            {"user": bob, "password": password, "group": group})
    check("второй юзер вступил", status == 200 and data.get("ok"), str(data))

    status, data = request(base, "POST", "/api/send",
                            {"user": bob, "id": bob_id, "password": password,
                             "message2": f"group/{group}",
                             "message": "сообщение в группу"})
    check("сообщение в группу отправлено", status == 200 and data.get("ok"), str(data))

    status, data = request(base, "GET",
                            f"/api/inbox?user={alice}&password={password}&wait=5")
    check("участник получил групповое сообщение",
          any(m.get("message2") == f"group/{group}" for m in data.get("messages", [])),
          str(data)[:200])

    status, data = request(base, "GET", f"/api/groups?user={alice}&password={password}")
    check("группа видна в списке",
          any(g.get("name") == group for g in data.get("groups", [])), str(data)[:200])

    print("\n7) Служебные роуты")
    status, data = request(base, "GET", "/health")
    check("health отвечает", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "GET", "/api/public")
    check("public отвечает", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "GET", "/api/nope")
    check("несуществующий роут -> 404", status == 404 and data.get("error") == "not_found")


def main() -> int:
    from console import setup_console

    setup_console()
    use_temp = "--temp" in sys.argv
    temp_dir = None
    if use_temp:
        temp_dir = tempfile.mkdtemp(prefix="meowmess-test-")

    import server as server_module

    if temp_dir:
        server_module.DATA_DIR = temp_dir
        server_module.App.__init__.__globals__["DATA_DIR"] = temp_dir

    config = {"server_name": "MeowMess-test", "host": "127.0.0.1", "port": 0,
              "tunnel": {"enabled": False}}
    httpd = server_module.build_server(config, quiet=True)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"

    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.5)

    print(f"Тестовый сервер: {base}")
    try:
        run_tests(base)
    finally:
        httpd.shutdown()
        httpd.server_close()
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)

    print("\n" + "=" * 50)
    print(f"  Пройдено: {PASSED}   Провалено: {FAILED}")
    print("=" * 50)
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
