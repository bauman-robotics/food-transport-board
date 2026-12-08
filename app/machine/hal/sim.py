"""Симулятор машины: цифровой двойник для разработки GUI и проверки цикла.

Моделирует вилку (Y, Z, выдвижение), ленту с коробками, захват по клину,
выкладку на стол и датчики S1/S2. Достаточно точен, чтобы неправильные
параметры (y_lift ниже высоты зависания и т.п.) приводили к ошибке цикла.
"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Callable

from ... import params as params_module
from .base import Backend, BackendError, Sensors

# Геометрия вилки по X (машинные координаты): перекладина ходит 180 -> 30,
# штыри длиной 150 мм, коробка у края ленты занимает [-120, 0].
X_CROSSBAR_BACK = 180.0
X_CROSSBAR_FRONT = 30.0
PRONG_LEN = 150.0


class SimBackend(Backend):
    name = "sim"
    is_sim = True

    def __init__(
        self,
        params_get: Callable[[], params_module.Params],
        *,
        speed_scale: float = 1.0,
        boxes: int = 4,
    ):
        self._p = params_get
        self.scale = max(1e-3, float(speed_scale))
        self._boxes_total = boxes
        self._boxes_left = boxes
        self._placed = 0
        self._pos = {"x": 0.0, "y": 0.0}
        self._act = 0.0
        self._act_target = 0.0
        self._belt = False
        self._box: dict | None = None
        self._placed_box: dict | None = None
        self._belt_task: asyncio.Task | None = None
        self._estop = False
        self._halt = False
        self._closed = False

    # ------------------------------------------------------------------ lifecycle

    async def connect(self) -> None:
        p = self._p()
        self._pos = {"x": p.points.x_home, "y": p.travel.y_max}
        self._act = 0.0
        self._act_target = 0.0
        self._closed = False
        self._belt_task = asyncio.create_task(self._belt_loop(), name="sim-belt")

    async def close(self) -> None:
        self._closed = True
        if self._belt_task:
            self._belt_task.cancel()
            self._belt_task = None

    async def reset(self) -> None:
        self._estop = False
        self._halt = False

    # ------------------------------------------------------------------ sensors

    def sensors(self) -> Sensors:
        p = self._p()
        g = p.geometry
        s1 = s2 = False
        box = self._box
        if box is not None:
            if box["state"] == "belt":
                s1 = box["x"] >= -15.0 and box["z"] <= g.belt_z + 5.0
            if box["state"] == "held":
                s2 = True
            elif box["state"] in ("belt", "table"):
                tip, cross = self._x_span()
                depth = (g.box_base + g.box_top) / 2.0
                # box["x"] — передняя грань коробки (к краю ленты), занимает [x-depth, x]
                overlap = min(box["x"], cross) - max(box["x"] - depth, tip)
                s2 = overlap > 60.0 and abs(box["y"] - self._pos["x"]) <= 30.0
        return Sensors(s1=s1, s2=s2, estop=self._estop)

    def position(self) -> dict[str, float]:
        return dict(self._pos)

    def describe(self) -> dict | None:
        tip, cross = self._x_span()
        return {
            "fork": {
                "x": round(self._pos["x"], 2),
                "y": round(self._pos["y"], 2),
                "actuator": round(self._act, 3),
                "x_span": [round(tip, 1), round(cross, 1)],
            },
            "box": self._box,
            "placed_box": self._placed_box,
            "boxes_left": self._boxes_left,
            "boxes_total": self._boxes_total,
            "placed": self._placed,
            "scale": self.scale,
            "belt": self._belt,
        }

    # ------------------------------------------------------------------ motion

    async def home(self, axes: str = "xy") -> None:
        p = self._p()
        if self._estop:
            raise BackendError("E-STOP")
        if "y" in axes:
            await self.move("y", p.travel.y_max, 50.0)
        if "x" in axes:
            await self.move("x", p.points.x_home, 50.0)

    async def move(self, axis: str, target: float, speed: float) -> None:
        if axis not in ("x", "y"):
            raise BackendError(f"неизвестная ось {axis}")
        p = self._p()
        travel = p.travel
        lo, hi = (travel.x_min, travel.x_max) if axis == "x" else (travel.y_min, travel.y_max)
        target = min(max(target, lo), hi)
        speed = max(0.5, float(speed))
        self._halt = False
        eff = speed * self.scale
        dist = abs(target - self._pos[axis])
        deadline = time.monotonic() + dist / speed * (1.0 / self.scale) * 3.0 + 10.0
        while True:
            if self._estop:
                raise BackendError("E-STOP")
            if self._halt:
                raise BackendError("остановлено")
            d = target - self._pos[axis]
            if abs(d) <= 0.05:
                break
            step = min(abs(d), eff * 0.02)
            self._pos[axis] += math.copysign(step, d)
            self._update_box()
            if time.monotonic() > deadline:
                raise BackendError("таймаут перемещения")
            await asyncio.sleep(0.02)
        self._pos[axis] = target
        self._update_box()

    async def belt(self, on: bool) -> None:
        self._belt = bool(on)

    async def actuator(self, cmd: str) -> None:
        if cmd not in ("extend", "retract", "stop"):
            raise BackendError(f"неизвестная команда линейника: {cmd}")
        if cmd == "stop":
            self._act_target = self._act
            return
        self._act_target = 1.0 if cmd == "extend" else 0.0
        deadline = time.monotonic() + 10.0
        while abs(self._act - self._act_target) > 0.01:
            if self._estop:
                raise BackendError("E-STOP")
            if self._halt:
                raise BackendError("остановлено")
            d = self._act_target - self._act
            self._act += math.copysign(min(abs(d), 1.5 * self.scale * 0.02), d)
            if time.monotonic() > deadline:
                raise BackendError("таймаут линейника")
            await asyncio.sleep(0.02)
        self._act = self._act_target
        if cmd == "retract" and self._box is not None and self._box["state"] == "table":
            self._placed_box = self._box
            self._box = None

    async def stop(self, hard: bool = False) -> None:
        self._belt = False
        self._act_target = self._act
        self._halt = True
        if hard:
            self._estop = True

    # ------------------------------------------------------------------ plant

    def _x_span(self) -> tuple[float, float]:
        cross = X_CROSSBAR_BACK + (X_CROSSBAR_FRONT - X_CROSSBAR_BACK) * self._act
        return cross - PRONG_LEN, cross

    async def _belt_loop(self) -> None:
        while not self._closed:
            try:
                p = self._p()
                if self._belt:
                    if self._box is None and self._boxes_left > 0:
                        self._spawn_box(p)
                    box = self._box
                    if box is not None and box["state"] == "belt":
                        box["x"] = min(
                            0.0, box["x"] + p.speeds.belt * self.scale * 0.02
                        )
                await asyncio.sleep(0.02)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001 - симулятор не должен падать
                await asyncio.sleep(0.05)

    def _spawn_box(self, p: params_module.Params) -> None:
        if self._box is not None or self._boxes_left <= 0:
            return
        self._boxes_left -= 1
        self._box = {
            "x": -420.0,
            "y": p.points.x_pick,
            "z": p.geometry.belt_z,
            "state": "belt",
        }

    def _update_box(self) -> None:
        p = self._p()
        g = p.geometry
        box = self._box
        if box is None:
            return
        if box["state"] == "belt":
            if (
                abs(self._pos["x"] - box["y"]) <= 30.0
                and self._act >= 0.85
                and self._pos["y"] >= g.belt_z + g.h_hang
            ):
                box["state"] = "held"
                box["y"] = self._pos["x"]
                box["z"] = self._pos["y"] - g.h_hang
                self._belt = False
        elif box["state"] == "held":
            box["y"] = self._pos["x"]
            box["z"] = self._pos["y"] - g.h_hang
            if box["z"] <= 0.0:
                box["z"] = 0.0
                box["state"] = "table"
                self._placed += 1

    # ------------------------------------------------------------------ test helpers

    def inject_box_at_edge(self) -> None:
        """Поставить коробку прямо у края (для демо/тестов)."""
        p = self._p()
        if self._box is None and self._boxes_left > 0:
            self._boxes_left -= 1
            self._box = {
                "x": 0.0,
                "y": p.points.x_pick,
                "z": p.geometry.belt_z,
                "state": "belt",
            }

    def clear_box(self) -> None:
        self._box = None

    def restart(self) -> None:
        p = self._p()
        self._boxes_left = self._boxes_total
        self._placed = 0
        self._box = None
        self._placed_box = None
        self._belt = False
        self._estop = False
        self._halt = False
        self._act = 0.0
        self._act_target = 0.0
        self._pos = {"x": p.points.x_home, "y": p.travel.y_max}
