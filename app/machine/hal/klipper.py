"""Адаптер движения через Klipper/Moonraker (Raspberry Pi + MKS Monster8).

Не тестировался на железе — интерфейс Moonraker стабильный, но перед запуском
на станке проверьте URL, имена объектов и поведение G28 на вашем конфиге.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from .base import BackendError


class KlipperMotion:
    def __init__(self, base_url: str = "http://127.0.0.1:7125", timeout: float = 60.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._pos = {"x": 0.0, "y": 0.0}
        self._velocity = 0.0
        self._homed_axes = ""
        self._poll_task: asyncio.Task | None = None
        self._closed = False

    async def connect(self) -> None:
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=5.0)
        try:
            resp = await self._client.get("/printer/info")
            resp.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            raise BackendError(f"Moonraker недоступен по {self.base_url}: {exc}") from exc
        self._closed = False
        self._poll_task = asyncio.create_task(self._poll(), name="klipper-poll")

    async def close(self) -> None:
        self._closed = True
        if self._poll_task:
            self._poll_task.cancel()
        if self._client:
            await self._client.aclose()

    async def _poll(self) -> None:
        assert self._client is not None
        while not self._closed:
            try:
                resp = await self._client.get(
                    "/printer/objects/query",
                    params={"toolhead": "position,homed_axes", "motion_report": "live_velocity"},
                )
                status = resp.json()["result"]["status"]
                position = status["toolhead"]["position"]
                self._pos = {"x": float(position[0]), "y": float(position[1])}
                self._velocity = abs(float(status["motion_report"]["live_velocity"]))
                self._homed_axes = str(status["toolhead"].get("homed_axes", ""))
            except Exception:  # noqa: BLE001 - опрос не должен падать
                pass
            await asyncio.sleep(0.1)

    async def _gcode(self, script: str) -> None:
        assert self._client is not None
        try:
            resp = await self._client.post("/printer/gcode/script", params={"script": script})
        except Exception as exc:  # noqa: BLE001
            raise BackendError(f"Moonraker: {exc}") from exc
        if resp.status_code != 200:
            raise BackendError(f"Klipper отклонил '{script}': {resp.text[:200]}")

    async def wait_ready(self, timeout: float = 30.0) -> None:
        """Дождаться, пока Klipper не в состоянии 'Ready'."""
        assert self._client is not None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                resp = await self._client.get("/printer/info")
                state = resp.json()["result"]["state"]
                if state == "ready":
                    return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.3)
        raise BackendError("Klipper не вышел в Ready")

    async def home(self, axes: str = "xy") -> None:
        if "y" in axes:
            # вертикаль — сначала вверх
            await self._gcode("G28 Y")
            await self._wait_settle("y", None, 120.0)
        if "x" in axes:
            await self._gcode("G28 X")
            await self._wait_settle("x", None, 120.0)

    async def move(self, axis: str, target: float, speed: float) -> None:
        letter = "X" if axis == "x" else "Y"
        await self._gcode(f"G90\nG1 {letter}{target:.3f} F{max(speed, 1.0) * 60.0:.0f}")
        await self._wait_settle(axis, target, self.timeout)

    async def _wait_settle(self, axis: str, target: float | None, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        stable = 0
        while time.monotonic() < deadline:
            close = target is None or abs(self._pos[axis] - target) <= 0.3
            if close and self._velocity < 0.5:
                stable += 1
            else:
                stable = 0
            if stable >= 3:
                return
            await asyncio.sleep(0.1)
        raise BackendError(f"Klipper: таймаут движения по {axis.upper()}")

    async def stop(self, hard: bool = False) -> None:
        if hard and self._client:
            try:
                await self._client.post("/printer/gcode/script", params={"script": "M112"})
            except Exception:  # noqa: BLE001
                pass

    async def reset(self) -> None:
        if self._client:
            try:
                await self._client.post("/printer/firmware_restart")
                await self.wait_ready()
            except Exception as exc:  # noqa: BLE001
                raise BackendError(f"Klipper firmware_restart: {exc}") from exc

    def position(self) -> dict[str, float]:
        return dict(self._pos)

    def homed(self) -> bool:
        return "x" in self._homed_axes and "y" in self._homed_axes
