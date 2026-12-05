from __future__ import annotations

from pathlib import Path

from ...params import ParamsStore
from .base import Backend
from .sim import SimBackend


def create_backend(
    store: ParamsStore,
    *,
    kind: str,
    hardware_path: Path,
    speed_scale: float = 1.0,
    boxes: int = 4,
) -> Backend:
    kind = kind.lower()
    if kind in ("sim", "simulator"):
        return SimBackend(store.get, speed_scale=speed_scale, boxes=boxes)
    if kind in ("hardware", "hw", "klipper"):
        from .hardware import build_hardware  # noqa: PLC0415 - ленивый импорт

        return build_hardware(hardware_path)
    raise ValueError(f"неизвестный бэкенд: {kind}")
