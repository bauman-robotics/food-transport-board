"""Супервизор проекта 35_Dsh_Chipscale.

Локальный HTTP-сервис на 127.0.0.1:8096, который делает за агента то, что
агенту в песочнице недоступно: открывает последовательный порт (Marlin на
MKS Monster8 через /dev/ttyACM0, UART-переходники) и отдаёт его по HTTP.

Модель доступа — **аренда (lease)**: один клиент берёт порт на время, читает
и пишет через один и тот же Serial-объект (никаких вторых «tap»-читателей,
которые рвут поток), затем отпускает. Аренда истекает сама по TTL.

Запускать в обычном терминале: в песочнице агента /dev изолирован, и портов
там не видно. Скрипты: ./scripts/1_supervisor_start.sh и ./scripts/0_supervisor_stop.sh.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import signal
import sys
import threading
import time
import traceback
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent          # <проект>/supervisor
PROJ = HERE.parent                              # корень проекта
DATA = HERE / "data"
LOGS = HERE / "logs"
AUDIT = LOGS / "audit.log"
PIDFILE = HERE / "run" / "supervisor.pid"

VERSION = "0.1.0"
DEFAULT_PORT = 8096
DEF_BAUD = 115200
DEFAULT_TTL = 300.0
MIN_TTL = 1.0
MAX_TTL = 86400.0
MAX_BUF = 2 * 1024 * 1024

# /dev/pts/... — только для автотестов на pty; на железе это ttyACM/ttyUSB.
PORT_RE = re.compile(r"/dev/(?:ttyUSB\d+|ttyACM\d+|pts/\d+)")
LIST_RE = re.compile(r"/dev/(?:ttyUSB\d+|ttyACM\d+)")
LEASE_RE = re.compile(r"[0-9a-f]{16}")

MOONRAKER = "http://127.0.0.1:7125"
HMI = "http://127.0.0.1:8080"

try:
    import serial  # pyserial
except Exception:  # noqa: BLE001
    serial = None

SERVER: ThreadingHTTPServer | None = None
ARGS: argparse.Namespace | None = None
SHUTDOWN = threading.Event()
START_TS = time.time()


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# --------------------------------------------------------------------------- #
# журнал
# --------------------------------------------------------------------------- #
LOG_LOCK = threading.Lock()


def log_event(action: str, ok: bool, detail: str = "", remote: str = "") -> None:
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "action": action,
            "ok": bool(ok),
            "remote": remote,
            "detail": (detail or "")[-2000:],
        }
        with LOG_LOCK, AUDIT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 - журнал не должен ломать запрос
        pass


# --------------------------------------------------------------------------- #
# сессия порта (аренда)
# --------------------------------------------------------------------------- #
@dataclass
class Session:
    lease: str
    port: str
    baud: int
    ttl: float
    holder: str
    created: float
    last_use: float
    cursor: int = 0
    total: int = 0
    base: int = 0
    buf: bytearray = field(default_factory=bytearray)
    error: str = ""
    dead: bool = False
    ser: Any = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    wlock: threading.RLock = field(default_factory=threading.RLock)
    stop_evt: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def open(self) -> None:
        if serial is None:
            raise ApiError(500, "нет pyserial (pip install pyserial)")
        try:
            self.ser = serial.Serial(
                self.port, self.baud, bytesize=8, parity="N", stopbits=1, timeout=0.05
            )
        except Exception as exc:  # noqa: BLE001
            raise ApiError(409, f"не открыть {self.port}: {exc}") from exc
        self.thread = threading.Thread(
            target=self._read_loop, daemon=True, name=f"uart-{self.port}"
        )
        self.thread.start()

    def _read_loop(self) -> None:
        while not self.stop_evt.is_set():
            try:
                chunk = self.ser.read(4096)
            except Exception as exc:  # noqa: BLE001
                if not self.stop_evt.is_set():
                    self.error = f"чтение: {exc}"
                    self.dead = True
                return
            if not chunk:
                continue
            with self.lock:
                self.buf += chunk
                self.total += len(chunk)
                if len(self.buf) > MAX_BUF:
                    drop = len(self.buf) - MAX_BUF
                    del self.buf[:drop]
                    self.base += drop

    def close(self) -> None:
        self.stop_evt.set()
        ser = self.ser
        self.ser = None
        try:
            if ser is not None and getattr(ser, "is_open", True):
                ser.close()
        except Exception:  # noqa: BLE001
            pass

    def since(self, start: int) -> dict[str, Any]:
        with self.lock:
            if start < self.base:
                dropped = self.base - start
                start = self.base
            else:
                dropped = 0
            data = bytes(self.buf[start - self.base:])
            end = self.total
        return {"from": start, "to": end, "dropped": dropped, "data": data}

    def write(self, data: bytes) -> int:
        if self.dead:
            raise ApiError(409, "сессия потеряна — release и новый lease")
        with self.wlock:
            try:
                n = self.ser.write(data)
                self.ser.flush()
            except Exception as exc:  # noqa: BLE001
                self.error = f"запись: {exc}"
                self.dead = True
                raise ApiError(502, f"не записать в {self.port}: {exc}") from exc
        self.last_use = time.time()
        return int(n)


LEASES: dict[str, Session] = {}
BUSY: dict[str, str] = {}          # порт -> причина (временный capture)
LOCK = threading.RLock()
REAPER_STOP = threading.Event()


# --------------------------------------------------------------------------- #
# вспомогательное
# --------------------------------------------------------------------------- #
def _check_port(port: str) -> str:
    if not PORT_RE.fullmatch(port):
        raise ApiError(
            400, "порт: /dev/ttyACM0, /dev/ttyUSB0 (для тестов допускается /dev/pts/N)"
        )
    if not os.path.exists(port):
        raise ApiError(404, f"нет {port}")
    return port


def _release_locked(s: Session, reason: str) -> None:
    s.close()
    if s.thread is not None:
        s.thread.join(timeout=1.0)
    if LEASES.get(s.lease) is s:
        LEASES.pop(s.lease, None)
    log_event("uart/release", True, f"{s.port} lease={s.lease[:8]} ({reason})")


def _release_all(reason: str) -> None:
    with LOCK:
        for s in list(LEASES.values()):
            _release_locked(s, reason)


def _by_id_map() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for link in glob.glob("/dev/serial/by-id/*"):
        try:
            real = os.path.realpath(link)
        except OSError:
            continue
        out.setdefault(real, []).append(link)
    return out


def ports_info() -> list[dict[str, Any]]:
    by_id = _by_id_map()
    with LOCK:
        leased = {s.port: s.lease[:8] for s in LEASES.values()}
        busy = dict(BUSY)
    devices = sorted(set(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*")))
    out = []
    for dev in devices:
        out.append(
            {
                "device": dev,
                "exists": os.path.exists(dev),
                "by_id": by_id.get(dev, []),
                "leased": leased.get(dev),
                "busy": busy.get(dev),
            }
        )
    return out


def _probe(url: str, timeout: float = 0.6) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return {"ok": 200 <= resp.status < 300, "status": resp.status}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": str(exc)[:200]}


def status() -> dict[str, Any]:
    with LOCK:
        leases = [
            {
                "lease": s.lease[:8],
                "port": s.port,
                "baud": s.baud,
                "holder": s.holder,
                "idle_s": round(time.time() - s.last_use, 1),
                "ttl": s.ttl,
                "bytes": s.total,
                "error": s.error,
            }
            for s in LEASES.values()
        ]
    port = ARGS.port if ARGS else DEFAULT_PORT
    return {
        "ok": True,
        "version": VERSION,
        "project": str(PROJ),
        "supervisor": {
            "pid": os.getpid(),
            "port": port,
            "uptime_s": round(time.time() - START_TS, 1),
            "pidfile": str(PIDFILE),
        },
        "pyserial": getattr(serial, "__version__", None),
        "ports": ports_info(),
        "leases": leases,
        "moonraker": {**_probe(MOONRAKER + "/printer/info"), "url": MOONRAKER},
        "hmi": {**_probe(HMI + "/api/state"), "url": HMI},
        "audit": str(AUDIT),
    }


# --------------------------------------------------------------------------- #
# API: аренда и UART
# --------------------------------------------------------------------------- #
def uart_lease(body: dict, ctx: dict) -> dict:
    port = _check_port(str(body.get("port") or ""))
    try:
        baud = int(body.get("baud") or DEF_BAUD)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "baud должен быть числом") from exc
    if not 50 <= baud <= 4_000_000:
        raise ApiError(400, "baud вне диапазона")
    try:
        ttl = float(body.get("ttl") or DEFAULT_TTL)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "ttl должен быть числом") from exc
    ttl = max(MIN_TTL, min(ttl, MAX_TTL))
    force = bool(body.get("force"))

    with LOCK:
        if port in BUSY:
            raise ApiError(409, f"порт {port} сейчас занят: {BUSY[port]}")
        old = next((s for s in LEASES.values() if s.port == port), None)
        if old is not None:
            if not force:
                raise ApiError(
                    409,
                    f"порт {port} занят: lease {old.lease[:8]} ({old.holder}), "
                    f"простой {time.time() - old.last_use:.0f} с; force=true чтобы забрать",
                )
            _release_locked(old, "force")
        lease = os.urandom(8).hex()
        now = time.time()
        session = Session(
            lease=lease,
            port=port,
            baud=baud,
            ttl=ttl,
            holder=ctx.get("holder", "?"),
            created=now,
            last_use=now,
        )
        session.open()
        # Первый пакет после открытия CDC может потеряться (DTR/лайнкодинг):
        # отправляем прогрев и сдвигаем курсор за возможный ответ на него.
        try:
            session.ser.write(b"\n")
            session.ser.flush()
            time.sleep(0.15)
        except Exception:  # noqa: BLE001
            pass
        session.cursor = session.total
        LEASES[lease] = session
    log_event("uart/lease", True, f"{port}@{baud} lease={lease[:8]}", ctx.get("remote", ""))
    return {
        "ok": True,
        "lease": lease,
        "port": port,
        "baud": baud,
        "ttl": ttl,
        "from": session.cursor,
        "to": session.total,
        "hint": "порт открыт, прогрев отправлен; если плата перезагрузилась — подождите 2–3 с",
    }


def _session(body: dict) -> Session:
    lease = str(body.get("lease") or "")
    if not lease:
        raise ApiError(403, "нужен lease: POST /api/uart/lease")
    with LOCK:
        session = LEASES.get(lease)
    if session is None:
        raise ApiError(403, "lease не найден или истёк — возьмите новый")
    if session.dead:
        raise ApiError(409, "сессия потеряна — release и новый lease")
    session.last_use = time.time()
    return session


def uart_release(body: dict, ctx: dict) -> dict:
    lease = str(body.get("lease") or "")
    with LOCK:
        session = LEASES.get(lease)
        if session is None:
            raise ApiError(403, "lease не найден")
        _release_locked(session, "release")
    return {"ok": True, "released": lease[:8]}


def uart_write(body: dict, ctx: dict) -> dict:
    session = _session(body)
    if body.get("hex") is not None:
        try:
            data = bytes.fromhex(str(body["hex"]))
        except ValueError as exc:
            raise ApiError(400, "hex должен быть чётной длины") from exc
    else:
        text = body.get("text")
        if text is None:
            raise ApiError(400, "нужно text или hex")
        data = str(text).encode("utf-8")
    n = session.write(data)
    log_event("uart/write", True, f"{session.port} {n} байт", ctx.get("remote", ""))
    return {
        "ok": True,
        "port": session.port,
        "bytes": n,
        "text": data.decode("utf-8", errors="replace"),
    }


def uart_pull(body: dict, ctx: dict) -> dict:
    session = _session(body)
    if body.get("from") is not None:
        try:
            start = int(body["from"])
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "from должен быть числом") from exc
    else:
        start = session.cursor
    result = session.since(start)
    session.cursor = result["to"]
    return {
        "ok": True,
        "port": session.port,
        "from": result["from"],
        "to": result["to"],
        "dropped": result["dropped"],
        "bytes": len(result["data"]),
        "text": result["data"].decode("utf-8", errors="replace"),
        "hex": result["data"].hex(" "),
    }


def uart_command(body: dict, ctx: dict) -> dict:
    session = _session(body)
    cmd = str(body.get("cmd") or "").strip("\r\n")
    if not cmd:
        raise ApiError(400, "нужно cmd")
    try:
        wait = float(body.get("wait_s") or 2.0)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "wait_s должен быть числом") from exc
    wait = max(0.1, min(wait, 30.0))

    offset = session.cursor
    session.write((cmd + "\n").encode("utf-8"))
    deadline = time.time() + wait
    text = ""
    while time.time() < deadline:
        time.sleep(0.05)
        result = session.since(offset)
        offset = result["to"]
        text += result["data"].decode("utf-8", errors="replace")
        if "\nok" in text or text.rstrip().endswith("ok"):
            break
    session.cursor = offset
    log_event("uart/command", True, f"{session.port} {cmd}", ctx.get("remote", ""))
    return {"ok": True, "port": session.port, "cmd": cmd, "bytes": len(text), "text": text}


def uart_capture(body: dict, ctx: dict) -> dict:
    try:
        sec = float(body.get("sec") or 2.0)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "sec должен быть числом") from exc
    sec = max(0.2, min(sec, 60.0))

    if body.get("lease"):
        session = _session(body)
        start = session.cursor
        time.sleep(sec)
        result = session.since(start)
        session.cursor = result["to"]
        return {
            "ok": True,
            "port": session.port,
            "sec": sec,
            "from": result["from"],
            "to": result["to"],
            "dropped": result["dropped"],
            "bytes": len(result["data"]),
            "text": result["data"].decode("utf-8", errors="replace"),
        }

    port = _check_port(str(body.get("port") or ""))
    try:
        baud = int(body.get("baud") or DEF_BAUD)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "baud должен быть числом") from exc
    with LOCK:
        if any(s.port == port for s in LEASES.values()) or port in BUSY:
            raise ApiError(409, f"порт {port} занят — передайте lease или освободите его")
        BUSY[port] = "capture"
        tmp = Session(
            lease="capture",
            port=port,
            baud=baud,
            ttl=60.0,
            holder="capture",
            created=time.time(),
            last_use=time.time(),
        )
        try:
            tmp.open()
        except ApiError:
            BUSY.pop(port, None)
            raise
    try:
        time.sleep(sec)
        result = tmp.since(0)
        return {
            "ok": True,
            "port": port,
            "sec": sec,
            "from": result["from"],
            "to": result["to"],
            "dropped": result["dropped"],
            "bytes": len(result["data"]),
            "text": result["data"].decode("utf-8", errors="replace"),
        }
    finally:
        with LOCK:
            BUSY.pop(port, None)
        tmp.close()
        if tmp.thread is not None:
            tmp.thread.join(timeout=1.0)


def uart_reset(body: dict, ctx: dict) -> dict:
    """Аварийно снять все аренды (например, после падения клиента)."""
    port = body.get("port")
    with LOCK:
        targets = [s for s in LEASES.values() if not port or s.port == port]
        for session in targets:
            _release_locked(session, "reset")
        if port:
            BUSY.pop(str(port), None)
    log_event("uart/reset", True, f"снято {len(targets)} аренд", ctx.get("remote", ""))
    return {"ok": True, "released": len(targets)}


# --------------------------------------------------------------------------- #
# остановка и репер
# --------------------------------------------------------------------------- #
def _shutdown(reason: str) -> None:
    if SHUTDOWN.is_set():
        return
    SHUTDOWN.set()
    log_event("shutdown", True, reason)

    def _stop() -> None:
        time.sleep(0.2)
        REAPER_STOP.set()
        _release_all("shutdown")
        if SERVER is not None:
            SERVER.shutdown()

    threading.Thread(target=_stop, daemon=True, name="shutdown").start()


def _reap_once() -> None:
    with LOCK:
        for session in list(LEASES.values()):
            if session.dead:
                _release_locked(session, "dead")
            elif time.time() - session.last_use > session.ttl:
                _release_locked(session, "expired")


def _reaper() -> None:
    while not REAPER_STOP.wait(1.0):
        try:
            _reap_once()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
ROUTES = {
    "service": "chipscale supervisor",
    "version": VERSION,
    "routes": [
        ["GET", "/api/ping", "жив ли супервизор"],
        ["GET", "/api/status", "pid, порты, аренды, Moonraker, HMI"],
        ["GET", "/api/ports", "список /dev/ttyACM* и /dev/ttyUSB*"],
        ["POST", "/api/uart/lease", "{port,baud,ttl,force} -> аренда порта"],
        ["POST", "/api/uart/release", "{lease}"],
        ["POST", "/api/uart/write", "{lease,text|hex}"],
        ["POST", "/api/uart/pull", "{lease,from?} -> новые байты"],
        ["POST", "/api/uart/command", "{lease,cmd,wait_s?} — записать команду и дождаться ответа"],
        ["POST", "/api/uart/capture", "{port|lease,sec} — снимок за интервал"],
        ["POST", "/api/uart/reset", "{port?} — снять аренды аварийно"],
        ["GET", "/api/log", "tail журнала audit.log"],
        ["POST", "/api/shutdown", "остановить супервизор"],
    ],
}


class Handler(BaseHTTPRequestHandler):
    server_version = f"ChipscaleSupervisor/{VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(
            f"{datetime.now().isoformat(timespec='seconds')} {self.address_string()} {fmt % args}\n"
        )

    # ------------------------------------------------------------------ utils

    def _send(self, code: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ApiError(400, "тело не JSON") from exc
        if not isinstance(value, dict):
            raise ApiError(400, "тело должно быть JSON-объектом")
        return value

    def _ctx(self) -> dict:
        return {
            "holder": (self.headers.get("User-Agent") or "?")[:60],
            "remote": self.client_address[0] if self.client_address else "",
        }

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ------------------------------------------------------------------ GET

    def do_GET(self) -> None:  # noqa: N802
        try:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path in ("/", "/api"):
                self._send(200, ROUTES)
            elif path == "/api/ping":
                self._send(
                    200,
                    {
                        "ok": True,
                        "pid": os.getpid(),
                        "version": VERSION,
                        "uptime_s": round(time.time() - START_TS, 1),
                    },
                )
            elif path == "/api/status":
                self._send(200, status())
            elif path == "/api/ports":
                self._send(200, {"ok": True, "ports": ports_info()})
            elif path == "/api/log":
                query = parse_qs(parsed.query)
                try:
                    tail = int((query.get("tail") or ["80"])[0])
                except ValueError:
                    tail = 80
                tail = max(1, min(tail, 1000))
                lines: list[str] = []
                if AUDIT.exists():
                    lines = AUDIT.read_text(encoding="utf-8", errors="replace").splitlines()[-tail:]
                self._send(200, {"ok": True, "lines": lines})
            else:
                self._send(404, {"ok": False, "detail": "нет такого маршрута"})
        except ApiError as exc:
            self._send(exc.status, {"ok": False, "detail": exc.detail})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send(500, {"ok": False, "detail": f"внутренняя ошибка: {exc}"})

    # ------------------------------------------------------------------ POST

    def do_POST(self) -> None:  # noqa: N802
        try:
            path = urlparse(self.path).path.rstrip("/")
            body = self._body()
            ctx = self._ctx()
            if path == "/api/uart/lease":
                self._send(200, uart_lease(body, ctx))
            elif path == "/api/uart/release":
                self._send(200, uart_release(body, ctx))
            elif path == "/api/uart/write":
                self._send(200, uart_write(body, ctx))
            elif path == "/api/uart/pull":
                self._send(200, uart_pull(body, ctx))
            elif path == "/api/uart/command":
                self._send(200, uart_command(body, ctx))
            elif path == "/api/uart/capture":
                self._send(200, uart_capture(body, ctx))
            elif path == "/api/uart/reset":
                self._send(200, uart_reset(body, ctx))
            elif path == "/api/shutdown":
                self._send(200, {"ok": True, "detail": "останавливаюсь"})
                _shutdown("api")
            else:
                self._send(404, {"ok": False, "detail": "нет такого маршрута"})
        except ApiError as exc:
            self._send(exc.status, {"ok": False, "detail": exc.detail})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send(500, {"ok": False, "detail": f"внутренняя ошибка: {exc}"})


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_server(host: str, port: int) -> Server:
    return Server((host, port), Handler)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> None:
    global SERVER, ARGS
    parser = argparse.ArgumentParser(description="Chipscale supervisor")
    parser.add_argument("--host", default="127.0.0.1", help="адрес (по умолчанию loopback)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    ARGS = parser.parse_args()

    for directory in (HERE / "run", LOGS, DATA):
        directory.mkdir(parents=True, exist_ok=True)

    SERVER = make_server(ARGS.host, ARGS.port)
    PIDFILE.write_text(str(os.getpid()), encoding="utf-8")
    threading.Thread(target=_reaper, daemon=True, name="reaper").start()
    print(
        f"chipscale supervisor {VERSION} на http://{ARGS.host}:{ARGS.port} pid={os.getpid()}",
        flush=True,
    )

    def _on_signal(signum: int, frame: Any) -> None:
        _shutdown(f"signal {signum}")

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    try:
        SERVER.serve_forever(poll_interval=0.2)
    finally:
        REAPER_STOP.set()
        _release_all("exit")
        SERVER.server_close()
        try:
            PIDFILE.unlink()
        except FileNotFoundError:
            pass
    print("supervisor остановлен", flush=True)


if __name__ == "__main__":
    main()
