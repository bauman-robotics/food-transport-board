from __future__ import annotations

from pathlib import Path

import pytest

from app.params import Params, ParamsStore, Speeds, Timings


def fast_params() -> Params:
    """Параметры с короткими таймингами, чтобы тесты цикла шли быстро."""
    return Params(
        timings=Timings(
            belt_timeout=5.0,
            sensor_settle=0.01,
            actuator_timeout=5.0,
            move_timeout=10.0,
            sensor_poll=0.005,
        ),
        speeds=Speeds(x=150.0, y=100.0, y_slow=25.0, belt=200.0),
    )


@pytest.fixture
def params_path(tmp_path: Path) -> Path:
    store = ParamsStore(tmp_path / "params.yaml")
    store.save(fast_params())
    return store.path


@pytest.fixture
def store(params_path: Path) -> ParamsStore:
    s = ParamsStore(params_path)
    s.load()
    return s
