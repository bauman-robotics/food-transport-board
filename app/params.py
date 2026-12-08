"""Параметры машины: геометрия коробки/вилки, точки, скорости, тайминги.

Все линейные величины — в миллиметрах, скорости — в мм/с, время — в секундах.
Параметры хранятся в YAML и валидируются pydantic-моделями.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Geometry(BaseModel):
    """Геометрия коробки и вилки. Коробка — усечённая пирамида, расширяющаяся вверх."""

    model_config = ConfigDict(extra="forbid")

    belt_z: float = Field(400.0, ge=0.0, description="Высота ленты над столом, мм")
    box_height: float = Field(120.0, gt=10.0, le=400.0, description="Высота коробки, мм")
    box_base: float = Field(108.0, gt=10.0, description="Сторона основания коробки, мм")
    box_top: float = Field(132.0, gt=10.0, description="Сторона верха коробки, мм")
    fork_gap: float = Field(
        124.0, gt=20.0, le=400.0, description="Просвет между штырями вилки, мм"
    )
    rod_diameter: float = Field(8.0, gt=0.0, le=30.0, description="Диаметр штыря, мм")

    @property
    def taper(self) -> float:
        """Прирост полуширины на мм высоты (k в расчётах)."""
        return (self.box_top - self.box_base) / (2.0 * self.box_height)

    def width_at(self, h: float) -> float:
        """Ширина коробки в плане на высоте h от основания."""
        h = min(max(h, 0.0), self.box_height)
        return self.box_base + 2.0 * self.taper * h

    @property
    def h_hang(self) -> float:
        """Высота пятна контакта над основанием, где ширина коробки равна просвету."""
        if self.taper <= 0.0:
            return 0.0
        return (self.fork_gap - self.box_base) / (2.0 * self.taper)

    @property
    def z_cg(self) -> float:
        """Высота центра масс усечённой пирамиды над основанием."""
        b, t, h = self.box_base, self.box_top, self.box_height
        return h * (b * b + 2.0 * b * t + 3.0 * t * t) / (4.0 * (b * b + b * t + t * t))


class Points(BaseModel):
    """Целевые точки в машинных координатах. Задаются обучением (teach)."""

    model_config = ConfigDict(extra="forbid")

    x_home: float = Field(-10.0, description="Парковка по Y после хоуминга")
    x_pick: float = Field(0.0, description="Y захвата (центр ленты)")
    x_drop: float = Field(300.0, description="Y зоны выкладки на столе")
    y_safe: float = Field(560.0, description="Безопасная высота переноса")
    y_insert: float = Field(425.0, description="Высота штырей при вводе (лента + 25)")
    y_lift: float = Field(500.0, description="Высота штырей после подъёма")
    y_place: float = Field(80.0, description="Высота штырей, когда коробка встала на стол")
    y_release: float = Field(10.0, description="Высота штырей для освобождения у стола")


class Travel(BaseModel):
    """Программные пределы осей."""

    model_config = ConfigDict(extra="forbid")

    x_min: float = -20.0
    x_max: float = 360.0
    y_min: float = 0.0
    y_max: float = 600.0

    @model_validator(mode="after")
    def _check(self) -> Travel:
        if self.x_min >= self.x_max:
            raise ValueError("x_min должен быть меньше x_max")
        if self.y_min >= self.y_max:
            raise ValueError("y_min должен быть меньше y_max")
        return self


class Speeds(BaseModel):
    """Скорости перемещений, мм/с."""

    model_config = ConfigDict(extra="forbid")

    x: float = Field(150.0, gt=0.0)
    y: float = Field(100.0, gt=0.0)
    y_slow: float = Field(25.0, gt=0.0)
    belt: float = Field(200.0, gt=0.0, description="Скорость ленты для симулятора")


class Timings(BaseModel):
    """Тайминги и антидребезг, секунды."""

    model_config = ConfigDict(extra="forbid")

    belt_timeout: float = Field(30.0, gt=0.0, description="Ожидание коробки у края")
    sensor_settle: float = Field(0.15, ge=0.0, description="Пауза после срабатывания датчика")
    sensor_verify: float = Field(
        0.05, ge=0.0, le=2.0,
        description="Проверка после первого срабатывания (антидребезг по факту реакции)",
    )
    actuator_timeout: float = Field(10.0, gt=0.0)
    move_timeout: float = Field(60.0, gt=0.0)
    sensor_poll: float = Field(0.02, gt=0.0)


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid")

    geometry: Geometry = Field(default_factory=Geometry)
    points: Points = Field(default_factory=Points)
    travel: Travel = Field(default_factory=Travel)
    speeds: Speeds = Field(default_factory=Speeds)
    timings: Timings = Field(default_factory=Timings)

    @model_validator(mode="after")
    def _check(self) -> Params:
        g, p, tr, s = self.geometry, self.points, self.travel, self.speeds
        if g.box_top <= g.box_base:
            raise ValueError("верх коробки должен быть шире основания (сужается к основанию)")
        if g.fork_gap <= g.box_base:
            raise ValueError("просвет вилки должен быть больше основания коробки")

        y_chain = [
            ("y_min", tr.y_min),
            ("y_release", p.y_release),
            ("y_place", p.y_place),
            ("y_insert", p.y_insert),
            ("y_lift", p.y_lift),
            ("y_safe", p.y_safe),
            ("y_max", tr.y_max),
        ]
        for (n1, v1), (n2, v2) in zip(y_chain, y_chain[1:]):
            if not v1 < v2:
                raise ValueError(f"нарушен порядок по Y: {n1}={v1} должно быть меньше {n2}={v2}")

        for name, value in (("x_pick", p.x_pick), ("x_drop", p.x_drop)):
            if not (tr.x_min <= value <= tr.x_max):
                raise ValueError(f"{name}={value} вне пределов [{tr.x_min}, {tr.x_max}]")
        if not (tr.x_min <= p.x_home <= tr.x_max):
            raise ValueError(f"x_home={p.x_home} вне пределов оси Y")
        if not s.y_slow <= s.y:
            raise ValueError("y_slow должен быть не больше z")
        if p.y_insert <= g.belt_z:
            raise ValueError("y_insert должен быть выше ленты (belt_z)")
        return self

    def derived(self) -> dict[str, Any]:
        """Расчётные величины: окно захвата, высота зависания, ЦМ."""
        g, p = self.geometry, self.points
        k = g.taper
        insert_h = p.y_insert - g.belt_z
        entry = g.width_at(insert_h + g.rod_diameter / 2.0) + 6.0
        stable = g.box_base + 2.0 * k * (g.z_cg + 3.0)
        gap_min = max(entry, stable)
        gap_max = g.width_at(g.box_height - 15.0)
        return {
            "taper": k,
            "taper_deg": math.degrees(math.atan(k)),
            "h_hang": g.h_hang,
            "z_cg": g.z_cg,
            "z_hang": g.belt_z + g.h_hang,
            "width_insert": g.width_at(insert_h),
            "gap_min": gap_min,
            "gap_min_entry": entry,
            "gap_min_stable": stable,
            "gap_max": gap_max,
            "gap": g.fork_gap,
            "box_pitch_required": g.box_height + 30.0,
        }

    def warnings(self) -> list[str]:
        """Мягкие предупреждения: конфигурация рабочая, но геометрия рискованная."""
        g, p, d = self.geometry, self.points, self.derived()
        out: list[str] = []
        if g.h_hang <= g.z_cg + 3.0:
            out.append(
                f"Пятно контакта {g.h_hang:.0f} мм ниже/на уровне ЦМ {g.z_cg:.0f} мм — "
                "коробка будет опрокидываться при переносе."
            )
        if g.h_hang >= g.box_height - 15.0:
            out.append("Пятно контакта слишком близко к верху коробки — мало материала для удержания.")
        if g.fork_gap < d["gap_min"]:
            out.append(
                f"Просвет {g.fork_gap:.0f} мм меньше нижней границы окна {d['gap_min']:.1f} мм: "
                "штыри будут цеплять коробку при вводе."
            )
        if g.fork_gap > d["gap_max"]:
            out.append(
                f"Просвет {g.fork_gap:.0f} мм больше верхней границы окна {d['gap_max']:.1f} мм: "
                "коробка не зацепится."
            )
        if p.y_lift < g.belt_z + g.h_hang + 5.0:
            out.append(
                f"y_lift={p.y_lift:.0f} мм ниже высоты зависания {g.belt_z + g.h_hang:.0f} мм — "
                "коробка не оторвётся от ленты."
            )
        if abs(p.y_place - g.h_hang) > 15.0:
            out.append(
                f"y_place={p.y_place:.0f} мм отличается от расчётной высоты зависания "
                f"{g.h_hang:.0f} мм: коробка либо не дойдёт до стола, либо вилка пережмёт."
            )
        if p.y_insert - g.belt_z > g.box_height / 3.0 + 10.0:
            out.append("Ввод выше одной трети коробки: штыри могут её заклинить ещё до подъёма.")
        return out


def _migrate_axes(raw: dict) -> dict:
    """Старые имена осей (Y — вдоль ленты, Z — вертикаль) → X/Y.

    Нужно, чтобы уже сохранённые params.yaml с прежней схемой продолжали
    открываться: X — поперёк конвейера, Y — вертикаль.
    """
    if not isinstance(raw, dict):
        return raw
    points = raw.get("points") or {}
    # новая схема уже с x_/y_ — ничего не трогаем
    if not ({"z_safe", "z_insert", "z_lift", "z_place", "z_release"} & set(points)):
        return raw
    pts_map = {
        "y_home": "x_home", "y_pick": "x_pick", "y_drop": "x_drop",
        "z_safe": "y_safe", "z_insert": "y_insert", "z_lift": "y_lift",
        "z_place": "y_place", "z_release": "y_release",
    }
    travel_map = {"y_min": "x_min", "y_max": "x_max", "z_min": "y_min", "z_max": "y_max"}
    speeds_map = {"y": "x", "z": "y", "z_slow": "y_slow"}

    def remap(block, mapping):
        if not isinstance(block, dict):
            return block
        tmp = {}
        for k, v in block.items():
            tmp[mapping.get(k, k)] = v
        return tmp

    out = dict(raw)
    out["points"] = remap(out.get("points"), pts_map)
    out["travel"] = remap(out.get("travel"), travel_map)
    out["speeds"] = remap(out.get("speeds"), speeds_map)
    return out


class ParamsStore:
    """Хранилище параметров в YAML с атомарной записью."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._params = Params()

    def load(self) -> Params:
        if self.path.exists():
            raw = _migrate_axes(yaml.safe_load(self.path.read_text(encoding="utf-8")) or {})
            self._params = Params.model_validate(raw)
        else:
            self._params = Params()
            self.save(self._params)
        return self._params

    def get(self) -> Params:
        return self._params

    def save(self, params: Params) -> Params:
        self._params = params
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(
            yaml.safe_dump(params.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        tmp.replace(self.path)
        return params

    def reset(self) -> Params:
        return self.save(Params())
