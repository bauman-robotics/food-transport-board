from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.params import Params


def test_defaults_are_consistent() -> None:
    p = Params()
    d = p.derived()
    assert 0 < d["h_hang"] < p.geometry.box_height
    assert d["gap_min"] < p.geometry.fork_gap < d["gap_max"]
    assert p.warnings() == []


def test_default_geometry_numbers() -> None:
    p = Params()
    g = p.geometry
    assert g.h_hang == pytest.approx(80.0, abs=0.1)
    assert g.z_cg == pytest.approx(64.0, abs=0.2)
    assert g.width_at(0) == pytest.approx(108.0)
    assert g.width_at(120) == pytest.approx(132.0)


def test_z_ordering_is_enforced() -> None:
    p = Params()
    data = p.model_dump(mode="json")
    data["points"]["z_lift"] = data["points"]["z_insert"]
    with pytest.raises(ValidationError):
        Params.model_validate(data)


def test_top_must_be_wider_than_base() -> None:
    p = Params()
    data = p.model_dump(mode="json")
    data["geometry"]["box_top"] = data["geometry"]["box_base"]
    with pytest.raises(ValidationError):
        Params.model_validate(data)


def test_gap_too_small_warns() -> None:
    p = Params()
    data = p.model_dump(mode="json")
    data["geometry"]["fork_gap"] = 112.0
    p2 = Params.model_validate(data)
    assert any("нижней границы" in w or "ниже" in w for w in p2.warnings())


def test_low_lift_warns() -> None:
    p = Params()
    data = p.model_dump(mode="json")
    data["points"]["z_lift"] = 470.0
    p2 = Params.model_validate(data)
    assert any("z_lift" in w for w in p2.warnings())


def test_store_roundtrip(tmp_path) -> None:
    from app.params import ParamsStore

    path = tmp_path / "p.yaml"
    s = ParamsStore(path)
    s.load()
    assert path.exists()
    p = s.get()
    p.speeds.z = 42.0
    s.save(p)
    s2 = ParamsStore(path)
    assert s2.load().speeds.z == 42.0
