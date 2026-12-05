from __future__ import annotations

import asyncio

import pytest

from app.machine.hal.sim import SimBackend
from app.params import ParamsStore


@pytest.mark.asyncio
async def test_belt_brings_box_to_edge(store: ParamsStore) -> None:
    backend = SimBackend(store.get, speed_scale=50.0)
    await backend.connect()
    try:
        assert backend.sensors().s1 is False
        await backend.belt(True)
        for _ in range(100):
            await asyncio.sleep(0.01)
            if backend.sensors().s1:
                break
        assert backend.sensors().s1 is True
        await backend.belt(False)
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_insert_lift_attaches_box(store: ParamsStore) -> None:
    backend = SimBackend(store.get, speed_scale=50.0)
    await backend.connect()
    try:
        backend.inject_box_at_edge()
        assert backend.sensors().s1 is True
        await backend.move("z", 425.0, 100.0)
        await backend.actuator("extend")
        assert backend.sensors().s2 is True
        assert backend.sensors().s1 is True
        await backend.move("z", 500.0, 25.0)
        assert backend.sensors().s1 is False
        assert backend.sensors().s2 is True
        box = backend.describe()["box"]
        assert box["state"] == "held"
        assert box["z"] == pytest.approx(500.0 - store.get().geometry.h_hang, abs=1.0)
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_release_after_table(store: ParamsStore) -> None:
    backend = SimBackend(store.get, speed_scale=50.0)
    await backend.connect()
    try:
        backend.inject_box_at_edge()
        await backend.move("z", 425.0, 100.0)
        await backend.actuator("extend")
        await backend.move("z", 500.0, 25.0)
        await backend.move("y", 300.0, 150.0)
        await backend.move("z", 80.0, 100.0)
        await backend.move("z", 10.0, 25.0)
        box = backend.describe()["box"]
        assert box["state"] == "table"
        await backend.actuator("retract")
        assert backend.sensors().s2 is False
        placed = backend.describe()["placed_box"]
        assert placed is not None and placed["state"] == "table"
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_low_lift_does_not_attach(store: ParamsStore) -> None:
    backend = SimBackend(store.get, speed_scale=50.0)
    await backend.connect()
    try:
        backend.inject_box_at_edge()
        await backend.move("z", 425.0, 100.0)
        await backend.actuator("extend")
        await backend.move("z", 470.0, 25.0)
        assert backend.sensors().s1 is True
        assert backend.describe()["box"]["state"] == "belt"
    finally:
        await backend.close()
