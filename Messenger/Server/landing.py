# -*- coding: utf-8 -*-
"""
Страница-заставка для корня "/" — вместо JSON-404.

Показывает состояние сервера, публичный адрес (подтягивается живым JS-запросом
к /api/public) и список API-роутов.
"""

from __future__ import annotations

import html
from typing import Any, Dict

PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name} — сервер мессенджера</title>
<style>
  :root {{
    --bg: #0f1115;
    --panel: #171a21;
    --panel2: #1d212a;
    --line: #262b36;
    --fg: #e6e8ee;
    --muted: #8b93a7;
    --accent: #7aa2f7;
    --ok: #7bd88f;
    --warn: #e0af68;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 40px 20px;
    background: var(--bg); color: var(--fg);
    font: 15px/1.6 -apple-system, "Segoe UI", Roboto, Consolas, monospace;
  }}
  .wrap {{ max-width: 900px; margin: 0 auto; }}
  header {{
    display: flex; align-items: center; gap: 14px;
    border-bottom: 1px solid var(--line); padding-bottom: 18px; margin-bottom: 26px;
  }}
  .logo {{
    width: 46px; height: 46px; border-radius: 12px;
    background: linear-gradient(135deg, var(--accent), #bb9af7);
    display: grid; place-items: center; font-size: 24px;
  }}
  h1 {{ margin: 0; font-size: 22px; letter-spacing: .3px; }}
  .sub {{ color: var(--muted); font-size: 13px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(215px, 1fr)); gap: 14px; }}
  .card {{
    background: var(--panel); border: 1px solid var(--line);
    border-radius: 12px; padding: 16px 18px;
  }}
  .card h2 {{
    margin: 0 0 10px; font-size: 12px; text-transform: uppercase;
    letter-spacing: 1.1px; color: var(--muted); font-weight: 600;
  }}
  .big {{ font-size: 19px; word-break: break-all; }}
  .num {{ font-size: 26px; color: var(--accent); }}
  .ok {{ color: var(--ok); }}
  .warn {{ color: var(--warn); }}
  .url {{ color: var(--accent); word-break: break-all; }}
  a {{ color: var(--accent); }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 4px; }}
  td {{ padding: 6px 0; vertical-align: top; border-bottom: 1px solid var(--line); }}
  td:first-child {{ color: var(--ok); white-space: nowrap; padding-right: 16px; width: 1%; }}
  td:nth-child(2) {{ color: var(--muted); white-space: nowrap; padding-right: 16px; }}
  code {{
    background: var(--panel2); border: 1px solid var(--line); border-radius: 5px;
    padding: 1px 6px; font-size: 13px;
  }}
  pre {{
    background: var(--panel2); border: 1px solid var(--line); border-radius: 10px;
    padding: 14px 16px; overflow-x: auto; font-size: 13px;
  }}
  footer {{ color: var(--muted); font-size: 12px; margin-top: 26px; }}
  .pill {{
    display: inline-block; padding: 2px 9px; border-radius: 999px;
    background: var(--panel2); border: 1px solid var(--line); font-size: 12px;
  }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="logo">&#128172;</div>
    <div>
      <h1>{name} <span class="pill">v{version}</span></h1>
      <div class="sub">сервер мессенджера &middot; HTTP/JSON &middot; {time}</div>
    </div>
  </header>

  <div class="grid">
    <div class="card">
      <h2>Статус</h2>
      <div class="num ok">работает</div>
      <div class="sub">uptime {uptime}</div>
    </div>
    <div class="card">
      <h2>Публичный адрес</h2>
      <div class="big url" id="pub">{public_url}</div>
      <div class="sub" id="provider">туннель: {provider}</div>
    </div>
    <div class="card">
      <h2>Ваш IP</h2>
      <div class="big" id="ip">{public_ip}</div>
      <div class="sub">определён через ipify</div>
    </div>
    <div class="card">
      <h2>База</h2>
      <div class="num">{users}</div>
      <div class="sub">пользователей &middot; {groups} групп</div>
    </div>
  </div>

  <div class="card" style="margin-top:14px">
    <h2>API</h2>
    <table>
      <tr><td>POST</td><td>/api/register</td><td>регистрация: <code>{{user, password}}</code></td></tr>
      <tr><td>POST</td><td>/api/login</td><td>вход: <code>{{user, password}}</code> &rarr; токен</td></tr>
      <tr><td>POST</td><td>/api/send</td><td>отправить сообщение (user/<ник> или group/<имя>)</td></tr>
      <tr><td>GET</td><td>/api/inbox</td><td>входящие, long-polling: <code>?wait=30</code></td></tr>
      <tr><td>GET</td><td>/api/history</td><td>история: <code>?with=user/sigma</code></td></tr>
      <tr><td>POST</td><td>/api/group/create</td><td>создать группу: <code>{{user, password, group}}</code></td></tr>
      <tr><td>POST</td><td>/api/group/join</td><td>вступить в группу</td></tr>
      <tr><td>POST</td><td>/api/group/leave</td><td>выйти из группы</td></tr>
      <tr><td>GET</td><td>/api/groups</td><td>мои группы</td></tr>
      <tr><td>GET</td><td>/api/public</td><td>публичный адрес сервера</td></tr>
      <tr><td>GET</td><td>/api/info</td><td>сведения о сервере</td></tr>
      <tr><td>GET</td><td>/health</td><td>healthcheck</td></tr>
    </table>
  </div>

  <div class="card" style="margin-top:14px">
    <h2>Формат сообщения</h2>
<pre>{{
  "user":    "Mognul",
  "id":      "0001",
  "password":"<ваш пароль>",
  "message2":"user/sigma",
  "message": "Здаров братиш как дела у меня кайф"
}}</pre>
    <div class="sub" style="margin-top:10px">
      <code>message2</code> = <code>user/<ник></code> или <code>group/<имя></code>.
      Пароль никогда не публикуется на странице сервера. Используйте собственный
      пароль или <code>Authorization: Bearer <токен></code>.
    </div>
  </div>

  <footer>Консольный клиент: <code>cd ../Client && python client.py</code></footer>
</div>

<script>
(function () {{
  var el = document.getElementById('pub');
  var pr = document.getElementById('provider');
  var ip = document.getElementById('ip');
  function tick() {{
    fetch('/api/public', {{headers: {{'bypass-tunnel-reminder': 'true'}}}})
      .then(function (r) {{ return r.json(); }})
      .then(function (d) {{
        var p = (d && d.public) || {{}};
        if (p.public_url) el.textContent = p.public_url;
        if (p.provider) pr.textContent = 'туннель: ' + p.provider;
        if (p.public_ip) ip.textContent = p.public_ip;
      }})
      .catch(function () {{}});
  }}
  setInterval(tick, 5000);
  tick();
}})();
</script>
</body>
</html>
"""


def render(info: Dict[str, Any]) -> str:
    """Собирает HTML-страницу из словаря с информацией о сервере."""
    return PAGE.format(
        name=html.escape(str(info.get("name", "MeowMess"))),
        version=html.escape(str(info.get("version", "1.0"))),
        time=html.escape(str(info.get("time", ""))),
        uptime=html.escape(str(info.get("uptime", "-"))),
        public_url=html.escape(str(info.get("public_url") or "туннель не поднят")),
        provider=html.escape(str(info.get("provider") or "нет")),
        public_ip=html.escape(str(info.get("public_ip") or "не определён")),
        users=info.get("users", 0),
        groups=info.get("groups", 0),
    )
