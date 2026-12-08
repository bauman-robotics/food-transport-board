from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(params_path):
    app = create_app(params_path=params_path, backend_name="sim", speed_scale=50.0, state_hz=30.0)
    with TestClient(app) as c:
        yield c


def test_index_served(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "CHIPSCALE" in r.text


def test_initial_state(client: TestClient) -> None:
    d = client.get("/api/state").json()
    assert d["state"] == "idle"
    assert d["is_sim"] is True
    assert d["homed"] is False
    assert set(d["sensors"]) == {"s1", "s2", "estop"}


def test_params_payload(client: TestClient) -> None:
    d = client.get("/api/params").json()
    assert d["params"]["geometry"]["fork_gap"] == 124.0
    assert "h_hang" in d["derived"]
    assert isinstance(d["warnings"], list)


def test_params_update(client: TestClient) -> None:
    params = client.get("/api/params").json()["params"]
    params["speeds"]["y"] = 77.0
    r = client.put("/api/params", json=params)
    assert r.status_code == 200, r.text
    assert r.json()["params"]["speeds"]["y"] == 77.0


def test_params_update_rejects_bad_ordering(client: TestClient) -> None:
    params = client.get("/api/params").json()["params"]
    params["points"]["y_lift"] = params["points"]["y_insert"]
    r = client.put("/api/params", json=params)
    assert r.status_code == 422


def test_start_requires_home(client: TestClient) -> None:
    r = client.post("/api/cycle/start")
    assert r.status_code == 409


def test_home_and_cycle(client: TestClient) -> None:
    assert client.post("/api/home").status_code == 200
    assert client.get("/api/state").json()["homed"] is True
    assert client.post("/api/cycle/start").status_code == 200
    deadline = time.monotonic() + 8.0
    done = False
    while time.monotonic() < deadline:
        d = client.get("/api/state").json()
        if d["counters"]["boxes_done"] >= 1:
            done = True
            break
        time.sleep(0.05)
    client.post("/api/cycle/stop")
    assert done, client.get("/api/state").json().get("error")


def test_manual_jog_and_teach(client: TestClient) -> None:
    client.post("/api/home")
    r = client.post("/api/jog", json={"axis": "y", "delta": -120})
    assert r.status_code == 200
    pos = client.get("/api/state").json()["position"]["y"]
    r = client.post("/api/teach", json={"point": "y_insert"})
    assert r.status_code == 200, r.text
    assert r.json()["params"]["points"]["y_insert"] == pytest.approx(pos, abs=0.2)


def test_estop_then_reset(client: TestClient) -> None:
    client.post("/api/home")
    assert client.post("/api/estop").status_code == 200
    assert client.get("/api/state").json()["state"] == "estop"
    assert client.post("/api/reset").status_code == 200
    d = client.get("/api/state").json()
    assert d["state"] == "idle" and d["homed"] is False


def test_websocket_pushes_state(client: TestClient) -> None:
    with client.websocket_connect("/ws") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "state"
        assert "position" in msg["data"]


def test_sim_controls(client: TestClient) -> None:
    assert client.post("/api/sim", json={"action": "load"}).status_code == 200
    assert client.get("/api/state").json()["sensors"]["s1"] is True
    client.app.state.machine.boxes_done = 3
    assert client.post("/api/sim", json={"action": "reset"}).status_code == 200
    d = client.get("/api/state").json()
    assert d["sensors"]["s1"] is False
    assert d["counters"]["boxes_done"] == 0
    assert d["sim"]["boxes_left"] == 4
