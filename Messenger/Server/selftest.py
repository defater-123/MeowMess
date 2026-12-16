# -*- coding: utf-8 -*-
"""
Автотест сервера: поднимает его на случайном порту и прогоняет сценарий
"регистрация -> вход -> личное сообщение -> группа -> long-poll".

    python selftest.py

Трогает рабочие data/*.json (регистрирует тестового юзера с префиксом "test_").
Если не хочешь — запусти с --temp, тесты уйдут в отдельную папку.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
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


def request(base: str, method: str, path: str, payload=None, timeout=30, token=None):
    url = base + path
    data = None
    headers = {"bypass-tunnel-reminder": "true"}
    if token:
        headers["Authorization"] = "Bearer " + token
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


def multipart_request(base: str, path: str, filename: str, data: bytes,
                      content_type: str, token: str = "", timeout: int = 30):
    """Отправляет один файл как multipart/form-data."""
    boundary = "----MeowMessBoundary" + uuid.uuid4().hex
    filename = filename.encode("utf-8")
    body = b"".join([
        b"--" + boundary.encode("ascii") + b"\r\n",
        b'Content-Disposition: form-data; name="file"; filename="',
        filename, b'"\r\n',
        b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n",
        data, b"\r\n--" + boundary.encode("ascii") + b"--\r\n",
    ])
    headers = {
        "Content-Type": "multipart/form-data; boundary=" + boundary,
        "bypass-tunnel-reminder": "true",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base + path, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else {}
            except json.JSONDecodeError:
                parsed = {"raw": raw[:200].decode("utf-8", "replace")}
            return resp.status, parsed, dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw[:200].decode("utf-8", "replace")}
        return exc.code, parsed, dict(exc.headers.items())


def raw_request(base: str, path: str, timeout: int = 30):
    req = urllib.request.Request(base + path, headers={"bypass-tunnel-reminder": "true"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


def run_tests(base: str, data_dir: str | None = None,
              update_test: bool = False) -> None:
    from auth import hash_password

    suffix = uuid.uuid4().hex[:8]
    alice = f"test_alice_{suffix}"
    bob = f"test_bob_{suffix}"
    carol = f"test_carol_{suffix}"
    password = "selftest-pass-2026"

    print("\n1) Регистрация")
    status, data = request(base, "POST", "/api/register", {"user": alice, "password": password})
    check("регистрация прошла", status == 200 and data.get("ok"), str(data))
    alice_id = data.get("id", "")

    status, data = request(base, "POST", "/api/register", {"user": alice, "password": password})
    check("повторная регистрация отклонена", status == 409 and data.get("error") == "user_exists")

    status, data = request(base, "POST", "/api/register", {"user": bob, "password": password})
    check("второй юзер создан", status == 200 and data.get("ok"), str(data))
    bob_id = data.get("id", "")

    status, data = request(base, "POST", "/api/register", {"user": carol, "password": password})
    check("третий юзер создан", status == 200 and data.get("ok"), str(data))

    for index in range(25):
        request(base, "POST", "/api/register", {"user": "x" if index % 2 else "!", "password": "bad"})
    status, data = request(base, "POST", "/api/register",
                           {"user": f"rate_ok_{suffix}", "password": password})
    check("невалидные регистрации не блокируют остальных", status == 200 and data.get("ok"), str(data))

    prehashed = hash_password("secret-pass")
    status, data = request(base, "POST", "/api/register",
                           {"user": f"hash_{suffix}", "password": prehashed})
    check("регистрация готовым PBKDF2-хешем", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "POST", "/api/login",
                           {"user": f"hash_{suffix}", "password": prehashed})
    check("вход по тому же PBKDF2-хешу", status == 200 and bool(data.get("token")), str(data))

    print("\n2) Вход и авторизация")
    status, data = request(base, "POST", "/api/login", {"user": alice, "password": password})
    check("логин вернул токен", status == 200 and bool(data.get("token")), str(data))
    token = data.get("token", "")
    status, data = request(base, "POST", "/api/login", {"user": bob, "password": password})
    check("второй пользователь получил токен", status == 200 and bool(data.get("token")), str(data))
    bob_token = data.get("token", "")

    status, data = request(base, "POST", "/api/login", {"user": carol, "password": password})
    check("третий пользователь получил токен", status == 200 and bool(data.get("token")), str(data))
    carol_token = data.get("token", "")

    status, data = request(base, "POST", "/api/login", {"user": alice, "password": "wrong"})
    check("неверный пароль отклонён", status == 401 and data.get("error") == "bad_password")

    for _ in range(10):
        request(base, "POST", "/api/login", {"user": f"rate_fail_{suffix}", "password": "wrong"})
    status, data = request(base, "POST", "/api/login", {"user": alice, "password": password})
    check("блокировка одногоника не блокирует всех", status == 200 and bool(data.get("token")), str(data))
    status, data = request(base, "POST", "/api/login", {"user": bob, "password": password})
    check("успешный вход очищает счётчик IP", status == 200 and bool(data.get("token")), str(data))

    status, data = request(base, "GET", "/api/dialogs", token=token)
    check("Bearer-токен работает без пароля и query", status == 200 and data.get("ok"), str(data))

    if data_dir:
        from auth import SessionStore
        reopened = SessionStore(path=os.path.join(data_dir, "sessions.json"))
        check("токен переживает перезапуск сервера", reopened.resolve(token) == alice,
              f"token={token[:8]}...")

    status, data = request(base, "GET", "/api/dialogs", token="not-a-real-token")
    check("чужой bearer-токен не проходит", status == 401, str(data))
    status, data = request(base, "GET",
                           f"/api/dialogs?user={alice}&password={password}",
                           token="not-a-real-token")
    check("отозванный токен нельзя обойти паролем",
          status == 401 and data.get("error") == "invalid_token", str(data))

    status, data = request(base, "GET", "/api/groups", token=token)
    check("вход с bearer-токеном работает", status == 200 and data.get("ok") is True)

    print("\n3) Личное сообщение (структура из ТЗ)")
    envelope = {
        "user": alice,
        "id": alice_id,
        "password": password,
        "message2": f"user/{bob}",
        "message": "Здаров братиш как дела у меня кайф",
        "mid": f"selftest-{suffix}-direct",
    }
    status, data = request(base, "POST", "/api/send", envelope)
    check("сообщение отправлено", status == 200 and data.get("ok"), str(data))
    sent = (data.get("message") or {}).get("message", "")
    check("текст дошёл без изменений", sent == envelope["message"], repr(sent))

    status, data = request(base, "POST", "/api/send", envelope)
    check("повтор того же mid не создаёт дубль", status == 200 and data.get("duplicate") is True, str(data))

    status, data = request(base, "POST", "/api/send", dict(envelope, id="9999"))
    check("чужой id отклонён", status == 400 and data.get("error") == "id_mismatch")

    status, data = request(base, "POST", "/api/send", envelope, token=bob_token)
    check(" bearer-токен определяет отправителя независимо от body",
          status == 400 and data.get("error") == "id_mismatch", str(data))

    status, direct_file, _ = multipart_request(
        base, f"/api/upload?message2=user/{bob}", "direct.txt",
        b"direct private file", "text/plain", token=token)
    check("вложение личного чата загрузилось", status == 200 and direct_file.get("ok"), str(direct_file))
    status, data = request(base, "GET", f"/api/files?with=user/{bob}", token=carol_token)
    check("чужой пользователь не видит файлы личного чата",
          status == 200 and not data.get("files"), str(data)[:200])
    status, data = request(base, "GET", f"/api/files?with=user/{bob}", token=token)
    check("участник личного чата видит его файлы",
          status == 200 and len(data.get("files", [])) == 1, str(data)[:200])

    status, data = request(base, "POST", "/api/send",
                           {"user": carol, "id": "", "message2": f"user/{bob}",
                            "message": "второе входящее", "mid": f"selftest-{suffix}-carol"})
    ok_carol = status == 200 and data.get("ok")
    if not ok_carol:
        status, data = request(base, "POST", "/api/login",
                               {"user": carol, "password": password})
        carol_token = data.get("token", "")
        status, data = request(base, "POST", "/api/send",
                               {"user": carol, "id": data.get("id", ""), "message2": f"user/{bob}",
                                "message": "второе входящее", "mid": f"selftest-{suffix}-carol"},
                               token=carol_token)
    check("второе входящее отправлено", status == 200 and data.get("ok"), str(data))

    status, data = request(base, "GET", "/api/inbox?after=0&wait=0", token=bob_token)
    texts = [item.get("message") for item in data.get("messages", [])]
    check("курсор inbox отдаёт сообщения из разных веток",
          status == 200 and envelope["message"] in texts and "второе входящее" in texts,
          str(texts)[:200])

    status, filtered = request(
        base, "GET", f"/api/inbox?after=0&wait=0&message2=user/{alice}", token=bob_token)
    filtered_texts = [item.get("message") for item in filtered.get("messages", [])]
    status, again = request(base, "GET", "/api/inbox?after=0&wait=0", token=bob_token)
    again_texts = [item.get("message") for item in again.get("messages", [])]
    check("фильтр inbox не удаляет сообщения других веток",
          status == 200 and envelope["message"] in filtered_texts and
          "второе входящее" in again_texts, str(filtered_texts)[:200])
    status, later = request(
        base, "GET", f"/api/inbox?after={filtered.get('cursor', 0)}&wait=0",
        token=bob_token)
    later_texts = [item.get("message") for item in later.get("messages", [])]
    check("фильтр не сдвигает общий курсор",
          "второе входящее" in later_texts, str(later_texts)[:200])
    status, stale = request(base, "GET", "/api/inbox?after=999999&wait=0",
                            token=bob_token)
    check("устаревший курсор после сброса базы не блокирует inbox",
          status == 200 and isinstance(stale.get("messages"), list), str(stale)[:200])

    status, data = request(base, "GET", "/api/dialogs", token=bob_token)
    alice_dialog = next((d for d in data.get("direct", [])
                         if str(d.get("peer", "")).lower() == alice.lower()), {})
    check("непрочитанный личный чат виден получателю",
          int(alice_dialog.get("unread", 0)) > 0, str(alice_dialog))

    print("\n4) Long-poll доставка")
    status, data = request(base, "GET",
                            f"/api/inbox?user={bob}&password={password}&wait=5")
    check("входящие дождались сообщения",
          status == 200 and any(m.get("message") == envelope["message"]
                                for m in data.get("messages", [])), str(data)[:200])

    status, data = request(base, "GET", "/api/dialogs", token=bob_token)
    alice_dialog = next((d for d in data.get("direct", [])
                         if str(d.get("peer", "")).lower() == alice.lower()), {})
    check("inbox сам по себе не снимает непрочитанные",
          int(alice_dialog.get("unread", 0)) > 0, str(alice_dialog))
    status, data = request(base, "GET",
                           f"/api/history?with=user/{alice}", token=bob_token)
    check("история доступна получателю", status == 200 and data.get("ok"), str(data)[:200])
    status, data = request(base, "GET", "/api/dialogs", token=bob_token)
    alice_dialog = next((d for d in data.get("direct", [])
                         if str(d.get("peer", "")).lower() == alice.lower()), {})
    check("прочитанная история сбрасывает счётчик",
          int(alice_dialog.get("unread", 0)) == 0, str(alice_dialog))

    print("\n5) История")
    status, data = request(base, "GET",
                            f"/api/history?user={alice}&password={password}&with=user/{bob}")
    check("история доступна", status == 200 and data.get("messages"), str(data)[:200])
    check("сообщение с одним mid хранится один раз",
          sum(1 for m in data.get("messages", []) if m.get("mid") == envelope["mid"]) == 1)
    check("в истории пароль не светится",
          all(m.get("password") == "***" for m in data.get("messages", [])))

    status, data = request(base, "POST", "/api/message/edit", {
        "user": alice, "password": password, "message2": f"user/{bob}",
        "mid": envelope["mid"], "message": "Изменённый текст",
    })
    check("автор изменил сообщение", status == 200 and data.get("ok"), str(data))

    status, data = request(base, "GET",
                            f"/api/history?user={alice}&password={password}&with=user/{bob}")
    check("изменение сохранено",
          any(m.get("mid") == envelope["mid"] and m.get("message") == "Изменённый текст"
              for m in data.get("messages", [])), str(data)[:200])

    status, data = request(base, "POST", "/api/message/edit", {
        "user": bob, "password": password, "message2": f"user/{alice}",
        "mid": envelope["mid"], "message": "Попытка чужого изменения",
    }, token=bob_token)
    check("чужой пользователь не может редактировать сообщение",
          status == 403 and data.get("error") == "not_author", str(data))

    status, data = request(base, "POST", "/api/message/delete", {
        "user": alice, "password": password, "message2": f"user/{bob}",
        "mid": envelope["mid"],
    })
    check("автор удалил сообщение у всех", status == 200 and data.get("ok"), str(data))

    status, data = request(base, "GET",
                            f"/api/history?user={alice}&password={password}&with=user/{bob}")
    check("удалённое сообщение исчезло из истории",
          not any(m.get("mid") == envelope["mid"] for m in data.get("messages", [])), str(data)[:200])

    print("\n6) Группы")
    group = f"testgrp_{suffix}"
    status, data = request(base, "POST", "/api/group/create",
                            {"user": alice, "password": password, "group": group})
    check("группа создана", status == 200 and data.get("ok"), str(data))

    status, data = request(base, "GET",
                            f"/api/history?user={bob}&password={password}&with=group/{group}")
    check("не-участник не читает историю группы",
          status == 403 and data.get("error") == "not_member", str(data))

    status, data, _ = multipart_request(
        base, f"/api/upload?message2=group/{group}", "blocked.txt",
        b"blocked", "text/plain", token=bob_token)
    check("не-участник не загружает файлы в группу",
          status == 403 and data.get("error") == "not_member", str(data))

    status, data = request(base, "POST", "/api/group/join",
                            {"user": bob, "password": password, "group": group})
    check("второй юзер вступил", status == 200 and data.get("ok"), str(data))

    shared_mid = f"selftest-{suffix}-shared"
    status, data = request(base, "POST", "/api/send",
                           {"user": alice, "id": alice_id, "message2": f"group/{group}",
                            "message": "mid от Alice", "mid": shared_mid}, token=token)
    check("первый автор с общим mid отправлен", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "POST", "/api/send",
                           {"user": bob, "id": bob_id, "message2": f"group/{group}",
                            "message": "mid от Bob", "mid": shared_mid}, token=bob_token)
    check("общий mid от второго автора не поглощён",
          status == 200 and data.get("ok") and not data.get("duplicate"), str(data))
    status, data = request(base, "GET",
                           f"/api/history?with=group/{group}&limit=100", token=token)
    same_mid = [m for m in data.get("messages", []) if m.get("mid") == shared_mid]
    check("в истории два сообщения с одинаковым mid от разных авторов",
          len(same_mid) == 2, str(same_mid)[:200])

    # Скрытие должно различать авторов с одинаковым mid.
    status, data = request(base, "POST", "/api/message/hide",
                           {"message2": f"group/{group}", "mid": shared_mid,
                            "author": bob}, token=bob_token)
    check("скрытие у себя принимает автора с одинаковым mid",
          status == 200 and data.get("ok"), str(data))
    status, data = request(base, "GET",
                           f"/api/history?with=group/{group}&limit=100", token=bob_token)
    visible_shared = [m for m in data.get("messages", []) if m.get("mid") == shared_mid]
    check("скрытие одного автора не скрывает сообщение другого",
          len(visible_shared) == 1 and
          visible_shared[0].get("user", "").lower() == alice.lower(),
          str(visible_shared)[:200])
    status, data = request(base, "GET",
                           f"/api/history?with=group/{group}&limit=100", token=token)
    check("скрытое сообщение скрыто только у выбранного пользователя",
          len([m for m in data.get("messages", []) if m.get("mid") == shared_mid]) == 2,
          str(data)[:200])

    status, data = request(base, "POST", "/api/send",
                            {"user": bob, "id": bob_id, "password": password,
                             "message2": f"group/{group}",
                             "message": "сообщение в группу"})
    check("сообщение в группу отправлено", status == 200 and data.get("ok"), str(data))

    status, uploaded, _ = multipart_request(
        base, f"/api/upload?message2=group/{group}", "note.txt",
        b"hello attachment", "text/plain", token=token)
    check("вложение загрузилось", status == 200 and uploaded.get("ok"), str(uploaded))
    file_info = uploaded.get("file") or {}
    status, data = request(base, "POST", "/api/send", {
        "user": alice, "id": alice_id, "message2": f"group/{group}",
        "message": "сообщение с вложением", "mid": f"selftest-{suffix}-file",
        "file": {"id": file_info.get("id")},
    }, token=token)
    check("сообщение с вложением принято", status == 200 and data.get("ok"), str(data))

    status, html_file, _ = multipart_request(
        base, f"/api/upload?message2=group/{group}", "page.html",
        b"<script>alert(1)</script>", "text/html", token=token)
    check("HTML-вложение загружено как неисполняемый файл",
          status == 200 and html_file.get("ok"), str(html_file))
    html_id = (html_file.get("file") or {}).get("id")
    status, headers, _ = raw_request(base, f"/api/file?id={html_id}")
    disposition = str(headers.get("Content-Disposition", "")).lower()
    check("HTML скачивается, а не открывается как страница",
          status == 200 and disposition.startswith("attachment") and
          "sandbox" in str(headers.get("Content-Security-Policy", "")) and
          headers.get("Access-Control-Allow-Origin") == "*",
          disposition)

    status, data = request(base, "GET",
                            f"/api/inbox?user={alice}&password={password}&wait=5")
    check("участник получил групповое сообщение",
          any(m.get("message2") == f"group/{group}" for m in data.get("messages", [])),
          str(data)[:200])

    status, data = request(base, "GET", f"/api/groups?user={alice}&password={password}")
    check("группа видна в списке",
          any(g.get("name") == group for g in data.get("groups", [])), str(data)[:200])

    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    status, avatar, _ = multipart_request(
        base, f"/api/group/avatar?group={group}", "avatar.png", png,
        "image/png", token=token)
    check("создатель загрузил аватар группы",
          status == 200 and avatar.get("ok") and (avatar.get("avatar") or {}).get("id"),
          str(avatar))
    status, denied, _ = multipart_request(
        base, f"/api/group/avatar?group={group}", "avatar.png", png,
        "image/png", token=bob_token)
    check("не-создатель не меняет аватар группы",
          status == 403 and denied.get("error") == "not_owner", str(denied))
    status, data = request(base, "GET", "/api/groups", token=token)
    check("аватар группы появился в списке",
          any(g.get("name") == group and (g.get("avatar") or {}).get("id")
              for g in data.get("groups", [])), str(data)[:200])

    renamed = f"renamed_{suffix}"
    status, data = request(base, "POST", "/api/group/create",
                           {"group": renamed}, token=token)
    check("группа для переименования создана", status == 200 and data.get("ok"), str(data))
    request(base, "POST", "/api/group/join", {"group": renamed}, token=bob_token)
    status, before = request(base, "GET", "/api/inbox?after=0&wait=0", token=bob_token)
    rename_cursor = before.get("cursor", 0)
    status, data = request(base, "POST", "/api/group/rename",
                           {"group": renamed, "name": renamed + "_new"}, token=token)
    check("группа переименована", status == 200 and data.get("ok"), str(data))
    status, events = request(
        base, "GET", f"/api/inbox?after={rename_cursor}&wait=0", token=bob_token)
    check("участник получил событие переименования",
          any(item.get("event") == "group_renamed" for item in events.get("messages", [])),
          str(events)[:300])

    status, before = request(base, "GET", "/api/inbox?after=0&wait=0", token=token)
    clear_cursor = before.get("cursor", 0)
    status, data = request(base, "POST", "/api/group/clear_history",
                            {"user": alice, "password": password, "group": group})
    check("создатель очистил историю группы", status == 200 and data.get("ok"), str(data))
    status, events = request(
        base, "GET", f"/api/inbox?after={clear_cursor}&wait=0", token=token)
    check("участник получил событие очистки истории",
          any(item.get("event") == "history_cleared" for item in events.get("messages", [])),
          str(events)[:300])

    status, data = request(base, "GET",
                            f"/api/history?user={alice}&password={password}&with=group/{group}")
    check("история группы пуста", status == 200 and not data.get("messages"), str(data)[:200])

    status, data = request(base, "POST", "/api/group/clear_history",
                            {"user": bob, "password": password, "group": group})
    check("не-создатель не может очистить историю группы",
          status == 403 and data.get("error") == "not_owner", str(data))

    clear_mid = f"selftest-{suffix}-direct-clear"
    status, data = request(base, "POST", "/api/send",
                           {"user": alice, "id": alice_id, "message2": f"user/{bob}",
                            "message": "перед очисткой", "mid": clear_mid}, token=token)
    check("сообщение перед очисткой отправлено", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "POST", "/api/group/direct_clear_history",
                            {"user": alice, "password": password, "peer": bob})
    check("личная история очищена", status == 200 and data.get("ok"), str(data))

    status, data = request(base, "GET",
                            f"/api/history?user={alice}&password={password}&with=user/{bob}")
    check("история личного чата пуста", status == 200 and not data.get("messages"), str(data)[:200])
    status, data = request(base, "GET",
                           f"/api/history?with=user/{alice}", token=bob_token)
    check("локальная очистка не удаляет историю собеседника",
          any(m.get("mid") == clear_mid for m in data.get("messages", [])), str(data)[:200])

    local_mid = f"selftest-{suffix}-local-clear"
    status, data = request(base, "POST", "/api/send",
                           {"user": alice, "id": alice_id, "message2": f"user/{bob}",
                            "message": "локальная очистка", "mid": local_mid}, token=token)
    check("сообщение перед локальной очисткой отправлено",
          status == 200 and data.get("ok"), str(data))
    status, data = request(base, "POST", "/api/message/hide",
                           {"message2": f"user/{alice}", "mid": local_mid,
                            "author": alice}, token=bob_token)
    check("сообщение скрыто только у получателя", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "GET",
                           f"/api/history?with=user/{alice}", token=bob_token)
    check("скрытое сообщение исчезло у получателя",
          not any(m.get("mid") == local_mid for m in data.get("messages", [])), str(data)[:200])
    status, data = request(base, "GET",
                           f"/api/history?with=user/{bob}", token=token)
    check("скрытое сообщение осталось у отправителя",
          any(m.get("mid") == local_mid for m in data.get("messages", [])), str(data)[:200])

    status, data = request(base, "POST", "/api/send",
                           {"user": alice, "id": alice_id, "message2": f"group/{group}",
                            "message": "тот же mid в группе", "mid": local_mid}, token=token)
    check("тот же mid отправлен в группу", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "GET",
                           f"/api/history?with=group/{group}", token=bob_token)
    check("скрытие в личном чате не затрагивает группу",
          any(m.get("mid") == local_mid for m in data.get("messages", [])), str(data)[:200])

    print("\n7) Служебные роуты")
    status, data = request(base, "GET", "/health")
    check("health отвечает", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "GET", "/api/public")
    check("public отвечает", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "GET", "/api/nope")
    check("несуществующий роут -> 404", status == 404 and data.get("error") == "not_found")

    uploader = f"upload_{suffix}"
    status, data = request(base, "POST", "/api/register",
                           {"user": uploader, "password": password})
    check("юзер для проверки лимита загрузок создан", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "POST", "/api/login", {"user": uploader, "password": password})
    upload_token = data.get("token", "")
    upload_ok = True
    for index in range(10):
        status, uploaded, _ = multipart_request(
            base, f"/api/upload?message2=user/{alice}", f"u{index}.txt",
            b"x", "text/plain", token=upload_token)
        upload_ok = upload_ok and status == 200 and uploaded.get("ok")
    check("десять быстрых загрузок разрешены", upload_ok)
    status, blocked_upload, _ = multipart_request(
        base, f"/api/upload?message2=user/{alice}", "overflow.txt",
        b"x", "text/plain", token=upload_token)
    check("одиннадцатая загрузка ограничена",
          status == 429 and blocked_upload.get("error") == "rate_limited",
          str(blocked_upload))

    status, data = request(base, "POST", "/api/logout", {}, token=token)
    check("logout отзывает токен", status == 200 and data.get("ok"), str(data))
    status, data = request(base, "GET", "/api/dialogs", token=token)
    check("отозванный токен больше не работает", status == 401, str(data))

    print("\n8) Имена архивов")
    import archive as archive_module
    check("группа не совпадает с личным чатом",
          archive_module.group_file("z") != archive_module.direct_file("group", "z"))
    check("пары с дефисом не совпадают",
          archive_module.direct_file("a-b", "c") != archive_module.direct_file("a", "b-c"))
    check("разделитель пары кодируется",
          archive_module.direct_file("a~b", "c") != archive_module.direct_file("a", "b~c"),
          archive_module.direct_file("a~b", "c"))

    if update_test:
        print("\n9) Обновление клиента")
        import update_store as update_store_module

        client_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "Client"))
        if client_dir not in sys.path:
            sys.path.insert(0, client_dir)
        import updater as client_updater

        fake_exe = b"MZ" + (b"meowmess-update-test" * 100)
        source_exe = os.path.join(tempfile.gettempdir(), f"meowmess-update-{suffix}.exe")
        with open(source_exe, "wb") as fh:
            fh.write(fake_exe)
        try:
            manifest = update_store_module.publish(
                source_exe, "9.9.9", "test update", update_store_module.UPDATE_DIR)
            status, data = request(base, "GET", "/api/update")
            check("сервер отдаёт манифест обновления",
                  status == 200 and data.get("ok") and data.get("version") == "9.9.9" and
                  data.get("sha256") == manifest["sha256"], str(data))
            status, headers, body = raw_request(base, "/api/update/download")
            check("сервер отдаёт сам EXE обновления",
                  status == 200 and body == fake_exe and
                  headers.get("Content-Length") == str(len(fake_exe)) and
                  "attachment" in str(headers.get("Content-Disposition", "")),
                  f"status={status}, size={len(body)}")

            info = client_updater.fetch_update(base)
            check("updater читает манифест сервера",
                  info.version == "9.9.9" and info.size == len(fake_exe) and
                  info.sha256 == manifest["sha256"], str(info))
            with tempfile.TemporaryDirectory(prefix="meowmess-updater-") as download_dir:
                downloaded = client_updater.download_update(info, download_dir)
                with open(downloaded, "rb") as fh:
                    downloaded_body = fh.read()
                check("updater скачивает и проверяет EXE",
                      downloaded_body == fake_exe and
                      client_updater.sha256_file(downloaded) == manifest["sha256"],
                      downloaded)

                # Проверка хеша и размера не должна зависеть от того, что
                # сервер честно заполнил необязательные поля манифеста.
                bad_hash = client_updater.UpdateInfo(
                    version=info.version, url=info.url, sha256="0" * 64,
                    size=info.size, source_api=info.source_api)
                try:
                    client_updater.download_update(bad_hash, download_dir)
                    bad_hash_rejected = False
                except RuntimeError:
                    bad_hash_rejected = True
                missing_hash = client_updater.UpdateInfo(
                    version=info.version, url=info.url, sha256="",
                    size=info.size, source_api=info.source_api)
                try:
                    client_updater.download_update(missing_hash, download_dir)
                    missing_hash_rejected = False
                except RuntimeError:
                    missing_hash_rejected = True
                check("updater требует корректный SHA-256 и размер",
                      bad_hash_rejected and missing_hash_rejected)

                target = os.path.join(download_dir, "MeowMess.exe")
                with open(target, "wb") as fh:
                    fh.write(b"old")
                client_updater.install_downloaded(downloaded, target)
                with open(target, "rb") as fh:
                    installed = fh.read()
                check("updater атомарно заменяет клиент", installed == fake_exe)

            best, errors = client_updater.fetch_best_update(
                [base, "http://127.0.0.1:9"], timeout=1.0)
            check("updater выбирает сервер с последней версией",
                  best is not None and best.version == "9.9.9", str(errors))
            check("сравнение версий корректно",
                  client_updater.is_newer("1.3.0", "1.2.9") and
                  not client_updater.is_newer("1.3", "1.3.0") and
                  client_updater.is_newer("2.0", "1.99.99"))

            # timeout=0 у wait_for_process означает «ждать без предела».
            # Регрессия: старое условие возвращал управление сразу, и ветка
            # «Позже» устанавливала обновление при ещё живом клиенте.
            wait_dummy = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(0.8)"])
            wait_started = time.monotonic()
            client_updater.wait_for_process(wait_dummy.pid, timeout=0)
            wait_elapsed = time.monotonic() - wait_started
            wait_dummy.wait(timeout=5)
            check("ожидание без таймаута дожидается закрытия клиента",
                  wait_elapsed >= 0.5, f"elapsed={wait_elapsed:.3f}")

            # Полный сценарий «Позже»: updater ждёт закрытия клиента и только
            # после этого заменяет EXE. Окно здесь не показываем — выбор
            # пользователя подменён для автоматического теста.
            original_app_data = client_updater.app_data_dir
            original_update_dir = client_updater.update_dir
            original_window = client_updater.show_update_window
            original_restart = client_updater.restart_client
            try:
                with tempfile.TemporaryDirectory(prefix="meowmess-later-") as flow_dir:
                    client_updater.app_data_dir = lambda: flow_dir
                    client_updater.update_dir = lambda: os.path.join(flow_dir, "updates")
                    client_updater.show_update_window = lambda info, current: "later"
                    client_updater.restart_client = lambda target, api: None
                    later_target = os.path.join(flow_dir, "MeowMess.exe")
                    with open(later_target, "wb") as fh:
                        fh.write(b"old-client")
                    dummy = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(1.2)"])
                    result = client_updater.main([
                        "--api", base,
                        "--current-version", "1.0.0",
                        "--client-pid", str(dummy.pid),
                        "--target-exe", later_target,
                    ])
                    dummy.wait(timeout=5)
                    with open(later_target, "rb") as fh:
                        later_body = fh.read()
                    check("«Позже» устанавливает обновление после закрытия клиента",
                          result == 0 and later_body == fake_exe)

                    client_updater.show_update_window = lambda info, current: "install"
                    immediate_target = os.path.join(flow_dir, "Immediate.exe")
                    with open(immediate_target, "wb") as fh:
                        fh.write(b"old-client")
                    dummy = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(30)"])
                    result = client_updater.main([
                        "--api", base,
                        "--current-version", "1.0.0",
                        "--client-pid", str(dummy.pid),
                        "--target-exe", immediate_target,
                    ])
                    try:
                        dummy.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        dummy.kill()
                    with open(immediate_target, "rb") as fh:
                        immediate_body = fh.read()
                    check("«Скачать» сразу закрывает клиент и устанавливает обновление",
                          result == 0 and immediate_body == fake_exe)
            finally:
                client_updater.app_data_dir = original_app_data
                client_updater.update_dir = original_update_dir
                client_updater.show_update_window = original_window
                client_updater.restart_client = original_restart
        finally:
            try:
                os.remove(source_exe)
            except OSError:
                pass


def main() -> int:
    from console import setup_console

    setup_console()
    use_temp = "--temp" in sys.argv
    temp_dir = None
    if use_temp:
        temp_dir = tempfile.mkdtemp(prefix="meowmess-test-")

    import archive as archive_module
    import file_store as file_store_module
    import server as server_module
    import update_store as update_store_module

    if temp_dir:
        server_module.DATA_DIR = temp_dir
        server_module.App.__init__.__globals__["DATA_DIR"] = temp_dir
        archive_module.CHAT_DIR = os.path.join(temp_dir, "cloude", "chat")
        file_store_module.FILES_DIR = os.path.join(temp_dir, "cloude", "files")
        file_store_module.INDEX_FILE = os.path.join(file_store_module.FILES_DIR, "index.json")
        update_store_module.UPDATE_DIR = os.path.join(temp_dir, "updates")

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
        run_tests(base, temp_dir or server_module.DATA_DIR, update_test=bool(temp_dir))
    finally:
        httpd.shutdown()
        httpd.server_close()
        if server_module.Handler.app is not None:
            server_module.Handler.app.close()
            server_module.Handler.app = None
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)

    print("\n" + "=" * 50)
    print(f"  Пройдено: {PASSED}   Провалено: {FAILED}")
    print("=" * 50)
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
