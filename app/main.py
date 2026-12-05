"""FastAPI-приложение: пульт, WebSocket-телеграммы, статика."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import router
from .machine.controller import Machine, MachineState
from .machine.hal import Backend, create_backend
from .params import ParamsStore

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PARAMS = ROOT / "config" / "params.yaml"
DEFAULT_HARDWARE = ROOT / "config" / "hardware.yaml"
STATIC_DIR = Path(__file__).resolve().parent / "static"


class WSHub:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    async def broadcast(self, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def push_state(self, machine: Machine) -> None:
        await self.broadcast({"type": "state", "data": machine.snapshot()})

    def add(self, ws: WebSocket) -> None:
        self._clients.add(ws)

    def remove(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    @property
    def count(self) -> int:
        return len(self._clients)


def create_app(
    *,
    backend: Backend | None = None,
    backend_name: str | None = None,
    params_path: Path | None = None,
    hardware_path: Path | None = None,
    speed_scale: float = 1.0,
    boxes: int = 4,
    state_hz: float = 8.0,
) -> FastAPI:
    store = ParamsStore(params_path or DEFAULT_PARAMS)
    store.load()
    if backend is None:
        kind = backend_name or os.environ.get("MACHINE_BACKEND", "sim")
        backend = create_backend(
            store,
            kind=kind,
            hardware_path=hardware_path or DEFAULT_HARDWARE,
            speed_scale=speed_scale,
            boxes=boxes,
        )

    machine = Machine(backend, store)
    hub = WSHub()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.hub = hub
        app.state.machine = machine
        try:
            await backend.connect()
        except Exception as exc:  # noqa: BLE001 - UI должен открыться даже без железа
            machine.state = MachineState.ERROR
            machine.error = f"бэкенд не подключён: {exc}"
            machine.message = machine.error
        async def ticker() -> None:
            period = 1.0 / max(state_hz, 1.0)
            while True:
                await hub.push_state(machine)
                await asyncio.sleep(period)

        task = asyncio.create_task(ticker(), name="state-broadcast")
        try:
            yield
        finally:
            task.cancel()
            try:
                await machine.stop()
            except Exception:  # noqa: BLE001
                pass
            await backend.close()

    app = FastAPI(
        title="Chipscale · пульт манипулятора",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.machine = machine
    app.state.hub = hub
    app.include_router(router)

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        hub.add(websocket)
        try:
            await websocket.send_json({"type": "state", "data": machine.snapshot()})
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            hub.remove(websocket)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")

    return app


app = create_app()
