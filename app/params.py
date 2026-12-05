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

    y_home: float = Field(-10.0, description="Парковка по Y после хоуминга")
    y_pick: float = Field(0.0, description="Y захвата (центр ленты)")
    y_drop: float = Field(300.0, description="Y зоны выкладки на столе")
    z_safe: float = Field(560.0, description="Безопасная высота переноса")
    z_insert: float = Field(425.0, description="Высота штырей при вводе (лента + 25)")
    z_lift: float = Field(500.0, description="Высота штырей после подъёма")
    z_place: float = Field(80.0, description="Высота штырей, когда коробка встала на стол")
    z_release: float = Field(10.0, description="Высота штырей для освобождения у стола")


class Travel(BaseModel):
    """Программные пределы осей."""

    model_config = ConfigDict(extra="forbid")

    y_min: float = -20.0
    y_max: float = 360.0
    z_min: float = 0.0
    z_max: float = 600.0

    @model_validator(mode="after")
    def _check(self) -> Travel:
        if self.y_min >= self.y_max:
            raise ValueError("y_min должен быть меньше y_max")
        if self.z_min >= self.z_max:
            raise ValueError("z_min должен быть меньше z_max")
        return self


class Speeds(BaseModel):
    """Скорости перемещений, мм/с."""

    model_config = ConfigDict(extra="forbid")

    y: float = Field(150.0, gt=0.0)
    z: float = Field(100.0, gt=0.0)
    z_slow: float = Field(25.0, gt=0.0)
    belt: float = Field(200.0, gt=0.0, description="Скорость ленты для симулятора")


class Timings(BaseModel):
    """Тайминги и антидребезг, секунды."""

    model_config = ConfigDict(extra="forbid")

    belt_timeout: float = Field(30.0, gt=0.0, description="Ожидание коробки у края")
    sensor_settle: float = Field(0.15, ge=0.0, description="Пауза после срабатывания датчика")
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

        z_chain = [
            ("z_min", tr.z_min),
            ("z_release", p.z_release),
            ("z_place", p.z_place),
            ("z_insert", p.z_insert),
            ("z_lift", p.z_lift),
            ("z_safe", p.z_safe),
            ("z_max", tr.z_max),
        ]
        for (n1, v1), (n2, v2) in zip(z_chain, z_chain[1:]):
            if not v1 < v2:
                raise ValueError(f"нарушен порядок по Z: {n1}={v1} должно быть меньше {n2}={v2}")

        for name, value in (("y_pick", p.y_pick), ("y_drop", p.y_drop)):
            if not (tr.y_min <= value <= tr.y_max):
                raise ValueError(f"{name}={value} вне пределов [{tr.y_min}, {tr.y_max}]")
        if not (tr.y_min <= p.y_home <= tr.y_max):
            raise ValueError(f"y_home={p.y_home} вне пределов оси Y")
        if not s.z_slow <= s.z:
            raise ValueError("z_slow должен быть не больше z")
        if p.z_insert <= g.belt_z:
            raise ValueError("z_insert должен быть выше ленты (belt_z)")
        return self

    def derived(self) -> dict[str, Any]:
        """Расчётные величины: окно захвата, высота зависания, ЦМ."""
        g, p = self.geometry, self.points
        k = g.taper
        insert_h = p.z_insert - g.belt_z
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
        if p.z_lift < g.belt_z + g.h_hang + 5.0:
            out.append(
                f"z_lift={p.z_lift:.0f} мм ниже высоты зависания {g.belt_z + g.h_hang:.0f} мм — "
                "коробка не оторвётся от ленты."
            )
        if abs(p.z_place - g.h_hang) > 15.0:
            out.append(
                f"z_place={p.z_place:.0f} мм отличается от расчётной высоты зависания "
                f"{g.h_hang:.0f} мм: коробка либо не дойдёт до стола, либо вилка пережмёт."
            )
        if p.z_insert - g.belt_z > g.box_height / 3.0 + 10.0:
            out.append("Ввод выше одной трети коробки: штыри могут её заклинить ещё до подъёма.")
        return out


class ParamsStore:
    """Хранилище параметров в YAML с атомарной записью."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._params = Params()

    def load(self) -> Params:
        if self.path.exists():
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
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
