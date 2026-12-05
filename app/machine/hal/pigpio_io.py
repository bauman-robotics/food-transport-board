"""Адаптер ленты, линейника и датчиков через pigpio (Raspberry Pi GPIO).

Требует запущенного pigpiod (sudo systemctl enable --now pigpiod) и модуль
pigpio в venv. Код не тестировался на железе: проверьте пины и активные
уровни под свою разводку, прежде чем подавать питание на моторы.
"""

from __future__ import annotations

import asyncio
import time

from pydantic import BaseModel, ConfigDict

from .base import BackendError, Sensors


class PigpioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str | None = None
    belt_pwm: int = 12
    belt_en: int = 23
    actuator_rpwm: int = 13
    actuator_lpwm: int = 19
    actuator_en: int = 26
    s1: int = 5
    s2: int = 6
    estop: int = 16
    actuator_front: int | None = None
    actuator_back: int | None = None
    active_low_sensors: bool = True
    belt_pwm_freq: int = 1000
    actuator_travel_s: float = 4.0
    actuator_timeout_s: float = 8.0
    debounce_polls: int = 3


class PigpioIo:
    def __init__(self, config: PigpioConfig):
        self.config = config
        self._pi = None
        self._sensors = Sensors()
        self._task: asyncio.Task | None = None
        self._closed = False
        self._counters = {"s1": 0, "s2": 0, "estop": 0}

    async def connect(self) -> None:
        try:
            import pigpio  # noqa: PLC0415 - ленивый импорт, чтобы sim не требовал pigpio
        except ImportError as exc:
            raise BackendError("модуль pigpio не установлен (pip install pigpio)") from exc
        self._pi = pigpio.pi(self.config.host) if self.config.host else pigpio.pi()
        if not self._pi.connected:
            raise BackendError("pigpio: нет связи с pigpiod (запущен ли демон?)")
        c = self.config
        for pin in (c.belt_pwm, c.belt_en, c.actuator_rpwm, c.actuator_lpwm, c.actuator_en):
            self._pi.set_mode(pin, pigpio.OUTPUT)
        for pin in (c.s1, c.s2, c.estop):
            self._pi.set_mode(pin, pigpio.INPUT)
            self._pi.set_pull_up_down(pin, pigpio.PUD_UP)
        self._pi.set_PWM_frequency(c.belt_pwm, c.belt_pwm_freq)
        self._pi.write(c.belt_en, 1)
        self._pi.write(c.actuator_en, 1)
        self._belt(False)
        self._actuator_stop()
        self._closed = False
        self._task = asyncio.create_task(self._poll(), name="pigpio-poll")

    async def close(self) -> None:
        self._closed = True
        if self._task:
            self._task.cancel()
        self._belt(False)
        self._actuator_stop()
        if self._pi:
            self._pi.stop()

    async def _poll(self) -> None:
        c = self.config
        while not self._closed:
            try:
                for name, pin in (("s1", c.s1), ("s2", c.s2), ("estop", c.estop)):
                    raw = bool(self._pi.read(pin))
                    if c.active_low_sensors:
                        raw = not raw
                    if raw != getattr(self._sensors, name):
                        self._counters[name] += 1
                        if self._counters[name] >= c.debounce_polls:
                            setattr(self._sensors, name, raw)
                            self._counters[name] = 0
                    else:
                        self._counters[name] = 0
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.01)

    def sensors(self) -> Sensors:
        return self._sensors

    # ------------------------------------------------------------------ outputs

    def _belt(self, on: bool) -> None:
        if not self._pi:
            return
        self._pi.set_PWM_dutycycle(self.config.belt_pwm, 255 if on else 0)

    async def belt(self, on: bool) -> None:
        self._belt(on)

    def _actuator_stop(self) -> None:
        if not self._pi:
            return
        self._pi.set_PWM_dutycycle(self.config.actuator_rpwm, 0)
        self._pi.set_PWM_dutycycle(self.config.actuator_lpwm, 0)

    async def actuator(self, cmd: str) -> None:
        if cmd == "stop":
            self._actuator_stop()
            return
        if cmd not in ("extend", "retract"):
            raise BackendError(f"неизвестная команда линейника: {cmd}")
        assert self._pi is not None
        if cmd == "extend":
            self._pi.set_PWM_dutycycle(self.config.actuator_lpwm, 0)
            self._pi.set_PWM_dutycycle(self.config.actuator_rpwm, 255)
        else:
            self._pi.set_PWM_dutycycle(self.config.actuator_rpwm, 0)
            self._pi.set_PWM_dutycycle(self.config.actuator_lpwm, 255)
        try:
            await self._wait_actuator(cmd)
        finally:
            self._actuator_stop()

    async def _wait_actuator(self, cmd: str) -> None:
        c = self.config
        pin = c.actuator_front if cmd == "extend" else c.actuator_back
        t0 = time.monotonic()
        if pin is None:
            await asyncio.sleep(min(c.actuator_travel_s, c.actuator_timeout_s))
            return
        while time.monotonic() - t0 < c.actuator_timeout_s:
            raw = bool(self._pi.read(pin))
            if c.active_low_sensors:
                raw = not raw
            if raw:
                return
            await asyncio.sleep(0.01)
        raise BackendError(f"линейник: таймаут {cmd} (концевик не сработал)")

    async def stop(self, hard: bool = False) -> None:
        self._belt(False)
        self._actuator_stop()

    async def reset(self) -> None:
        self._sensors = Sensors()
