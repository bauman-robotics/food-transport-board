"""Контроллер машины: автомат цикла, хоуминг, ручные команды, E-stop.

Цикл описан линейной корутиной: на каждом шаге проверяется пауза/аварийный
стоп, после каждого движения читаются датчики. Ошибка переводит машину в
ERROR; для продолжения нужен reset и повторный HOME.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from enum import Enum
from typing import Any

from ..params import Params, ParamsStore
from .hal.base import Backend, BackendError


class MachineState(str, Enum):
    IDLE = "idle"
    HOMING = "homing"
    RUNNING = "running"
    PAUSED = "paused"
    ERROR = "error"
    ESTOP = "estop"


class Step(str, Enum):
    PARK = "park"
    WAIT_BOX = "wait_box"
    APPROACH = "approach"
    INSERT = "insert"
    LIFT = "lift"
    TRANSFER = "transfer"
    LOWER = "lower"
    RELEASE = "release"
    RETURN = "return"


STEP_ORDER: tuple[Step, ...] = (
    Step.PARK,
    Step.WAIT_BOX,
    Step.APPROACH,
    Step.INSERT,
    Step.LIFT,
    Step.TRANSFER,
    Step.LOWER,
    Step.RELEASE,
    Step.RETURN,
)


class MachineError(RuntimeError):
    """Ошибка логики/механики, требующая вмешательства."""


class NoBoxes(Exception):
    """Коробки на ленте закончились (не ошибка)."""


class Aborted(Exception):
    """Цикл остановлен пользователем."""


class Machine:
    def __init__(self, backend: Backend, store: ParamsStore, *, log_size: int = 300):
        self.backend = backend
        self.store = store
        self.state = MachineState.IDLE
        self.step: str | None = None
        self.step_index = 0
        self.message = "Готов к работе"
        self.error: str | None = None
        self.homed = False
        self.boxes_done = 0
        self.errors = 0
        self.belt_on = False
        self.actuator_pos = "unknown"
        self._task: asyncio.Task | None = None
        self._abort = False
        self._pause = False
        self._estop = False
        self._cmd_lock = asyncio.Lock()
        self._log_entries: deque[dict[str, Any]] = deque(maxlen=log_size)
        self._log_seq = 0
        self._log("info", "Контроллер запущен")

    # ------------------------------------------------------------------ log / snapshot

    def _log(self, level: str, msg: str) -> None:
        self._log_seq += 1
        self._log_entries.append(
            {"id": self._log_seq, "ts": round(time.time(), 3), "level": level, "msg": msg}
        )

    def logs(self, limit: int = 60) -> list[dict[str, Any]]:
        return list(self._log_entries)[-limit:]

    def snapshot(self) -> dict[str, Any]:
        pos = self.backend.position()
        sensors = self.backend.sensors()
        return {
            "ts": round(time.time(), 3),
            "backend": self.backend.name,
            "is_sim": self.backend.is_sim,
            "state": self.state.value,
            "step": self.step,
            "step_index": self.step_index,
            "step_total": len(STEP_ORDER),
            "steps": [s.value for s in STEP_ORDER],
            "message": self.message,
            "error": self.error,
            "homed": self.homed,
            "position": {
                "x": round(float(pos.get("x", 0.0)), 2),
                "y": round(float(pos.get("y", 0.0)), 2),
            },
            "sensors": sensors.as_dict(),
            "outputs": {"belt": self.belt_on, "actuator": self.actuator_pos},
            "counters": {"boxes_done": self.boxes_done, "errors": self.errors},
            "sim": self.backend.describe(),
            "logs": self.logs(40),
        }

    # ------------------------------------------------------------------ commands

    async def home(self) -> None:
        async with self._cmd_lock:
            if self.state in (MachineState.RUNNING, MachineState.PAUSED, MachineState.HOMING):
                raise MachineError("нельзя хоумиться во время цикла")
            if self._estop:
                raise MachineError("сначала сбросьте E-STOP")
            self.state = MachineState.HOMING
            self.error = None
            self.message = "Хоуминг…"
            self.step = Step.PARK.value
            self._log("info", "Хоуминг: Y вверх, затем X")
        try:
            await self.backend.home("xy")
            p = self.store.get()
            await self.backend.actuator("retract")
            self.actuator_pos = "back"
            await self.backend.move("y", p.points.y_safe, p.speeds.y)
            await self.backend.move("x", p.points.x_pick, p.speeds.x)
            self.homed = True
            self.message = "Дома, в парке. Можно запускать цикл"
            self._log("info", "Хоуминг завершён")
        except (BackendError, MachineError) as exc:
            self._fail(f"Хоуминг: {exc}")
        finally:
            self.step = None
            self.step_index = 0
            if self.state == MachineState.HOMING:
                self.state = MachineState.IDLE

    async def start_cycle(self) -> None:
        if self._estop:
            raise MachineError("сначала сбросьте E-STOP")
        if self.state == MachineState.ERROR:
            raise MachineError("сначала сбросьте ошибку")
        if not self.homed:
            raise MachineError("сначала выполните HOME")
        if self.state not in (MachineState.IDLE,):
            raise MachineError(f"нельзя запустить из состояния {self.state.value}")
        if self._task and not self._task.done():
            raise MachineError("цикл уже выполняется")
        self.error = None
        self._abort = False
        self._pause = False
        self.state = MachineState.RUNNING
        self.message = "Цикл запущен"
        self._log("info", "Цикл запущен")
        self._task = asyncio.create_task(self._run_cycle(), name="cycle")

    async def pause(self) -> None:
        if self.state != MachineState.RUNNING:
            raise MachineError("пауза доступна только во время цикла")
        self._pause = True
        self.state = MachineState.PAUSED
        self.message = "Пауза после текущего шага"
        self._log("warn", "Пауза")

    async def resume(self) -> None:
        if self.state != MachineState.PAUSED:
            raise MachineError("не на паузе")
        self._pause = False
        self.state = MachineState.RUNNING
        self.message = "Продолжаем"
        self._log("info", "Продолжение")

    async def stop(self) -> None:
        was_active = self.state in (MachineState.RUNNING, MachineState.PAUSED)
        self._abort = True
        self._pause = False
        self.belt_on = False
        try:
            await self.backend.belt(False)
            await self.backend.actuator("stop")
            await self.backend.stop(hard=False)
        except BackendError as exc:
            self._log("error", f"Останов: {exc}")
        if self._task:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=15.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
        self._task = None
        self.step = None
        self.step_index = 0
        if not self._estop:
            self.state = MachineState.IDLE
            if was_active:
                self.message = "Остановлено"
                self._log("warn", "Цикл остановлен")

    async def estop(self) -> None:
        self._estop = True
        self._abort = True
        self._pause = False
        self.belt_on = False
        try:
            await self.backend.stop(hard=True)
        finally:
            self.state = MachineState.ESTOP
            self.error = "АВАРИЙНЫЙ ОСТАНОВ"
            self.message = "E-STOP: снимите причину и сбросьте"
            self._log("error", "E-STOP")

    async def reset(self) -> None:
        if self._task and not self._task.done():
            raise MachineError("сначала остановите цикл")
        await self.backend.reset()
        self._estop = False
        self._abort = False
        self._pause = False
        self.error = None
        self.homed = False
        self.state = MachineState.IDLE
        self.message = "Сброшено. Выполните HOME"
        self._log("info", "Сброс ошибки")

    # ------------------------------------------------------------------ manual

    async def jog(self, axis: str, delta: float, speed: float | None = None) -> None:
        self._require_manual(axis)
        p = self.store.get()
        pos = self.backend.position()
        target = pos[axis] + delta
        await self.backend.move(axis, target, speed or p.speeds.__getattribute__(axis))
        self.message = f"{axis.upper()} {target:.1f}"

    async def move_to(self, axis: str, target: float, speed: float | None = None) -> None:
        self._require_manual(axis)
        p = self.store.get()
        await self.backend.move(axis, target, speed or p.speeds.__getattribute__(axis))
        self.message = f"{axis.upper()} {target:.1f}"

    async def belt(self, on: bool) -> None:
        if self.state != MachineState.IDLE:
            raise MachineError("лента доступна только в IDLE")
        p = self.store.get()
        pos = self.backend.position()
        if on:
            if pos["y"] < p.points.y_safe - 2.0:
                raise MachineError("вилка ниже безопасной высоты — лента заблокирована")
            if abs(pos["x"] - p.points.x_pick) > 3.0:
                raise MachineError("вилка не в парке по X — лента заблокирована")
            if self.actuator_pos not in ("back", "unknown"):
                raise MachineError("линейник выдвинут — лента заблокирована")
        await self.backend.belt(on)
        self.belt_on = on
        self._log("info", f"Лента {'вкл' if on else 'выкл'}")

    async def actuator(self, cmd: str) -> None:
        if self.state != MachineState.IDLE:
            raise MachineError("линейник доступен только в IDLE")
        await self.backend.actuator(cmd)
        if cmd == "extend":
            self.actuator_pos = "front"
        elif cmd == "retract":
            self.actuator_pos = "back"
        self._log("info", f"Линейник: {cmd}")

    async def teach(self, point: str) -> Params:
        if self.state not in (MachineState.IDLE,):
            raise MachineError("обучение доступно только в IDLE")
        p = self.store.get()
        if point not in p.points.model_fields:
            raise MachineError(f"неизвестная точка {point}")
        pos = self.backend.position()
        value = pos["x"] if point.startswith("x_") else pos["y"]
        data = p.model_dump(mode="json")
        data["points"][point] = round(value, 2)
        new_p = Params.model_validate(data)
        self.store.save(new_p)
        self._log("info", f"Точка {point} = {value:.2f} мм")
        return new_p

    def _require_manual(self, axis: str) -> None:
        if axis not in ("x", "y"):
            raise MachineError(f"неизвестная ось {axis}")
        if self.state != MachineState.IDLE:
            raise MachineError("ручные перемещения доступны только в IDLE")

    # ------------------------------------------------------------------ cycle

    async def _run_cycle(self) -> None:
        try:
            await self._park()
            while True:
                await self._wait_box()
                await self._approach()
                await self._insert()
                await self._lift()
                await self._transfer()
                await self._lower()
                await self._release()
                await self._return()
                self.boxes_done += 1
                self._log("info", f"Коробка №{self.boxes_done} на столе")
        except NoBoxes:
            self.message = "Коробки на ленте закончились"
            self._log("info", "Коробки закончились — цикл завершён")
        except Aborted:
            self._log("warn", "Цикл прерван")
        except (MachineError, BackendError) as exc:
            self._fail(str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - ошибка не должна вешать цикл
            self._fail(f"неожиданная ошибка: {exc!r}")
        finally:
            self.belt_on = False
            try:
                await self.backend.belt(False)
                await self.backend.actuator("stop")
            except BackendError:
                pass
            if self._estop:
                self.state = MachineState.ESTOP
            elif self.error:
                self.state = MachineState.ERROR
            else:
                self.state = MachineState.IDLE
                if self.message == "Цикл запущен":
                    self.message = "Готов к работе"
            self.step = None
            self.step_index = 0

    async def _park(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.PARK)
        pos = self.backend.position()
        if pos["y"] < p.points.y_safe - 0.5:
            await self._move("y", p.points.y_safe, p.speeds.y)
        if abs(pos["x"] - p.points.x_pick) > 0.5:
            await self._move("x", p.points.x_pick, p.speeds.x)
        if self.actuator_pos != "back":
            await self.backend.actuator("retract")
            self.actuator_pos = "back"
        self._log("info", "В парке")

    async def _wait_box(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.WAIT_BOX)
        await self.backend.belt(True)
        self.belt_on = True
        self._log("info", "Ждём коробку у края ленты")
        started = time.monotonic()
        while True:
            if self._abort:
                raise Aborted()
            if self._pause:
                await self.backend.belt(False)
                self.belt_on = False
                await self._gate()
                await self.backend.belt(True)
                self.belt_on = True
            sensors = self.backend.sensors()
            if sensors.estop:
                raise MachineError("E-STOP")
            if sensors.s1:
                # Реакция сразу по первому срабатыванию: лента стоп.
                # Антидребезг — ПОСЛЕ действия: если это был блик/шум,
                # лента снова включится, и потерь нет.
                await self.backend.belt(False)
                self.belt_on = False
                await asyncio.sleep(p.timings.sensor_verify)
                if self.backend.sensors().s1:
                    break
                self._log("warn", "Датчик мигнул — ложное срабатывание, лента снова пущена")
                await self.backend.belt(True)
                self.belt_on = True
            if time.monotonic() - started > p.timings.belt_timeout:
                await self.backend.belt(False)
                self.belt_on = False
                raise NoBoxes()
            await asyncio.sleep(p.timings.sensor_poll)
        await self.backend.belt(False)
        self.belt_on = False
        await asyncio.sleep(p.timings.sensor_settle)
        self._log("info", "Коробка у края, лента остановлена")

    async def _approach(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.APPROACH)
        await self._move("y", p.points.y_safe, p.speeds.y)
        await self._move("x", p.points.x_pick, p.speeds.x)
        await self._move("y", p.points.y_insert, p.speeds.y)

    async def _insert(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.INSERT)
        await self.backend.actuator("extend")
        self.actuator_pos = "front"
        await asyncio.sleep(p.timings.sensor_settle)
        if not self.backend.sensors().s2:
            raise MachineError("S2: коробки нет в вилке — ввод не удался")

    async def _lift(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.LIFT)
        await self._move("y", p.points.y_lift, p.speeds.y_slow)
        await asyncio.sleep(p.timings.sensor_settle)
        sensors = self.backend.sensors()
        if sensors.s1:
            raise MachineError("S1: коробка осталась на ленте — не захватилась")
        if not sensors.s2:
            raise MachineError("S2: коробка потерялась при подъёме")

    async def _transfer(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.TRANSFER)
        await self._move("y", p.points.y_safe, p.speeds.y)
        await self._move("x", p.points.x_drop, p.speeds.x)

    async def _lower(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.LOWER)
        await self._move("y", p.points.y_place, p.speeds.y)
        await self._move("y", p.points.y_release, p.speeds.y_slow)

    async def _release(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.RELEASE)
        await self.backend.actuator("retract")
        self.actuator_pos = "back"
        await asyncio.sleep(p.timings.sensor_settle)
        if self.backend.sensors().s2:
            raise MachineError("S2: коробка не отпустилась — осталась в вилке")

    async def _return(self) -> None:
        p = self.store.get()
        await self._begin_step(Step.RETURN)
        await self._move("y", p.points.y_safe, p.speeds.y)
        await self._move("x", p.points.x_pick, p.speeds.x)

    # ------------------------------------------------------------------ helpers

    async def _begin_step(self, step: Step) -> None:
        await self._gate()
        self.step = step.value
        self.step_index = STEP_ORDER.index(step) + 1
        self._log("step", f"шаг {step.value}")

    async def _gate(self) -> None:
        if self._abort:
            raise Aborted()
        while self._pause:
            if self._abort:
                raise Aborted()
            await asyncio.sleep(0.05)
        if self._abort:
            raise Aborted()

    async def _move(self, axis: str, target: float, speed: float) -> None:
        await self._gate()
        try:
            await self.backend.move(axis, target, speed)
        except BackendError as exc:
            raise MachineError(f"{axis.upper()}→{target:.1f}: {exc}") from exc
        await self._gate()

    def _fail(self, msg: str) -> None:
        self.error = msg
        self.state = MachineState.ERROR
        self.message = msg
        self.errors += 1
        self._log("error", msg)
        if self.backend.is_sim is False:
            return
