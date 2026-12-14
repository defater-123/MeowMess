# -*- coding: utf-8 -*-
"""
Менеджер бесплатных туннелей — выводит сервер наружу и запоминает публичный адрес.

Проверено из России (декабрь 2026): туннель поднимается на этой машине, затем
публичный URL опрашивается с четырёх российских узлов check-host.net.

  localtunnel  ✅ 4/4 узла из РФ отдали ответ нашего сервера — рабочий вариант
                    (медленно: 0.7–3.4 с). Interstitial лечится заголовком
                    bypass-tunnel-reminder: true (его шлёт сервер и клиент)
  cloudflare   ❌ локально работает (--protocol http2), но из РФ отдаёт 530:
                    туннель до клиента не доходит
  serveo       ❌ из РФ 502 Bad Gateway; нужен заголовок
                    serveo-skip-browser-warning: true
  localhost.run ❌ SSH-соединение закрывается сервером
  pinggy       ❌ требует publickey/password, анонимный доступ отключили
  tunnelmole   ⚠️ URL выдаётся, но отдаёт свою страницу вместо туннеля
  ngrok        ⚠️ требует бесплатный аккаунт + authtoken (поддержан, если есть)
  bore         ❌ порт 7835 (control) в РФ заблокирован

Важно: SSH-туннели поднимаем на порту 443 — исходящий SSH/22 в РФ режется.

Менеджер перебирает провайдеры по очереди, берёт первый рабочий, пишет адрес
в data/server.json и следит за процессом: если туннель упал — поднимает следующий.

Запуск отдельно:  python tunnel.py --port 8080
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
BIN_DIR = os.path.join(BASE_DIR, "bin")
SERVER_JSON = os.path.join(DATA_DIR, "server.json")

GITHUB_CLOUDFLARED = "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ===========================================================================
#  Загрузка cloudflared
# ===========================================================================
def ensure_cloudflared(explicit_path: Optional[str] = None) -> Optional[str]:
    """Находит (или скачивает) бинарь cloudflared. None — если не вышло."""
    if explicit_path and os.path.isfile(explicit_path):
        return explicit_path

    found = shutil.which("cloudflared")
    if found:
        return found

    local = os.path.join(BIN_DIR, "cloudflared.exe")
    if os.path.isfile(local):
        return local

    os.makedirs(BIN_DIR, exist_ok=True)
    print("[tunnel] скачиваю cloudflared...")
    try:
        req = urllib.request.Request(GITHUB_CLOUDFLARED,
                                     headers={"User-Agent": "MeowMess-tunnel"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            release = json.loads(resp.read().decode("utf-8"))
        asset = next(a for a in release["assets"] if a["name"] == "cloudflared-windows-amd64.exe")
        with urllib.request.urlopen(asset["browser_download_url"], timeout=180) as resp, \
                open(local, "wb") as fh:
            shutil.copyfileobj(resp, fh)
        print(f"[tunnel] cloudflared скачан: {local}")
        return local
    except Exception as exc:
        print(f"[tunnel] не удалось скачать cloudflared: {exc}")
        return None


# ===========================================================================
#  Провайдеры
# ===========================================================================
class Provider:
    """Один способ вывести порт в интернет."""

    def __init__(self, name: str, builder: Callable[[int], Optional[List[str]]],
                 pattern: Optional[str] = None,
                 url_from_api: Optional[Callable[[], Optional[str]]] = None,
                 note: str = "",
                 on_failure: Optional[Callable[[], None]] = None,
                 on_success: Optional[Callable[[], None]] = None,
                 preferred_host: str = "") -> None:
        self.name = name
        self._builder = builder
        self.pattern = re.compile(pattern) if pattern else None
        self._url_from_api = url_from_api
        self.note = note
        self.on_failure = on_failure
        self.on_success = on_success
        # Постоянный адрес, который надо вернуть: localtunnel отдает случайный,
        # если запрошенный поддомен ещё «остывает» после прошлого туннеля.
        self.preferred_host = preferred_host.lower().rstrip("/")

    def build(self, port: int) -> Optional[List[str]]:
        try:
            return self._builder(port)
        except Exception:
            return None


def _which(*names: str) -> Optional[str]:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def _ngrok_api_url() -> Optional[str]:
    try:
        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for tunnel in data.get("tunnels", []):
            if tunnel.get("public_url"):
                return tunnel["public_url"]
    except Exception:
        pass
    return None


def build_providers(config: Dict[str, Any]) -> List[Provider]:
    tunnel_cfg = config.get("tunnel", {}) or {}
    providers: List[Provider] = []

    # ---------------------------------------------------------- Cloudflare
    def _cloudflare(port: int) -> Optional[List[str]]:
        binary = ensure_cloudflared(tunnel_cfg.get("cloudflared_path"))
        if not binary:
            return None
        # --protocol http2 обязателен: QUIC/UDP-7844 в РФ блокируется.
        return [binary, "tunnel", "--url", f"http://127.0.0.1:{port}",
                "--no-autoupdate", "--protocol", "http2"]

    providers.append(Provider(
        "cloudflare", _cloudflare,
        pattern=r"https://[a-z0-9\-]+\.trycloudflare\.com",
        note="основной: бесплатно, без аккаунта, HTTPS",
    ))

    # -------------------------------------------------------------- Serveo
    def _serveo(port: int) -> Optional[List[str]]:
        ssh = _which("ssh")
        if not ssh:
            return None
        subdomain = tunnel_cfg.get("serveo_subdomain")
        remote = f"{subdomain}:80:127.0.0.1:{port}" if subdomain else f"80:127.0.0.1:{port}"
        # Порт 443 вместо 22: в РФ исходящий SSH/22 часто режется, 443 — проходит.
        return [ssh, "-p", "443", "-R", remote, "serveo.net",
                "-o", "StrictHostKeyChecking=no", "-o", "ServerAliveInterval=30"]

    providers.append(Provider(
        "serveo", _serveo,
        pattern=r"https://[a-z0-9\.\-]+\.(?:serveo\.net|serveousercontent\.com)",
        note="резерв: SSH через 443, interstitial снимается заголовком",
    ))

    # ------------------------------------------------------- localhost.run
    def _localhost_run(port: int) -> Optional[List[str]]:
        ssh = _which("ssh")
        if not ssh:
            return None
        return [ssh, "-p", "443", "-R", f"80:127.0.0.1:{port}", "nokey@localhost.run",
                "-o", "StrictHostKeyChecking=no", "-o", "ServerAliveInterval=30"]

    providers.append(Provider(
        "localhost.run", _localhost_run,
        pattern=r"https://[a-z0-9\-]+\.(?:lhr\.life|lhr\.rocks|localhost\.run)",
        note="резерв: SSH через 443, без регистрации",
    ))

    # -------------------------------------------------------------- Pinggy
    def _pinggy(port: int) -> Optional[List[str]]:
        ssh = _which("ssh")
        if not ssh:
            return None
        return [ssh, "-T", "-p", "443", "-R0:127.0.0.1:" + str(port), "free.pinggy.io",
                "-o", "StrictHostKeyChecking=no", "-o", "ServerAliveInterval=30"]

    providers.append(Provider(
        "pinggy", _pinggy,
        pattern=r"https?://[a-z0-9\-]+\.(?:proxy\.pinggy\.(?:link|io|is)|free\.pinggy\.io)",
        note="резерв: SSH через 443, бесплатно 60 минут за сессию",
    ))

    # ----------------------------------------------------------- tunnelmole
    def _tunnelmole(port: int) -> Optional[List[str]]:
        npx = _which("npx.cmd", "npx")
        if not npx:
            return None
        return [npx, "--yes", "tunnelmole", "start", str(port)]

    providers.append(Provider(
        "tunnelmole", _tunnelmole,
        pattern=r"https://[a-z0-9\-]+\.tunnelmole\.\w+",
        note="резерв: npx, без регистрации",
    ))

    # --------------------------------------------------------- localtunnel
    # Постоянный адрес: если поддомен свободен, он закрепляется за туннелем и
    # не меняется при перезапусках. Если его уже заняли — один раз уходим на
    # случайный поддомен, а на следующем запуске пробуем постоянный снова.
    subdomain = str(tunnel_cfg.get("localtunnel_subdomain") or "").strip()
    random_once = {"on": False}

    def _localtunnel(port: int) -> Optional[List[str]]:
        npx = _which("npx.cmd", "npx")
        if not npx:
            return None
        cmd = [npx, "--yes", "localtunnel", "--port", str(port)]
        if subdomain and not random_once["on"]:
            cmd += ["--subdomain", subdomain]
        return cmd

    def _lt_failed() -> None:
        if subdomain and not random_once["on"]:
            random_once["on"] = True
            print(f"[tunnel] поддомен {subdomain}.loca.lt занят — беру случайный")

    def _lt_ok() -> None:
        random_once["on"] = False

    providers.append(Provider(
        "localtunnel", _localtunnel,
        pattern=r"https://[a-z0-9\-]+\.loca\.lt",
        note="постоянный поддомен из config.json; заглушка лечится bypass-tunnel-reminder",
        on_failure=_lt_failed,
        on_success=_lt_ok,
        preferred_host=f"{subdomain}.loca.lt" if subdomain else "",
    ))

    # --------------------------------------------------------------- ngrok
    def _ngrok(port: int) -> Optional[List[str]]:
        binary = _which("ngrok")
        if not binary:
            return None
        token = tunnel_cfg.get("ngrok_authtoken")
        cmd = [binary, "http", str(port), "--log", "stdout"]
        if token:
            cmd += ["--authtoken", str(token)]
        return cmd

    providers.append(Provider(
        "ngrok", _ngrok, url_from_api=_ngrok_api_url,
        note="нужен бесплатный аккаунт + authtoken",
    ))

    # ---------------------------------------------------------------- bore
    def _bore(port: int) -> Optional[List[str]]:
        binary = _which("bore")
        if not binary:
            return None
        return [binary, "local", str(port), "--to", "bore.pub"]

    providers.append(Provider(
        "bore", _bore,
        pattern=r"bore\.pub:\d+",
        note="TCP-туннель; control-порт 7835 в РФ заблокирован",
    ))

    return providers


# ===========================================================================
#  Процесс туннеля
# ===========================================================================
class TunnelProcess:
    """Запускает команду провайдера и вылавливает из её вывода публичный URL."""

    def __init__(self, provider: Provider, cmd: List[str], port: int) -> None:
        self.provider = provider
        self.cmd = cmd
        self.port = port
        self.proc: Optional[subprocess.Popen] = None
        self.url: Optional[str] = None
        self.lines: List[str] = []
        self._url_event = threading.Event()
        self._done = threading.Event()
        self._lock = threading.Lock()

    def start(self) -> None:
        print(f"[tunnel] пробую {self.provider.name}: {' '.join(self.cmd[:4])} ...")
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            self.cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            for raw in self.proc.stdout:
                line = raw.rstrip()
                with self._lock:
                    self.lines.append(line)
                    if len(self.lines) > 400:
                        del self.lines[:-200]
                if self.provider.pattern and self.url is None:
                    match = self.provider.pattern.search(line)
                    if match:
                        candidate = match.group(0)
                        if not candidate.startswith("http"):
                            candidate = "https://" + candidate
                        self.url = candidate
                        self._url_event.set()
                        print(f"[tunnel] {self.provider.name} -> {candidate}")
                elif self.provider._url_from_api and self.url is None:
                    candidate = self.provider._url_from_api()
                    if candidate:
                        self.url = candidate
                        self._url_event.set()
                        print(f"[tunnel] {self.provider.name} -> {candidate}")
        except Exception:
            pass
        finally:
            self._done.set()
            self._url_event.set()

    def wait_for_url(self, timeout: float = 45.0) -> Optional[str]:
        # localtunnel/ngrok печатают URL не сразу — для ngrok опрашиваем API.
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.url:
                return self.url
            if self.provider._url_from_api:
                candidate = self.provider._url_from_api()
                if candidate:
                    self.url = candidate
                    return candidate
            if self._done.is_set() and self.proc is not None and self.proc.poll() is not None:
                # процесс умер — поищим URL в том, что он успел напечатать
                if self.provider.pattern:
                    with self._lock:
                        blob = "\n".join(self.lines)
                    match = self.provider.pattern.search(blob)
                    if match:
                        self.url = match.group(0)
                        return self.url
                return None
            time.sleep(0.5)
        return self.url

    def wait(self) -> None:
        while self.proc is not None and self.proc.poll() is None:
            time.sleep(1.0)

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            pid = self.proc.pid
            if os.name == "nt":
                # npx.cmd запускает node.exe-ребёнка; terminate() убивает только
                # родителя, и старый туннель остаётся висеть. Добиваем всё дерево.
                try:
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=10)
                except Exception:
                    pass
            try:
                self.proc.terminate()
                time.sleep(1.0)
                if self.proc.poll() is None:
                    self.proc.kill()
            except Exception:
                pass


# ===========================================================================
#  Менеджер
# ===========================================================================
class TunnelManager:
    def __init__(self, config: Dict[str, Any], port: int) -> None:
        self.config = config
        self.port = port
        self.tunnel_cfg = config.get("tunnel", {}) or {}
        self.providers = build_providers(config)
        self.order = self._provider_order()
        self.public_ip: Optional[str] = None
        self.active: Optional[TunnelProcess] = None
        self._stop = threading.Event()

    def stop(self) -> None:
        """Останавливает менеджер и дочерний процесс туннеля."""
        self._stop.set()
        active = self.active
        if active is not None:
            active.kill()
        self.active = None

    def _provider_order(self) -> List[Provider]:
        wanted = str(self.tunnel_cfg.get("provider", "auto")).lower()
        by_name = {p.name: p for p in self.providers}
        if wanted and wanted != "auto":
            provider = by_name.get(wanted)
            return [provider] if provider else []
        names = self.tunnel_cfg.get("providers") or [p.name for p in self.providers]
        ordered = [by_name[n] for n in names if n in by_name]
        for p in self.providers:
            if p not in ordered:
                ordered.append(p)

        # require_ru: оставляем только провайдеры, проверенные запросом из
        # России (список — в config.json -> tunnel.ru_verified). Иначе после
        # обрыва localtunnel сервер ушёл бы на serveo/cloudflare, которые из
        # РФ не открываются. Проверяется скриптом ru_probe.py.
        if self.tunnel_cfg.get("require_ru"):
            verified = [n for n in (self.tunnel_cfg.get("ru_verified") or [])
                        if n in by_name]
            if verified:
                allowed = [by_name[n] for n in verified]
                print(f"[tunnel] режим \"только из РФ\": {', '.join(verified)}")
                return allowed
        return ordered

    # ------------------------------------------------------------ public IP
    @staticmethod
    def fetch_public_ip() -> Optional[str]:
        for url in ("https://api.ipify.org?format=json", "https://ifconfig.me/ip"):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "MeowMess"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    raw = resp.read().decode("utf-8", "replace").strip()
                if raw.startswith("{"):
                    raw = json.loads(raw).get("ip", "")
                if raw:
                    return raw
            except Exception:
                continue
        return None

    # --------------------------------------------------------------- verify
    @staticmethod
    def _verify_once(url: str, timeout: float = 20.0) -> bool:
        health = url.rstrip("/") + "/health"
        req = urllib.request.Request(health, headers={"bypass-tunnel-reminder": "true",
                                                      "serveo-skip-browser-warning": "true",
                                                      "X-Pinggy-No-Screen": "true",
                                                      "User-Agent": "MeowMess-check"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return False
                body = resp.read().decode("utf-8", "replace")
        except Exception:
            return False
        # Важно: ответ должен быть JSON нашего сервера. Заглушки туннелей
        # (localtunnel/serveo/pinggy) отдают HTML с кодом 200 — это не сервер.
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, ValueError):
            return False
        return isinstance(data, dict) and bool(data.get("ok"))

    def verify(self, url: str, timeout: float = 20.0,
               attempts: int = 6, delay: float = 8.0) -> bool:
        """Проверяет туннель с повторами: только что выданный URL ещё не готов."""
        for attempt in range(1, attempts + 1):
            if self._verify_once(url, timeout):
                return True
            if attempt < attempts:
                print(f"[tunnel] проверка не прошла, повтор {attempt}/{attempts - 1} через {delay:.0f}с")
                time.sleep(delay)
        return False

    # -------------------------------------------------------------- server.json
    def write_server_json(self, provider_name: str, url: Optional[str]) -> None:
        os.makedirs(DATA_DIR, exist_ok=True)
        payload = read_server_json()
        payload.update({
            "provider": provider_name,
            "public_url": url,
            "public_ip": self.public_ip or payload.get("public_ip"),
            "local_host": "127.0.0.1",
            "local_port": self.port,
            "updated_at": now_iso(),
            "note": self.tunnel_cfg.get("provider", "auto"),
        })
        write_server_json(payload)
        if url:
            print("-" * 62)
            print(f"  ПУБЛИЧНЫЙ АДРЕС: {url}")
            if self.public_ip:
                print(f"  ВАШ IP:         {self.public_ip}")
            print("  Отдайте этот адрес клиентам.")
            print("-" * 62)

    # ------------------------------------------------------------- startup
    def _start_tunnel(self, provider: Provider):
        """Поднимает туннель и возвращает (процесс, публичный адрес).

        Если у провайдера есть постоянный адрес (preferred_host), а сервер
        выдал случайный — постоянный ещё «остывает» после прошлого туннеля.
        localtunnel освобождает поддомен примерно за минуту, поэтому ждём
        и пробуем ещё несколько раз.
        """
        def launch():
            cmd = provider.build(self.port)
            if not cmd:
                print(f"[tunnel] {provider.name}: недоступен на этой машине")
                return None
            proc = TunnelProcess(provider, cmd, self.port)
            try:
                proc.start()
            except Exception as exc:
                print(f"[tunnel] {provider.name}: не запустился ({exc})")
                return None
            return proc

        tunnel = launch()
        if tunnel is None:
            return None, None
        url = tunnel.wait_for_url(timeout=50)

        if url and provider.preferred_host:
            got = urllib.parse.urlparse(url).hostname or ""
            if got.lower() != provider.preferred_host:
                # localtunnel Reservation поддомена живёт около минуты.
                # Повторные запросы только продлевают её, поэтому больше не
                # дёргаем поддомен: работаем на случайном адресе, а next-раз
                # попробуем постоянный через кулдаун в _watch.
                print(f"[tunnel] {provider.preferred_host} пока занят — "
                      f"работаю на {url}, повторю позже")
                if provider.on_failure:
                    provider.on_failure()
                tunnel.kill()
                tunnel = launch()
                if tunnel is None:
                    return None, None
                url = tunnel.wait_for_url(timeout=50)

        if not url:
            print(f"[tunnel] {provider.name}: URL не получен, пробую следующий")
            tunnel.kill()
            return None, None
        return tunnel, url

    # ------------------------------------------------------------------ loop
    def run_forever(self) -> None:
        print(f"[tunnel] провайдеры: {', '.join(p.name for p in self.order)}")
        self.public_ip = self.fetch_public_ip()
        print(f"[tunnel] ваш публичный IP: {self.public_ip or 'не определён'}")

        while not self._stop.is_set():
            for provider in self.order:
                if self._stop.is_set():
                    return
                tunnel, url = self._start_tunnel(provider)
                if not url or tunnel is None:
                    if provider.on_failure:
                        provider.on_failure()
                    continue

                if self.tunnel_cfg.get("verify", True):
                    ok = self.verify(url)
                    print(f"[tunnel] {provider.name}: проверка {'OK' if ok else 'НЕ УДАЛАСЬ'}")
                    if not ok:
                        tunnel.kill()
                        if provider.on_failure:
                            provider.on_failure()
                        continue

                if provider.on_success:
                    provider.on_success()
                self.active = tunnel
                self.write_server_json(provider.name, url)
                self._watch(tunnel, url,
                            preferred_host=provider.preferred_host)
                print(f"[tunnel] {provider.name}: туннель упал, переключаюсь")
                tunnel.kill()
                self.active = None
            time.sleep(3)
        if self.active:
            self.active.kill()

    # ------------------------------------------------------------------ watch
    def _watch(self, tunnel: TunnelProcess, url: str, interval: float = 25.0,
               failures: int = 2, slow_failures: int = 5,
               preferred_host: str = "", reclaim_after: float = 300.0) -> None:
        """Живёт, пока туннель работает.

        Процесс провайдера может остаться alive, а сам туннель — умереть
        (localtunnel так умеет: сокет отвалился, процесс нет). Поэтому
        дополнительно проверяем публичный URL и после нескольких неудач
        подряд перезапускаем провайдера.

        Важно: «медленно» и «мёртв» — разные вещи. localtunnel под нагрузкой
        отвечает на /health через 15–50 секунд. Раньше это считалось смертью
        туннеля, сервер перезапускал туннель, адрес менялся — и клиенты
        «отваливались». Теперь:
          * мёртвый туннель (502/503/504/530, отказ соединения) — 2 раза подряд;
          * медленный (таймаут) — 5 раз подряд, и только если локальный сервер
            при этом жив (то есть зажат именно туннель, а не наше приложение).
        """
        dead = 0
        slow = 0
        started = time.time()
        current_host = (urllib.parse.urlparse(url).hostname or "").lower()
        while not self._stop.is_set():
            if tunnel.proc is not None and tunnel.proc.poll() is not None:
                return
            time.sleep(interval)
            if self._stop.is_set():
                return
            # Если постоянный адрес не удалось взять сразу — раз в 5 минут
            # пробуем вернуть его (просто перезапуском провайдера).
            if (preferred_host and current_host != preferred_host
                    and time.time() - started >= reclaim_after):
                print(f"[tunnel] пробую вернуть постоянный адрес {preferred_host}")
                return
            state = self._probe(url, timeout=40.0)
            if state == "ok":
                dead = slow = 0
                continue
            if state == "slow":
                if not self._local_alive():
                    # Наш сервер не отвечает — туннель тут ни при чём,
                    # перезапуск провайдера не поможет.
                    print("[tunnel] локальный сервер не отвечает — туннель не трогаю")
                    dead = slow = 0
                    continue
                slow += 1
                dead = 0
                print(f"[tunnel] туннель отвечает медленно ({slow}/{slow_failures}) — "
                      f"жду ещё, это не смерть туннеля")
                if slow >= slow_failures:
                    print("[tunnel] туннель устойчиво не отвечает — перезапускаю провайдера")
                    return
                continue
            # state == "dead"
            dead += 1
            slow = 0
            print(f"[tunnel] туннель не отвечает ({dead}/{failures}), проверю ещё раз")
            if dead >= failures:
                print("[tunnel] туннель мёртв — перезапускаю провайдера")
                return

    def _local_alive(self) -> bool:
        """Жив ли наш локальный сервер — чтобы отличить зажатый туннель от
        упавшего приложения."""
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/health",
                                         headers={"User-Agent": "MeowMess-local"})
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                return resp.status == 200
        except Exception:
            return False

    def _probe(self, url: str, timeout: float = 30.0) -> str:
        """Состояние публичного адреса: 'ok' | 'dead' | 'slow'.

        'dead'  — прокси прямо отвечает ошибкой (502/503/504/530) или
                  соединение не устанавливается: туннель точно мёртв.
        'slow'  — запрос не успел за timeout или ответ не наш (заглушка):
                  туннель, скорее всего, жив, но зажат нагрузкой.
        """
        health = url.rstrip("/") + "/health"
        req = urllib.request.Request(health, headers={"bypass-tunnel-reminder": "true",
                                                      "serveo-skip-browser-warning": "true",
                                                      "X-Pinggy-No-Screen": "true",
                                                      "User-Agent": "MeowMess-check"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return "dead"
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            # 502/503/504/530 — прокси не достучался до клиента: туннель мёртв.
            return "dead" if exc.code in (502, 503, 504, 530) else "slow"
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            reason = str(exc)
            # Отказ соединения — туннель упал; таймаут — скорее всего зажато.
            if "timed out" in reason.lower() or "timeout" in reason.lower():
                return "slow"
            return "dead"
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, ValueError):
            return "slow"  # заглушка туннеля: живой, но отдаёт не наш ответ
        if isinstance(data, dict) and data.get("ok"):
            return "ok"
        return "slow"


# ===========================================================================
#  server.json хелперы
# ===========================================================================
def read_server_json() -> Dict[str, Any]:
    if not os.path.exists(SERVER_JSON):
        return {}
    try:
        with open(SERVER_JSON, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def write_server_json(payload: Dict[str, Any]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SERVER_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, SERVER_JSON)


def main() -> None:
    from console import setup_console

    setup_console()
    parser = argparse.ArgumentParser(description="Менеджер туннелей MeowMess")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--provider", default="auto")
    args = parser.parse_args()

    from server import load_config

    config = load_config()
    config["port"] = args.port
    config["tunnel"]["provider"] = args.provider
    manager = TunnelManager(config, args.port)
    manager.run_forever()


if __name__ == "__main__":
    main()
