from __future__ import annotations

import asyncio
import time

import pytest

from app.machine.controller import Machine, MachineState
from app.machine.hal.sim import SimBackend
from app.params import Params, ParamsStore


async def wait_until(pred, timeout: float = 8.0) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


@pytest.fixture
async def rig(store: ParamsStore):
    backend = SimBackend(store.get, speed_scale=50.0)
    await backend.connect()
    machine = Machine(backend, store)
    yield machine, backend
    await machine.stop()
    await backend.close()


@pytest.mark.asyncio
async def test_start_requires_home(rig) -> None:
    machine, _ = rig
    with pytest.raises(Exception):
        await machine.start_cycle()


@pytest.mark.asyncio
async def test_home_parks_machine(rig) -> None:
    machine, backend = rig
    await machine.home()
    assert machine.homed is True
    assert machine.state == MachineState.IDLE
    p = machine.store.get()
    pos = backend.position()
    assert pos["y"] == pytest.approx(p.points.y_pick, abs=0.5)
    assert pos["z"] == pytest.approx(p.points.z_safe, abs=0.5)


@pytest.mark.asyncio
async def test_full_cycle_moves_one_box(rig) -> None:
    machine, backend = rig
    await machine.home()
    await machine.start_cycle()
    assert await wait_until(lambda: machine.boxes_done >= 1, 8.0), machine.error
    assert machine.error is None
    await machine.stop()
    assert machine.state == MachineState.IDLE


@pytest.mark.asyncio
async def test_pause_and_resume(rig) -> None:
    machine, _ = rig
    await machine.home()
    await machine.start_cycle()
    await asyncio.sleep(0.05)
    await machine.pause()
    assert machine.state == MachineState.PAUSED
    step_before = machine.step
    await asyncio.sleep(0.2)
    assert machine.step == step_before  # цикл стоит
    await machine.resume()
    assert machine.state == MachineState.RUNNING
    await machine.stop()


@pytest.mark.asyncio
async def test_stop_returns_to_idle(rig) -> None:
    machine, _ = rig
    await machine.home()
    await machine.start_cycle()
    await asyncio.sleep(0.1)
    await machine.stop()
    assert machine.state == MachineState.IDLE
    assert machine.step is None


@pytest.mark.asyncio
async def test_low_lift_raises_error(rig) -> None:
    machine, _ = rig
    p = machine.store.get()
    data = p.model_dump(mode="json")
    data["points"]["z_lift"] = 470.0
    machine.store.save(Params.model_validate(data))
    await machine.home()
    await machine.start_cycle()
    assert await wait_until(lambda: machine.state == MachineState.ERROR, 8.0)
    assert "S1" in (machine.error or "")


@pytest.mark.asyncio
async def test_teach_updates_point(rig) -> None:
    machine, _ = rig
    await machine.home()
    await machine.move_to("z", 450.0, 50.0)
    await machine.teach("z_insert")
    assert machine.store.get().points.z_insert == pytest.approx(450.0, abs=0.1)


@pytest.mark.asyncio
async def test_estop_and_reset(rig) -> None:
    machine, _ = rig
    await machine.home()
    await machine.estop()
    assert machine.state == MachineState.ESTOP
    with pytest.raises(Exception):
        await machine.start_cycle()
    await machine.reset()
    assert machine.state == MachineState.IDLE
    assert machine.homed is False
