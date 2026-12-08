"""Композитный аппаратный бэкенд: Klipper (Y/Z) + pigpio (лента/линейник/датчики)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .base import Backend, BackendError, Sensors
from .klipper import KlipperMotion
from .pigpio_io import PigpioConfig, PigpioIo


class KlipperConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = "http://127.0.0.1:7125"
    timeout: float = Field(60.0, gt=0.0)


class HardwareConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    klipper: KlipperConfig = Field(default_factory=KlipperConfig)
    pigpio: PigpioConfig = Field(default_factory=PigpioConfig)

    @classmethod
    def load(cls, path: Path) -> HardwareConfig:
        if not path.exists():
            return cls()
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


class HardwareBackend(Backend):
    name = "hardware"
    is_sim = False

    def __init__(self, motion: KlipperMotion, io: PigpioIo):
        self.motion = motion
        self.io = io

    async def connect(self) -> None:
        await self.motion.connect()
        try:
            await self.io.connect()
        except Exception:
            await self.motion.close()
            raise

    async def close(self) -> None:
        await self.io.close()
        await self.motion.close()

    async def home(self, axes: str = "xy") -> None:
        await self.motion.home(axes)

    async def move(self, axis: str, target: float, speed: float) -> None:
        await self.motion.move(axis, target, speed)

    async def belt(self, on: bool) -> None:
        await self.io.belt(on)

    async def actuator(self, cmd: str) -> None:
        await self.io.actuator(cmd)

    async def stop(self, hard: bool = False) -> None:
        await self.io.stop(hard=hard)
        await self.motion.stop(hard=hard)

    def position(self) -> dict[str, float]:
        return self.motion.position()

    def sensors(self) -> Sensors:
        return self.io.sensors()

    async def reset(self) -> None:
        await self.io.reset()
        await self.motion.reset()


def build_hardware(config_path: Path) -> HardwareBackend:
    cfg = HardwareConfig.load(config_path)
    motion = KlipperMotion(base_url=cfg.klipper.base_url, timeout=cfg.klipper.timeout)
    io = PigpioIo(cfg.pigpio)
    return HardwareBackend(motion, io)


__all__ = ["HardwareBackend", "HardwareConfig", "build_hardware", "BackendError"]
