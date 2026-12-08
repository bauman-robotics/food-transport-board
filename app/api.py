"""REST API пульта."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .machine import MachineError
from .machine.controller import Machine
from .machine.hal.base import BackendError
from .machine.hal.sim import SimBackend
from .params import Params

router = APIRouter(prefix="/api")


def _machine(request: Request) -> Machine:
    return request.app.state.machine


def _params_payload(machine: Machine) -> dict[str, Any]:
    p = machine.store.get()
    return {
        "params": p.model_dump(mode="json"),
        "derived": p.derived(),
        "warnings": p.warnings(),
    }


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, MachineError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, BackendError):
        return HTTPException(status_code=502, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail=f"внутренняя ошибка: {exc!r}")


class OkOut(BaseModel):
    ok: bool = True
    message: str = ""


class JogIn(BaseModel):
    axis: Literal["x", "y"]
    delta: float = Field(..., description="Смещение, мм (может быть отрицательным)")
    speed: float | None = Field(None, gt=0.0)


class MoveIn(BaseModel):
    axis: Literal["x", "y"]
    target: float
    speed: float | None = Field(None, gt=0.0)


class BeltIn(BaseModel):
    on: bool


class ActuatorIn(BaseModel):
    action: Literal["extend", "retract", "stop"]


class TeachIn(BaseModel):
    point: str


class SimIn(BaseModel):
    action: Literal["reset", "load", "clear"]


@router.get("/state")
async def get_state(request: Request) -> dict[str, Any]:
    return _machine(request).snapshot()


@router.get("/params")
async def get_params(request: Request) -> dict[str, Any]:
    return _params_payload(_machine(request))


@router.put("/params")
async def put_params(request: Request, params: Params) -> dict[str, Any]:
    machine = _machine(request)
    if machine.state.value in ("running", "paused", "homing"):
        raise HTTPException(409, "нельзя менять параметры во время движения")
    machine.store.save(params)
    machine.message = "Параметры сохранены"
    return _params_payload(machine)


@router.post("/params/reset")
async def reset_params(request: Request) -> dict[str, Any]:
    machine = _machine(request)
    if machine.state.value in ("running", "paused", "homing"):
        raise HTTPException(409, "нельзя менять параметры во время движения")
    machine.store.reset()
    machine.message = "Параметры сброшены к умолчанию"
    return _params_payload(machine)


@router.post("/teach", response_model=None)
async def teach(request: Request, body: TeachIn) -> dict[str, Any]:
    machine = _machine(request)
    try:
        await machine.teach(body.point)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return _params_payload(machine)


@router.post("/cycle/start", response_model=OkOut)
async def cycle_start(request: Request) -> OkOut:
    machine = _machine(request)
    try:
        await machine.start_cycle()
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut(message="Цикл запущен")


@router.post("/cycle/pause", response_model=OkOut)
async def cycle_pause(request: Request) -> OkOut:
    try:
        await _machine(request).pause()
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut(message="Пауза")


@router.post("/cycle/resume", response_model=OkOut)
async def cycle_resume(request: Request) -> OkOut:
    try:
        await _machine(request).resume()
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut(message="Продолжение")


@router.post("/cycle/stop", response_model=OkOut)
async def cycle_stop(request: Request) -> OkOut:
    try:
        await _machine(request).stop()
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut(message="Остановлено")


@router.post("/home", response_model=OkOut)
async def home(request: Request) -> OkOut:
    try:
        await _machine(request).home()
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut(message="Хоуминг выполнен")


@router.post("/estop", response_model=OkOut)
async def estop(request: Request) -> OkOut:
    await _machine(request).estop()
    return OkOut(message="E-STOP")


@router.post("/reset", response_model=OkOut)
async def reset(request: Request) -> OkOut:
    try:
        await _machine(request).reset()
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut(message="Сброшено")


@router.post("/jog", response_model=OkOut)
async def jog(request: Request, body: JogIn) -> OkOut:
    try:
        await _machine(request).jog(body.axis, body.delta, body.speed)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut()


@router.post("/move", response_model=OkOut)
async def move(request: Request, body: MoveIn) -> OkOut:
    try:
        await _machine(request).move_to(body.axis, body.target, body.speed)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut()


@router.post("/belt", response_model=OkOut)
async def belt(request: Request, body: BeltIn) -> OkOut:
    try:
        await _machine(request).belt(body.on)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut(message="Лента " + ("включена" if body.on else "выключена"))


@router.post("/actuator", response_model=OkOut)
async def actuator(request: Request, body: ActuatorIn) -> OkOut:
    try:
        await _machine(request).actuator(body.action)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    return OkOut(message=f"Линейник: {body.action}")


@router.post("/sim", response_model=OkOut)
async def sim_control(request: Request, body: SimIn) -> OkOut:
    machine = _machine(request)
    backend = machine.backend
    if not isinstance(backend, SimBackend):
        raise HTTPException(409, "симулятор не активен")
    if machine.state.value in ("running", "paused", "homing"):
        raise HTTPException(409, "сначала остановите цикл")
    if body.action == "reset":
        backend.restart()
        machine.boxes_done = 0
        machine.errors = 0
        machine.belt_on = False
        machine.actuator_pos = "back"
        machine.message = "Стенд сброшен: 4 коробки, вилка в парке"
        machine._log("info", "Стенд сброшен: 4 коробки, счётчик обнулён")  # noqa: SLF001
    elif body.action == "load":
        backend.inject_box_at_edge()
        machine._log("info", "Загружена коробка у края")  # noqa: SLF001
    else:
        backend.clear_box()
    return OkOut()
