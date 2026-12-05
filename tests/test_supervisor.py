from __future__ import annotations

import os
import pty
import queue
import threading
import time

import httpx
import pytest

import supervisor.supervisor as sup


class FakeSerial:
    """Подмена pyserial: пишет в список, читает из очереди."""

    def __init__(self, port: str, baud: int = 115200, **kwargs):
        self.port = port
        self.baud = baud
        self.rx: queue.Queue[bytes] = queue.Queue()
        self.writes: list[bytes] = []
        self.is_open = True
        self.closed = False

    def read(self, size: int = 4096) -> bytes:
        try:
            return self.rx.get(timeout=0.02)
        except queue.Empty:
            return b""

    def write(self, data: bytes) -> int:
        self.writes.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.is_open = False
        self.closed = True


@pytest.fixture
def fake_serial(monkeypatch):
    """Валидный путь /dev/pts/N + подмена Serial."""
    master, slave = pty.openpty()
    port = os.ttyname(slave)
    made: list[FakeSerial] = []

    def ctor(p: str, baud: int = 115200, **kwargs):
        serial = FakeSerial(p, baud, **kwargs)
        made.append(serial)
        return serial

    monkeypatch.setattr(sup.serial, "Serial", ctor)
    yield port, made
    os.close(master)
    os.close(slave)


@pytest.fixture
def api():
    server = sup.make_server("127.0.0.1", 0)
    previous = sup.SERVER
    sup.SERVER = server
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base
    with sup.LOCK:
        for session in list(sup.LEASES.values()):
            sup._release_locked(session, "test")
        sup.BUSY.clear()
    server.shutdown()
    server.server_close()
    sup.SERVER = previous


def do_lease(api: str, port: str, **kwargs):
    body = {"port": port, "baud": 115200, "ttl": 30, **kwargs}
    return httpx.post(api + "/api/uart/lease", json=body)


def test_ping_status_ports(api):
    ping = httpx.get(api + "/api/ping").json()
    assert ping["ok"] and ping["pid"] > 0
    status = httpx.get(api + "/api/status").json()
    assert status["ok"]
    assert "ports" in status and "leases" in status
    assert "moonraker" in status and "hmi" in status
    ports = httpx.get(api + "/api/ports").json()
    assert ports["ok"] and isinstance(ports["ports"], list)


def test_unknown_route(api):
    r = httpx.get(api + "/api/nope")
    assert r.status_code == 404
    assert r.json()["ok"] is False


def test_lease_validation(api):
    r = do_lease(api, "/tmp/not-a-port")
    assert r.status_code == 400
    r = do_lease(api, "/dev/ttyACM99")
    assert r.status_code == 404


def test_lease_write_pull_release(api, fake_serial):
    port, made = fake_serial
    r = do_lease(api, port)
    assert r.status_code == 200, r.text
    lease = r.json()["lease"]

    r = httpx.post(api + "/api/uart/write", json={"lease": lease, "text": "M115\n"})
    assert r.status_code == 200
    # первым идёт прогрев после открытия порта, затем сама команда
    assert made[0].writes[0] == b"\n"
    assert made[0].writes[-1] == b"M115\n"

    made[0].rx.put(b"FIRMWARE_NAME:Marlin\nok\n")
    time.sleep(0.15)
    r = httpx.post(api + "/api/uart/pull", json={"lease": lease})
    assert r.status_code == 200
    payload = r.json()
    assert "FIRMWARE_NAME" in payload["text"]
    assert payload["bytes"] > 0

    # курсор сдвинулся: повторный pull пустой
    r = httpx.post(api + "/api/uart/pull", json={"lease": lease})
    assert r.json()["bytes"] == 0

    r = httpx.post(api + "/api/uart/release", json={"lease": lease})
    assert r.status_code == 200
    assert made[0].closed is True
    r = httpx.post(api + "/api/uart/pull", json={"lease": lease})
    assert r.status_code == 403


def test_lease_conflict_and_force(api, fake_serial):
    port, _ = fake_serial
    first = do_lease(api, port).json()["lease"]
    r = do_lease(api, port)
    assert r.status_code == 409
    assert "занят" in r.json()["detail"]

    r = do_lease(api, port, force=True)
    assert r.status_code == 200
    second = r.json()["lease"]
    assert second != first
    assert httpx.post(api + "/api/uart/pull", json={"lease": first}).status_code == 403
    assert httpx.post(api + "/api/uart/pull", json={"lease": second}).status_code == 200


def test_lease_expires(api, fake_serial):
    port, _ = fake_serial
    lease = do_lease(api, port, ttl=1).json()["lease"]
    time.sleep(1.25)
    sup._reap_once()
    r = httpx.post(api + "/api/uart/pull", json={"lease": lease})
    assert r.status_code == 403


def test_command_waits_for_ok(api, fake_serial):
    port, made = fake_serial
    lease = do_lease(api, port).json()["lease"]

    def responder():
        for _ in range(100):
            if made and any(b"M115" in w for w in made[0].writes):
                break
            time.sleep(0.01)
        time.sleep(0.05)
        made[0].rx.put(b"FIRMWARE_NAME:Marlin\nok\n")

    thread = threading.Thread(target=responder)
    thread.start()
    r = httpx.post(
        api + "/api/uart/command", json={"lease": lease, "cmd": "M115", "wait_s": 2}
    )
    thread.join()
    assert r.status_code == 200
    assert "FIRMWARE_NAME" in r.json()["text"]
    assert made[0].writes[-1] == b"M115\n"


def test_capture_without_lease(api, fake_serial):
    port, made = fake_serial

    def emitter():
        for _ in range(100):
            if made:
                break
            time.sleep(0.01)
        time.sleep(0.1)
        made[0].rx.put(b"start\necho:Marlin\n")

    thread = threading.Thread(target=emitter)
    thread.start()
    r = httpx.post(api + "/api/uart/capture", json={"port": port, "sec": 0.4})
    thread.join()
    assert r.status_code == 200, r.text
    assert "Marlin" in r.json()["text"]
    assert port not in sup.BUSY


def test_reset_releases_all(api, fake_serial):
    port, _ = fake_serial
    lease = do_lease(api, port).json()["lease"]
    r = httpx.post(api + "/api/uart/reset", json={})
    assert r.status_code == 200
    assert r.json()["released"] == 1
    assert httpx.post(api + "/api/uart/pull", json={"lease": lease}).status_code == 403
