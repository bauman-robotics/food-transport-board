"""Интерфейс аппаратного слоя.

Контроллер машины работает только через этот интерфейс, поэтому один и тот же
код цикла гоняется и на симуляторе, и на реальном железе (Klipper + pigpio).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


class BackendError(RuntimeError):
    """Ошибка привода/датчика/связи."""


@dataclass(slots=True)
class Sensors:
    s1: bool = False  # коробка у края ленты
    s2: bool = False  # коробка в вилке
    estop: bool = False

    def as_dict(self) -> dict[str, bool]:
        return {"s1": self.s1, "s2": self.s2, "estop": self.estop}


class Backend(ABC):
    """Движение (Y, Z), лента, линейник, датчики."""

    name: str = "base"
    is_sim: bool = False

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def home(self, axes: str = "yz") -> None:
        """Хоуминг осей. Порядок задаёт бэкенд (Z, затем Y)."""

    @abstractmethod
    async def move(self, axis: str, target: float, speed: float) -> None:
        """Перемещение до цели; завершается по достижении или бросает BackendError."""

    @abstractmethod
    async def belt(self, on: bool) -> None: ...

    @abstractmethod
    async def actuator(self, cmd: str) -> None:
        """cmd: extend | retract | stop. extend/retract ждут конца хода."""

    @abstractmethod
    async def stop(self, hard: bool = False) -> None:
        """Останов. hard=True — аварийный (E-stop, снять питание привода)."""

    @abstractmethod
    def position(self) -> dict[str, float]:
        """Последняя известная позиция осей, мм."""

    @abstractmethod
    def sensors(self) -> Sensors: ...

    def describe(self) -> dict | None:
        """Дополнительные данные для UI (только симулятор)."""
        return None

    async def reset(self) -> None:
        """Сброс защёлкнутых ошибок/E-stop. По умолчанию ничего."""
        return None
