"""Пульт наладки: джог осей Klipper через Moonraker.

Отдельное мини-приложение для стенда (не основной HMI цикла):
кнопки X+/X−, шаг, скорость, фиктивное разрешение движения,
аварийный стоп и перезапуск прошивки.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import threading
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import yaml

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# Адрес Moonraker: по умолчанию локальный, но пульт можно запускать на другой
# машине (например, на Windows) и смотреть на Linux-стенд:
#   set JOG_MOON_URL=http://192.168.1.50:7125
MOON = os.environ.get("JOG_MOON_URL", "http://127.0.0.1:7125").rstrip("/")
BASE = Path(__file__).resolve().parent
PROJECT = BASE.parent
PRINTER_CFG = PROJECT / "config" / "printer.cfg"
CONFIG_YAML = PROJECT / "config" / "endstops.yaml"
ENDSTOPS_CFG = PROJECT / "config" / "endstops.cfg"
RESTART_LOG = PROJECT / "logs" / "restart.log"
JOG_YAML = PROJECT / "config" / "jog.yaml"
ACT_YAML = PROJECT / "config" / "actuators.yaml"
ACT_CFG = PROJECT / "config" / "actuators.cfg"
DRIVERS = ("bts7960", "vnh3asp30")
# пины слотов: pwm (STEP), dir/INA (DIR), en/INB (EN)
ACT_PINS = {
    "linear": {"prefix": "z", "pwm": "PB5", "dir": "PB4", "en": "PB6"},
    "conveyor": {"prefix": "conveyor", "pwm": "PD6", "dir": "PD5", "en": "PD7"},
}
AXIS_INDEX = {"x": 0, "y": 1, "z": 2}

app = FastAPI(title="Пульт наладки")


def moon(path: str, method: str = "GET", timeout: float = 10.0) -> dict:
    req = urllib.request.Request(MOON + path, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        try:
            detail = json.loads(body)["error"]["message"]
        except Exception:
            detail = body or f"HTTP {exc.code}"
        raise HTTPException(status_code=502, detail=detail)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Moonraker недоступен: {exc}")


def send_gcode(script: str, timeout: float = 120.0) -> dict:
    path = "/printer/gcode/script?script=" + urllib.parse.quote(script)
    return moon(path, "POST", timeout)


def _wait_ready(timeout: float = 25.0) -> str:
    """Ждать, пока Klipper станет ready; вернуть последнее состояние."""
    state = "offline"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            state = moon("/printer/info", timeout=5.0)["result"].get("state", "unknown")
        except HTTPException:
            state = "offline"
        if state == "ready":
            return state
        time.sleep(0.4)
    return state


def _friendly_gcode_error(exc: HTTPException) -> HTTPException:
    """«Must home axis first» -> подсказка про кнопку «Разрешить движение»."""
    detail = str(exc.detail or "")
    if "Must home" in detail or "must home" in detail.lower():
        return HTTPException(
            409,
            "Оси не хоумлены. Нажми «Разрешить движение» (стенд) "
            "или «Домой X/Y», затем повтори.",
        )
    return exc


def current_position() -> list[float]:
    res = moon("/printer/objects/query?toolhead=position")
    return res["result"]["status"]["toolhead"]["position"]


def _read_serial() -> str:
    try:
        for raw in PRINTER_CFG.read_text(errors="replace").splitlines():
            line = raw.strip()
            if line.startswith("serial:"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


def _tail(path: Path, count: int = 25) -> list[str]:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError as exc:
        return [f"<не прочитать {path}: {exc}>"]
    return lines[-count:]


def _recent_gcode(count: int = 30) -> list[dict]:
    try:
        res = moon(f"/server/gcode_store?count={count}")
        return res.get("result", {}).get("gcode_store", [])
    except HTTPException:
        return []


_last_es_time = 0.0
_es_cache: dict[str, str] = {}


def _buttons_state(names: list[str]) -> dict[str, str]:
    """Состояния нескольких [gcode_button] одним запросом."""
    if not names:
        return {}
    query = "&".join(f"gcode_macro%20{n}=state" for n in names)
    try:
        status = moon(f"/printer/objects/query?{query}", timeout=5.0)["result"]["status"]
    except (HTTPException, KeyError, TypeError):
        return {}
    out: dict[str, str] = {}
    for name in names:
        value = status.get(f"gcode_macro {name}", {}).get("state")
        out[name] = "—" if value is None else ("нажат" if value else "отпущен")
    return out


_endstop_cache: dict = {"states": {}, "t": 0.0}
# пока идёт FIRMWARE_RESTART, опрос концевиков запрещён: QUERY_ENDSTOPS в этот
# момент роняет klippy («Internal Error ... query_endstop -> NoneType.send»)
_klippy_restarting = threading.Event()


def _endstop_poller() -> None:
    """Фоновый опрос концевиков.

    Moonraker отвечает на QUERY_ENDSTOPS ~0.5 с (ждёт ответ в gcode_store),
    поэтому держим опрос в отдельном потоке, а API отдаёт последний снимок.
    """
    while True:
        if (
            _klippy_restarting.is_set()
            or _moving.is_set()
            or _scenario_running.is_set()
        ):
            time.sleep(0.2)
            continue
        try:
            info = moon("/printer/info", timeout=3.0)["result"]
            if info.get("state") != "ready":
                time.sleep(1.0)
                continue
            states = moon("/printer/query_endstops/status", timeout=5.0)["result"]
            if isinstance(states, dict) and states:
                _endstop_cache["states"] = {
                    str(k): ("TRIGGERED" if v in (True, 1, "TRIGGERED") else "open")
                    for k, v in states.items()
                }
                _endstop_cache["t"] = time.monotonic()
        except (HTTPException, TypeError):
            pass
        time.sleep(1.0)


def _own_port() -> int | None:
    """Порт, на котором запущен uvicorn (--port N), иначе None."""
    argv = sys.argv
    for i, arg in enumerate(argv):
        if arg == "--port" and i + 1 < len(argv):
            try:
                return int(argv[i + 1])
            except ValueError:
                return None
        if arg.startswith("--port="):
            try:
                return int(arg.split("=", 1)[1])
            except ValueError:
                return None
    return None


POLL_ENABLED = True


def _build_info() -> dict:
    """Какая версия кода запущена — чтобы не гадать, подхватился ли рестарт."""
    try:
        rev = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True, text=True, timeout=3,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        rev = ""
    try:
        mtime = int(Path(__file__).stat().st_mtime)
    except OSError:
        mtime = 0
    return {"rev": rev or "?", "app_mtime": mtime}


BUILD = _build_info()


@app.on_event("startup")
def _start_endstop_poller() -> None:
    """Фоновые опросы Moonraker — только у единственного пульта.

    Вторая копия (тестовая, отладка) не должна дёргать Klipper: иначе каждая
    gcode-команда начинает ждать очереди и движение идёт рывками.
    Отключается через JOG_NO_POLL=1 или автоматически, если нашлась другая копия
    (разрешить опрос можно JOG_ALLOW_MULTI=1).
    """
    global POLL_ENABLED
    # копия на «нештатном» порту (тесты, отладка) не должна опрашивать Klipper
    port = _own_port()
    if port and port != 8081 and os.environ.get("JOG_ALLOW_MULTI") != "1":
        POLL_ENABLED = False
        print(
            f"[jog] копия на порту {port} — опрос Moonraker отключён "
            "(штатный пульт: 8081, разрешить: JOG_ALLOW_MULTI=1)"
        )
        return
    if os.environ.get("JOG_NO_POLL") == "1":
        POLL_ENABLED = False
        print("[jog] опрос Moonraker отключён: JOG_NO_POLL=1")
        return
    threading.Thread(target=_endstop_poller, daemon=True).start()
    threading.Thread(target=_edge_watch, daemon=True).start()


# --- режим «движение до датчика» -------------------------------------------
_drive = {"actuator": 0, "conveyor": 0}  # 1 = вперёд, -1 = назад, 0 = стоп

# Прерывания перемещения нет: Klipper не умеет отменять уже поставленный ход,
# единственный способ — M112 (и перезапуск прошивки). Кусочное движение
# пробовали — давало остановки каретки, от него отказались (см. docs/Changelog).
_moving = threading.Event()


def _run_move(deltas, speed_mms: float) -> dict:
    """Перемещение кусками с окном очереди.

    deltas — [(буква оси, дельта), …] на весь ход.
    Куски короткие (прерывание), но в очередь держим «окно» из нескольких
    кусков: короткий провал Moonraker (опрос статуса ~250 мс) не останавливает
    каретку. «Прервать» срабатывает за время, равное окну.
    """
    total = math.hypot(*[abs(d) for _, d in deltas]) or 0.0
    pos = current_position()
    if total <= 1e-9:
        return {
            "result": "ok", "cancelled": False, "moved": 0.0, "total": 0.0,
            "position": {"x": pos[0], "y": pos[1], "z": pos[2]},
        }

    # один G1: Klipper ведёт ход без остановок
    speed = max(speed_mms, 0.05)
    words = []
    for ax, delta in deltas:
        idx = AXIS_INDEX[ax.lower()]
        words.append(f"{ax}{pos[idx] + delta:.3f}")
    script = "G90\nG1 " + " ".join(words) + f" F{speed * 60.0:.0f}"
    _moving.set()
    try:
        send_gcode(script, 120.0)
    except HTTPException as exc:
        raise _friendly_gcode_error(exc)
    finally:
        _moving.clear()
    pos2 = current_position()
    return {
        "result": "ok", "cancelled": False,
        "moved": round(total, 2), "total": round(total, 2),
        "position": {"x": pos2[0], "y": pos2[1], "z": pos2[2]},
    }


# Режим «до датчика» — у каждого привода свой датчик:
#   конвейер — z_minus (у края ленты), линейный — z_plus (в захвате)
EDGE_SENSORS = {"conveyor": "z_minus", "actuator": "z_plus"}
# Где читать состояние: z_plus — это концевик stepper_z (PB12), не gcode_button
EDGE_SENSOR_STEPPER: dict[str, str] = {}   # Z+ теперь gcode_button z_plus


def _edge_sensor_state(device: str) -> bool | None:
    """True/False — состояние датчика привода, None — нет ответа от Klipper."""
    try:
        if device in EDGE_SENSOR_STEPPER:
            st = moon("/printer/query_endstops/status", timeout=3.0)["result"]
            return st.get(EDGE_SENSOR_STEPPER[device]) in ("TRIGGERED", True, "triggered")
        macro = EDGE_SENSORS[device]
        st = moon(
            f"/printer/objects/query?gcode_macro%20{macro}=state", timeout=3.0
        )["result"]["status"]
        return bool(st.get(f"gcode_macro {macro}", {}).get("state"))
    except (HTTPException, KeyError, TypeError):
        return None
_edge = {
    dev: {"enabled": False, "blocked": False, "sensor": False, "dir": 0}
    for dev in EDGE_SENSORS
}


def _conveyor_scripts(speed: float, run: bool, direction: int = 1,
                      device: str = "conveyor") -> list[str]:
    """Скрипты пуска/стопа привода под текущий драйвер."""
    prefix = "conveyor" if device == "conveyor" else "z"
    driver = _load_actuators()["conveyor" if device == "conveyor" else "linear"]
    dir_macro = "BELT_DIR" if device == "conveyor" else "LINEAR_DIR"
    flag = f"SET_GCODE_VARIABLE MACRO={dir_macro} VARIABLE=dir VALUE={direction if run else 0}"
    if driver == "vnh3asp30":
        if run:
            return [
                flag,
                f"SET_PIN PIN={prefix}_dir VALUE={1 if direction > 0 else 0}",
                f"SET_PIN PIN={prefix}_inb VALUE={0 if direction > 0 else 1}",
                f"SET_PIN PIN={prefix}_pwm VALUE={speed:.3f}",
            ]
        return [
            flag,
            f"SET_PIN PIN={prefix}_dir VALUE=0",
            f"SET_PIN PIN={prefix}_inb VALUE=0",
            f"SET_PIN PIN={prefix}_pwm VALUE=0",
        ]
    if run:
        duty = speed if direction > 0 else 1.0 - speed
        return [
            flag,
            f"SET_PIN PIN={prefix}_en VALUE=1",
            f"SET_PIN PIN={prefix}_dir VALUE={0 if direction > 0 else 1}",
            f"SET_PIN PIN={prefix}_pwm VALUE={duty:.3f}",
        ]
    # Стоп BTS7960: сначала гасим EN, затем brake-уровни и включаем EN, иначе
    # при работающем ШИМ поднятый DIR даёт «пинок» назад (грабли №3).
    return [
        flag,
        f"SET_PIN PIN={prefix}_en VALUE=0",
        f"SET_PIN PIN={prefix}_dir VALUE=1",
        f"SET_PIN PIN={prefix}_pwm VALUE=1",
        f"SET_PIN PIN={prefix}_en VALUE=1",
    ]


def _edge_watch() -> None:
    """Опрос датчиков в режиме «до датчика» (для каждого привода свой).

    Конвейер стопит klippy по событию (press_gcode -> BELT_STOP), здесь —
    индикация и автопуск. Линейный привод стопит и пускает этот наблюдатель.
    """
    while True:
        active = [dev for dev, st in _edge.items() if st["enabled"]]
        if not active or _moving.is_set() or _scenario_running.is_set():
            time.sleep(0.2)
            continue
        for dev in active:
            sensor = _edge_sensor_state(dev)
            if sensor is None:
                continue
            st = _edge[dev]
            st["sensor"] = sensor
            # Стоп/блокировка — только при движении вперёд: назад привод
            # уходит от датчика и должен его освободить.
            if sensor and not st["blocked"] and st["dir"] > 0:
                st["blocked"] = True
                for script in _conveyor_scripts(0.0, run=False, device=dev):
                    try:
                        send_gcode(script, 3.0)
                    except HTTPException:
                        pass
            elif not sensor and st["blocked"]:
                st["blocked"] = False
                if st["dir"] > 0 and _load_edge_resume(dev) == "auto":
                    speeds = _load_speeds()
                    key = "conveyor" if dev == "conveyor" else "linear"
                    for script in _conveyor_scripts(speeds[key] / 100.0, run=True,
                                                    device=dev):
                        try:
                            send_gcode(script, 3.0)
                        except HTTPException:
                            pass
        time.sleep(0.25)


def _query_endstop_states() -> dict[str, str]:
    return dict(_endstop_cache["states"])


def _entries_from(states: dict[str, str], button_states: dict[str, str]) -> list[dict]:
    data = _load_yaml()
    entries: list[dict] = []
    for key, entry in data.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("stepper"):
            state = states.get(str(entry["stepper"]), "—")
            kind = "stepper"
        elif entry.get("button"):
            state = button_states.get(str(entry["button"]), "—")
            kind = "button"
        else:
            state, kind = "—", ""
        entries.append({
            "key": key,
            "label": entry.get("label", key),
            "note": entry.get("note", ""),
            "pin": entry.get("pin", ""),
            "state": state,
            "kind": kind,
        })
    return entries


def _endstop_entries() -> tuple[list[dict], str]:
    """Список входов + состояния (кнопки — одним запросом к Moonraker)."""
    data = _load_yaml()
    states = _query_endstop_states()
    buttons = [
        str(e["button"]) for e in data.values()
        if isinstance(e, dict) and e.get("button")
    ]
    button_states = _buttons_state(buttons)
    line = " ".join(f"{k}:{v}" for k, v in states.items())
    return _entries_from(states, button_states), line


def _parse_endstops(line: str) -> dict[str, str]:
    states: dict[str, str] = {}
    for part in line.split():
        name, sep, state = part.partition(":")
        if sep and name.startswith("stepper_"):
            states[name] = state
    return states


def _query_endstops(ttl: float = 0.5) -> dict[str, str]:
    """Состояния stepper_x/y/z, не чаще раза в ttl."""
    global _last_es_time, _es_cache
    now = time.monotonic()
    if _es_cache and now - _last_es_time < ttl:
        return _es_cache
    _last_es_time = now
    states = _parse_endstops(_read_endstops_line())
    _es_cache = {
        "x_min": states.get("stepper_x", "—"),
        "y_min": states.get("stepper_y", "—"),
        "z_max": states.get("stepper_z", "—"),
    }
    return _es_cache


def _button_state(name: str) -> str:
    """Состояние [gcode_button name] через переменную макроса."""
    try:
        res = moon(
            f"/printer/objects/query?gcode_macro%20{name}=state"
        )["result"]["status"]
        macro = res.get(f"gcode_macro {name}", {})
        if "state" in macro:
            return "нажат" if macro["state"] else "отпущен"
    except HTTPException:
        pass
    return "—"


def _x_plus_state() -> str:
    return _button_state("x_plus")


@app.get("/api/endstops")
def read_endstops() -> dict:
    entries, line = _endstop_entries()
    return {"ok": bool(line), "raw": line or "нет ответа Klipper", "entries": entries}


def _load_yaml() -> dict:
    try:
        data = yaml.safe_load(CONFIG_YAML.read_text())
    except OSError as exc:
        raise HTTPException(500, f"нет {CONFIG_YAML}: {exc}")
    except yaml.YAMLError as exc:
        raise HTTPException(400, f"YAML: {exc}")
    if not isinstance(data, dict):
        raise HTTPException(400, "endstops.yaml: ожидается словарь")
    return data


def _validate_endstops(data: dict) -> None:
    for key, entry in data.items():
        if key in ("x_max", "y_max"):
            try:
                value = float(entry)
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key}: нужно число")
            if not (0 < value <= 1000):
                raise HTTPException(400, f"{key}: должно быть 0 < {key} <= 1000")
            continue
        if not isinstance(entry, dict):
            raise HTTPException(400, f"{key}: ожидается словарь")
        pin = str(entry.get("pin", "")).strip()
        if not re.fullmatch(r"[A-Z][A-Z0-9]*", pin):
            raise HTTPException(400, f"{key}: неверный pin {pin!r}")
        if not isinstance(entry.get("active_high", True), bool):
            raise HTTPException(400, f"{key}: active_high должен быть true/false")
        if "stepper" in entry and not re.fullmatch(r"stepper_[a-z]+", str(entry["stepper"])):
            raise HTTPException(400, f"{key}: неверный stepper")
        if "button" in entry and not re.fullmatch(r"[a-z_]+", str(entry["button"])):
            raise HTTPException(400, f"{key}: неверный button")


def _pin_expr(entry: dict) -> str:
    pin = str(entry["pin"]).strip()
    if entry.get("active_high", True):
        return pin
    return ("^!" if entry.get("pullup", True) else "!") + pin


def _polarity_mode(entry: dict) -> str:
    if entry.get("active_high", True):
        return "high"
    return "low_pullup" if entry.get("pullup", True) else "low"


def _set_max(text: str, key: str, value: float) -> str:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(rf"^{re.escape(key)}:\s*", line):
            lines[i] = f"{key}: {value:g}"
            return "\n".join(lines) + "\n"
    insert = len(lines)
    for i, line in enumerate(lines):
        if re.match(r"^[A-Za-z0-9_]+:\s*$", line):
            insert = i
            break
    lines.insert(insert, f"{key}: {value:g}")
    return "\n".join(lines) + "\n"


def _set_polarity_entry(text: str, key: str, mode: str) -> str:
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.fullmatch(rf"{re.escape(key)}:\s*", line):
            start = i
            break
    if start is None:
        raise HTTPException(400, f"в YAML нет записи {key}")
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if re.match(r"^[A-Za-z0-9_]+:\s*$", lines[j]):
            end = j
            break
    block = lines[start:end]
    indent = "  "
    for line in block[1:]:
        m = re.match(r"^(\s+)\S", line)
        if m:
            indent = m.group(1)
            break
    active = "true" if mode == "high" else "false"
    block = [line for line in block if not re.match(r"^\s*pullup:\s*", line)]
    replaced = False
    for k, line in enumerate(block):
        if re.match(r"^\s*active_high:\s*", line):
            block[k] = f"{indent}active_high: {active}"
            replaced = True
            break
    if not replaced:
        block.insert(1, f"{indent}active_high: {active}")
    if mode != "high":
        pull = "true" if mode == "low_pullup" else "false"
        for k, line in enumerate(block):
            if re.match(r"^\s*active_high:", line):
                block.insert(k + 1, f"{indent}pullup: {pull}")
                break
    return "\n".join(lines[:start] + block + lines[end:]) + "\n"


def _load_actuators() -> dict:
    """Драйвер для каждого привода; неизвестное значение -> bts7960."""
    try:
        raw = yaml.safe_load(ACT_YAML.read_text()) or {}
    except (FileNotFoundError, yaml.YAMLError):
        raw = {}
    out = {}
    for device in ACT_PINS:
        val = str(raw.get(device, "bts7960")).strip()
        out[device] = val if val in DRIVERS else "bts7960"
    return out


def _load_speeds() -> dict:
    """Скорости по умолчанию, % (0..100); по умолчанию 60 %."""
    try:
        raw = yaml.safe_load(ACT_YAML.read_text()) or {}
    except (FileNotFoundError, yaml.YAMLError):
        raw = {}
    out = {}
    for device, key in (("linear", "speed_linear"), ("conveyor", "speed_conveyor")):
        try:
            val = int(raw.get(key, 60))
        except (TypeError, ValueError):
            val = 60
        out[device] = min(100, max(0, val))
    return out


def _load_edge_resume(device: str = "conveyor") -> str:
    """Что делать после освобождения датчика: auto (ехать) или manual (ждать)."""
    try:
        raw = yaml.safe_load(ACT_YAML.read_text()) or {}
    except (FileNotFoundError, yaml.YAMLError):
        raw = {}
    key = "edge_resume" if device == "conveyor" else "edge_resume_linear"
    value = str(raw.get(key, raw.get("edge_resume", "auto"))).strip().lower()
    return value if value in ("auto", "manual") else "auto"


def _write_actuators(drivers: dict, speeds: dict,
                     edge_resume: dict | None = None) -> None:
    text = (
        "# Драйверы приводов стенда.\n"
        "#\n"
        "#   bts7960    — R_PWM / L_PWM / R_EN+L_EN  (z_pwm, z_dir, z_en)\n"
        "#   vnh3asp30  — PWM / INA / INB            (z_pwm, z_dir, z_inb)\n"
        "#\n"
        "# speed_* — скорость по умолчанию, % (подставляется в пульте).\n"
        "#\n"
        "# edge_resume — поведение в режиме «до датчика вперёд» после того,\n"
        "# как датчик освободился: auto = ехать дальше, manual = ждать команды.\n"
        "#\n"
        "# Меняется в пульте: «Конфиг» → «Драйверы приводов» и «Конвейер: до датчика».\n"
        f"linear: {drivers['linear']}\n"
        f"conveyor: {drivers['conveyor']}\n"
        f"speed_linear: {speeds['linear']}\n"
        f"speed_conveyor: {speeds['conveyor']}\n"
        f"edge_resume: {(edge_resume or {}).get('conveyor', 'auto')}\n"
        f"edge_resume_linear: {(edge_resume or {}).get('actuator', 'auto')}\n"
    )
    if ACT_YAML.exists():
        shutil.copy2(ACT_YAML, ACT_YAML.with_name(ACT_YAML.name + ".bak"))
    ACT_YAML.write_text(text)


def _gen_actuators_cfg(cfg: dict) -> str:
    out = ["# Сгенерировано из config/actuators.yaml — правь YAML в пульте.", ""]
    for device, pins in ACT_PINS.items():
        driver = cfg.get(device, "bts7960")
        prefix = pins["prefix"]
        out += [
            f"# --- {device}: {driver} ---",
            f"[output_pin {prefix}_pwm]",
            f"pin: {pins['pwm']}",
            "pwm: True",
            "value: 0",
            "cycle_time: 0.0001       # ~10 кГц",
            "",
            f"[output_pin {prefix}_dir]",
            f"pin: {pins['dir']}",
            "value: 0",
            "",
        ]
        if driver == "vnh3asp30":
            out += [
                f"[output_pin {prefix}_inb]",
                f"pin: {pins['en']}",
                "value: 0",
                "",
            ]
        else:
            out += [
                f"[output_pin {prefix}_en]",
                f"pin: {pins['en']}",
                "value: 0",
                "",
            ]
    # макрос быстрого стопа ленты — вызывается из gcode_button датчика
    conveyor_driver = cfg.get("conveyor", "bts7960")
    if conveyor_driver == "vnh3asp30":
        belt_stop = [
            "SET_PIN PIN=conveyor_dir VALUE=0",
            "SET_PIN PIN=conveyor_inb VALUE=0",
            "SET_PIN PIN=conveyor_pwm VALUE=0",
        ]
    else:
        belt_stop = [
            "SET_PIN PIN=conveyor_dir VALUE=1",
            "SET_PIN PIN=conveyor_pwm VALUE=1",
            "SET_PIN PIN=conveyor_en VALUE=0",
        ]
    linear_driver = cfg.get("linear", "bts7960")
    if linear_driver == "bts7960":
        lin_stop = [
            "SET_PIN PIN=z_dir VALUE=1",
            "SET_PIN PIN=z_pwm VALUE=1",
            "SET_PIN PIN=z_en VALUE=0",
        ]
    else:
        lin_stop = [
            "SET_PIN PIN=z_dir VALUE=0",
            "SET_PIN PIN=z_inb VALUE=0",
            "SET_PIN PIN=z_pwm VALUE=0",
        ]
    out += [
        "[gcode_macro LINEAR_DIR]",
        "description: Направление линейного привода (1 вперёд, -1 назад, 0 стоп)",
        "variable_dir: 0",
        "gcode:",
        "",
    ]
    out += ["[gcode_macro LINEAR_STOP]", "description: Стоп линейного привода"]
    out += ["gcode:"] + [f"  {line}" for line in lin_stop] + [""]

    out += [
        "[gcode_macro BELT_DIR]",
        "description: Направление ленты (1 вперёд, -1 назад, 0 стоп)",
        "variable_dir: 0",
        "gcode:",
        "",
    ]
    out += ["[gcode_macro BELT_STOP]", "description: Мгновенный стоп конвейера"]
    out += ["gcode:"] + [f"  {line}" for line in belt_stop] + [""]

    return "\n".join(out).rstrip() + "\n"


def _gen_endstops_cfg(data: dict) -> str:
    rows = []
    for key, entry in data.items():
        if not isinstance(entry, dict):
            continue
        kind = "stepper" if entry.get("stepper") else "button"
        target = entry.get("stepper") or entry.get("button") or ""
        note = str(entry.get("note", "")).strip()
        tail = f"  # {note}" if note else ""
        rows.append(
            f"#   {str(entry.get('label', key)):<4} {str(entry.get('pin', '?')):<6} {kind}: {target}{tail}"
        )
    out = [
        "# Сгенерировано из config/endstops.yaml — правь YAML в пульте.",
        "#",
        "# Входы:",
        *rows,
        "#",
        "# active_high: true  -> пин без ^ и !",
        "# active_high: false -> ^! (pull-up) или ! при pullup: false",
        "",
    ]
    # каждый вход с button: -> [gcode_macro] + [gcode_button], состояние
    # читается как gcode_macro <name>.state (X+, Z− и т.п.)
    for entry in data.values():
        if not isinstance(entry, dict) or not entry.get("button"):
            continue
        name = str(entry["button"])
        press = str(entry.get("press_gcode") or "").strip()
        release = str(entry.get("release_gcode") or "").strip()
        press_lines = press.splitlines() or [
            f"SET_GCODE_VARIABLE MACRO={name} VARIABLE=state VALUE=1"
        ]
        release_lines = release.splitlines() or [
            f"SET_GCODE_VARIABLE MACRO={name} VARIABLE=state VALUE=0"
        ]
        out += [f"[gcode_macro {name}]", "variable_state: 0", "gcode:", ""]
        out += [f"[gcode_button {name}]", f"pin: {_pin_expr(entry)}"]
        if entry.get("debounce_delay") is not None:
            out.append(f"debounce_delay: {entry['debounce_delay']}")
        if len(press_lines) == 1:
            out.append(f"press_gcode: {press_lines[0]}")
        else:
            out.append("press_gcode:")
            out += [f"  {ln}" for ln in press_lines]
        if len(release_lines) == 1:
            out.append(f"release_gcode: {release_lines[0]}")
        else:
            out.append("release_gcode:")
            out += [f"  {ln}" for ln in release_lines]
        out.append("")
        continue
    return "\n".join(out)


def _apply_printer_cfg(data: dict) -> list[str]:
    by_stepper = {
        str(e["stepper"]): e
        for e in data.values()
        if isinstance(e, dict) and e.get("stepper")
    }
    x_max = data.get("x_max")
    y_max = data.get("y_max")
    lines = PRINTER_CFG.read_text().splitlines()
    section = ""
    changes: list[str] = []
    for i, line in enumerate(lines):
        m = re.match(r"^\s*\[([^\]]+)\]\s*$", line)
        if m:
            section = m.group(1).strip()
            continue
        if section in by_stepper:
            m2 = re.match(r"^(\s*endstop_pin:\s*)(\S+)(.*)$", line)
            if m2:
                expr = _pin_expr(by_stepper[section])
                new = f"{m2.group(1)}{expr}{m2.group(3)}"
                if new != line:
                    lines[i] = new
                    changes.append(f"{section}: {m2.group(2)} -> {expr}")
        if section in ("stepper_x", "stepper_y"):
            limit = x_max if section == "stepper_x" else y_max
            if limit is not None:
                m3 = re.match(r"^(\s*position_max:\s*)(\S+)(.*)$", line)
                if m3:
                    new = f"{m3.group(1)}{float(limit):g}{m3.group(3)}"
                    if new != line:
                        lines[i] = new
                        changes.append(f"{section}: position_max {m3.group(2)} -> {float(limit):g}")
    if changes:
        shutil.copy2(PRINTER_CFG, PRINTER_CFG.with_name(PRINTER_CFG.name + ".bak"))
        PRINTER_CFG.write_text("\n".join(lines) + "\n")
    return changes


class JogSettingsRequest(BaseModel):
    move_x: float
    move_y: float
    speed_x: float = 20.0
    speed_y: float = 10.0


class ScenarioStep(BaseModel):
    cmd: str
    value: float | None = None
    value2: float | None = None
    dir: str | None = None
    flag: str | None = None
    mode: str | None = None
    device: str | None = None
    ms: float | None = None
    text: str | None = None
    note: str | None = None


class ScenarioRequest(BaseModel):
    steps: list[ScenarioStep]


class CalibrationRequest(BaseModel):
    axis: str = Field("x", pattern="^[xy]$")
    commanded: float = Field(20.0, gt=0.0)
    measured: float = Field(20.0, gt=0.0)


class ScenarioDefaultRequest(BaseModel):
    default: str = Field("", max_length=40)


class ScenarioSlotRequest(BaseModel):
    slot: str = Field("1", min_length=1, max_length=40)
    title: str | None = None
    steps: list[ScenarioStep] | None = None
    save: bool = True   # false — только показать, не трогая current.yaml


class EdgeModeRequest(BaseModel):
    enabled: bool
    device: str = Field("conveyor", pattern="^(conveyor|actuator)$")


class ActuatorRequest(BaseModel):
    device: str = Field("actuator", pattern="^(actuator|conveyor)$")
    action: str = Field("stop", pattern="^(forward|back|stop)$")
    speed: float = Field(0.0, ge=0.0, le=1.0)


class ActuatorsRequest(BaseModel):
    linear: str | None = Field(None, pattern="^(bts7960|vnh3asp30)$")
    conveyor: str | None = Field(None, pattern="^(bts7960|vnh3asp30)$")
    speed_linear: int | None = Field(None, ge=0, le=100)
    speed_conveyor: int | None = Field(None, ge=0, le=100)
    edge_resume: str | None = Field(None, pattern="^(auto|manual)$")
    edge_resume_linear: str | None = Field(None, pattern="^(auto|manual)$")


class EnRequest(BaseModel):
    device: str = Field("actuator", pattern="^(actuator|conveyor)$")
    enabled: bool


class MoveXYRequest(BaseModel):
    dx: float
    dy: float
    speed: float = 5.0


class HomeRequest(BaseModel):
    axis: str = Field("x", pattern="^[xyz]{1,3}$")


class JogRequest(BaseModel):
    axis: str = Field("x", pattern="^[xyz]$")
    distance: float = Field(..., gt=-1000, lt=1000)  # знаковый шаг, мм
    speed: float = Field(5.0, gt=0, le=80)  # мм/с


class EnableRequest(BaseModel):
    # None → середина рабочего хода (см. /api/enable): 100/100 уводило каретку
    # в механический упор, если реальный ход меньше конфигурационного
    x: float | None = None
    y: float | None = None
    z: float | None = None


class GcodeRequest(BaseModel):
    script: str = Field(..., min_length=1, max_length=2000)


class HoldRequest(BaseModel):
    enabled: bool


class ConfigRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=100000)


class PolarityRequest(BaseModel):
    polarity: dict[str, str]
    x_max: float | None = None
    y_max: float | None = None


_limits_cache: dict = {"t": 0.0, "v": {}}


def _axis_limits(ttl: float = 30.0) -> dict:
    """position_min/max для X и Y. Конфиг меняется редко — кеш на 30 с."""
    if _limits_cache["v"] and time.monotonic() - _limits_cache["t"] < ttl:
        return _limits_cache["v"]
    try:
        settings = moon(
            "/printer/objects/query?configfile=settings", timeout=5.0
        )["result"]["status"]["configfile"]["settings"]
    except (HTTPException, KeyError, TypeError):
        return _limits_cache["v"] or {}
    out = {}
    for section, axis in (("stepper_x", "x"), ("stepper_y", "y")):
        cfg = settings.get(section) or {}
        lo, hi = cfg.get("position_min"), cfg.get("position_max")
        if lo is not None and hi is not None:
            out[axis] = [float(lo), float(hi)]
    _limits_cache["t"] = time.monotonic()
    _limits_cache["v"] = out
    return out


_status_cache: dict = {"t": 0.0, "data": None}


@app.get("/api/status")
def status() -> dict:
    # во время движения не грузим Moonraker: опрос статуса идёт раз в 0.8 с и
    # каждый запрос может занять ~250 мс — этого хватает, чтобы каретка встала
    cached = _status_cache
    busy = _moving.is_set() or _scenario_running.is_set()
    if busy and cached["data"] and time.monotonic() - cached["t"] < 5.0:
        return cached["data"]
    try:
        info = moon("/printer/info")["result"]
        data = _load_yaml()
        button_names = [
            str(e["button"]) for e in data.values()
            if isinstance(e, dict) and e.get("button")
        ]
        query_url = (
            "/printer/objects/query?toolhead=position,homed_axes"
            "&motion_report=live_velocity"
            "&stepper_enable=steppers"
            + "".join(f"&gcode_macro%20{n}=state" for n in button_names)
        )
        query = moon(query_url)["result"]["status"]
        pos = query["toolhead"]["position"]
        steppers = query.get("stepper_enable", {}).get("steppers", {})
        hold = any(steppers.values()) if steppers else True
        button_states = {}
        for name in button_names:
            value = query.get(f"gcode_macro {name}", {}).get("state")
            button_states[name] = "—" if value is None else ("нажат" if value else "отпущен")
        entries = _entries_from(_query_endstop_states(), button_states)
        by_key = {e["key"]: e["state"] for e in entries}
        # лампы «до датчика» обновляются и без режима (из общего опроса)
        def _sensor_on(state):
            return state in ("TRIGGERED", "нажат")

        for dev, macro in EDGE_SENSORS.items():
            _edge[dev]["sensor"] = _sensor_on(by_key.get(macro))
        endstops = {
            "x_min": by_key.get("x_minus", "—"),
            "x_plus": by_key.get("x_plus", "—"),
            "y_min": by_key.get("y_minus", "—"),
            "z_min": by_key.get("z_minus", "—"),
        }
        return {
            "state": info.get("state", "unknown"),
            "message": info.get("state_message", ""),
            "position": {"x": pos[0], "y": pos[1], "z": pos[2]},
            "homed": query["toolhead"].get("homed_axes", ""),
            "velocity": query.get("motion_report", {}).get("live_velocity", 0.0),
            "hold": hold,
            "endstops": endstops,
            "endstop_list": entries,
            "limits": _axis_limits(),
            "drivers": _load_actuators(),
            "edge": {
                dev: {
                    "enabled": st["enabled"],
                    "blocked": st["blocked"],
                    "sensor": st["sensor"],
                    "resume": _load_edge_resume(dev),
                }
                for dev, st in _edge.items()
            },
            "drive": dict(_drive),
            "scenario": dict(_scenario),
            "build": BUILD,
        }
        _status_cache["data"] = payload
        _status_cache["t"] = time.monotonic()
        return payload
    except HTTPException as exc:
        return {
            "state": "offline",
            "message": str(exc.detail),
            "position": {"x": 0.0, "y": 0.0, "z": 0.0},
            "homed": "",
            "velocity": 0.0,
            "hold": True,
            "endstops": {"x_min": "—", "x_plus": "—"},
            "endstop_list": [],
            "limits": {},
            "drivers": _load_actuators(),
            "edge": {
                dev: {
                    "enabled": st["enabled"],
                    "blocked": st["blocked"],
                    "sensor": st["sensor"],
                    "resume": _load_edge_resume(dev),
                }
                for dev, st in _edge.items()
            },
            "drive": dict(_drive),
            "scenario": dict(_scenario),
            "build": BUILD,
        }


@app.get("/api/timing")
def timing() -> dict:
    """Замеры «горячих» чтений, мс — для диагностики задержек."""
    out = {}
    t0 = time.perf_counter()
    try:
        moon("/printer/info")
    except HTTPException:
        pass
    out["info"] = round((time.perf_counter() - t0) * 1000, 1)

    t0 = time.perf_counter()
    try:
        moon("/printer/objects/query?toolhead=position&motion_report=live_velocity&stepper_enable=steppers")
    except HTTPException:
        pass
    out["objects"] = round((time.perf_counter() - t0) * 1000, 1)

    out["endstops_age_ms"] = round((time.monotonic() - _endstop_cache["t"]) * 1000, 1) if _endstop_cache["t"] else -1

    t0 = time.perf_counter()
    _buttons_state(["x_plus", "y_plus", "z_minus"])
    out["buttons"] = round((time.perf_counter() - t0) * 1000, 1)

    t0 = time.perf_counter()
    _axis_limits(ttl=0.0)
    out["limits"] = round((time.perf_counter() - t0) * 1000, 1)

    t0 = time.perf_counter()
    _endstop_entries()
    out["entries"] = round((time.perf_counter() - t0) * 1000, 1)

    t0 = time.perf_counter()
    status()
    out["status_total"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


@app.get("/api/diagnostics")
def diagnostics() -> dict:
    lines: list[str] = []
    add = lines.append

    add("=== ДИАГНОСТИКА ПУЛЬТА ===")
    add(f"время: {datetime.now().isoformat(timespec='seconds')}")
    add(f"проект: {PROJECT}")
    add("")

    serial = _read_serial()
    add("== MCU ==")
    add(f"serial (config): {serial or '—'}")
    add(f"устройство: {'есть' if serial and Path(serial).exists() else 'НЕТ'}")
    add("")

    info: dict = {}
    try:
        info = moon("/printer/info")["result"]
        add("== Klipper ==")
        add(f"state: {info.get('state')}")
        add(f"message: {(info.get('state_message') or '').strip()}")
        add(f"version: {info.get('software_version')}  host: {info.get('hostname')}")
    except HTTPException as exc:
        add("== Klipper ==")
        add(f"нет связи: {exc.detail}")
    add("")

    try:
        status = moon(
            "/printer/objects/query?toolhead=position,homed_axes"
            "&motion_report=live_velocity&stepper_enable=steppers&mcu=mcu_version"
        )["result"]["status"]
        th = status.get("toolhead", {})
        pos = th.get("position", [0.0, 0.0, 0.0, 0.0])
        add("== Позиция ==")
        add(f"X={pos[0]:.3f}  Y={pos[1]:.3f}  Z={pos[2]:.3f}  homed={th.get('homed_axes') or '—'}")
        add(f"velocity={status.get('motion_report', {}).get('live_velocity', 0.0):.2f} мм/с")
        add("")
        add("== Удержание ==")
        steppers = status.get("stepper_enable", {}).get("steppers", {})
        if steppers:
            for name, enabled in steppers.items():
                add(f"{name}: {'вкл' if enabled else 'выкл'}")
        else:
            add("нет данных")
        add("")
        add("== MCU ==")
        add(f"mcu_version: {status.get('mcu', {}).get('mcu_version') or '—'}")
    except HTTPException as exc:
        add(f"== Объекты ==\nнет: {exc.detail}")
    add("")

    add("== Концевики ==")
    try:
        send_gcode("QUERY_ENDSTOPS", 5.0)
        line = "—"
        for entry in reversed(_recent_gcode(20)):
            msg = entry.get("message", "")
            if "stepper_x:" in msg:
                line = msg
                break
        add(line)
    except HTTPException as exc:
        add(f"нет: {exc.detail}")
    add("")

    try:
        moon_info = moon("/server/info")["result"]
        add("== Moonraker ==")
        add(
            f"klippy_connected={moon_info.get('klippy_connected')}  "
            f"state={moon_info.get('klippy_state')}"
        )
        for warning in (moon_info.get("warnings") or [])[:3]:
            add(f"warning: {warning}")
        missing = moon_info.get("missing_klippy_requirements") or []
        if missing:
            add(f"missing_klippy_requirements: {', '.join(missing)}")
    except HTTPException as exc:
        add("== Moonraker ==")
        add(f"нет связи: {exc.detail}")
    add("")

    add("== Последние команды/ошибки ==")
    for entry in _recent_gcode(25)[-12:]:
        add(f"[{entry.get('type', '?')}] {entry.get('message', '')}")
    add("")

    add("== klippy.log (хвост) ==")
    log_file = info.get("log_file") or ""
    log_path = PROJECT / "logs" / "klippy.log"
    if log_file:
        log_path = Path(log_file)
        if not log_path.is_absolute():
            log_path = PROJECT / log_path
    for line in _tail(log_path):
        add(line)

    return {"result": "ok", "text": "\n".join(lines)}


@app.post("/api/find_xplus")
def find_xplus() -> dict:
    info = moon("/printer/info")["result"]
    if info.get("state") != "ready":
        raise HTTPException(
            409, info.get("state_message") or f"Klipper: {info.get('state')}"
        )
    send_gcode("G28 X", 90.0)
    step = 2.0
    pos = 0.0
    while pos < 200.0:
        pos = min(200.0, pos + step)
        send_gcode(f"G1 X{pos:.3f} F1800", 15.0)
        if _button_state("x_plus") == "нажат":
            cur = current_position()
            return {"result": "ok", "found": True, "position": cur[0], "x_plus": pos}
    cur = current_position()
    return {"result": "ok", "found": False, "position": cur[0], "x_plus": pos}


@app.post("/api/home")
def home(req: HomeRequest) -> dict:
    info = moon("/printer/info")["result"]
    if info.get("state") != "ready":
        raise HTTPException(
            409, info.get("state_message") or f"Klipper: {info.get('state')}"
        )
    script = "G28 " + " ".join(req.axis.upper())
    send_gcode(script, 90.0)
    pos = current_position()
    return {
        "result": "ok",
        "script": script,
        "position": {"x": pos[0], "y": pos[1], "z": pos[2]},
    }


@app.post("/api/jog")
def jog(req: JogRequest) -> dict:
    info = moon("/printer/info")["result"]
    if info.get("state") != "ready":
        raise HTTPException(
            status_code=409,
            detail=info.get("state_message") or f"Klipper: {info.get('state')}",
        )
    axis = req.axis.upper()
    try:
        return _run_move([(axis, req.distance)], max(0.1, req.speed))
    except HTTPException as exc:
        raise _friendly_gcode_error(exc)


@app.post("/api/actuator")
def actuator(req: ActuatorRequest) -> dict:
    info = moon("/printer/info")["result"]
    if info.get("state") != "ready":
        raise HTTPException(
            409, info.get("state_message") or f"Klipper: {info.get('state')}"
        )
    speed = float(req.speed)
    prefix = "conveyor" if req.device == "conveyor" else "z"
    device = "conveyor" if req.device == "conveyor" else "linear"

    edge_dev = "conveyor" if req.device == "conveyor" else "actuator"
    edge_st = _edge[edge_dev]

    # В режиме «до датчика» нельзя пускать привод, если датчик уже сработал:
    # klippy реагирует только по фронту, и старт «сквозь» датчик увёл бы
    # коробку (или вилку) дальше, чем нужно.
    if req.action == "forward" and speed > 0.0 and edge_st["enabled"]:
        sensor_on = bool(_edge_sensor_state(edge_dev))
        edge_st["sensor"] = sensor_on
        if sensor_on:
            edge_st["blocked"] = True
            raise HTTPException(
                409,
                "Датчик уже сработал — привод не пущен. "
                "Освободи датчик или выключи «До датчика».",
            )
    driver = _load_actuators()[device]
    is_stop = req.action == "stop" or speed <= 0.0
    scripts: list[str] = []

    if driver == "vnh3asp30":
        # VNH3ASP30: INA/INB задают направление, PWM — скорость.
        # 10 = вперёд, 01 = назад, 00 = brake к GND, PWM=0 — стоп.
        if is_stop:
            scripts = [
                f"SET_PIN PIN={prefix}_dir VALUE=0",
                f"SET_PIN PIN={prefix}_inb VALUE=0",
                f"SET_PIN PIN={prefix}_pwm VALUE=0",
            ]
        else:
            forward = req.action == "forward"
            scripts = [
                f"SET_PIN PIN={prefix}_dir VALUE={1 if forward else 0}",
                f"SET_PIN PIN={prefix}_inb VALUE={0 if forward else 1}",
                f"SET_PIN PIN={prefix}_pwm VALUE={speed:.3f}",
            ]
    else:
        if not is_stop:
            # BTS7960: включаем мост
            en_on = f"SET_PIN PIN={prefix}_en VALUE=1"
            send_gcode(en_on, 20.0)
            scripts.append(en_on)
        if is_stop:
            # brake: обе половины моста в 1. Но если сначала поднять DIR при
            # работающем ШИМ, на время между двумя SET_PIN мост оказывается в
            # «реверсе» — привод дёргается назад. Поэтому сначала гасим EN
            # (мост выключен), выставляем brake-уровни и снова включаем EN.
            scripts += [
                f"SET_PIN PIN={prefix}_en VALUE=0",
                f"SET_PIN PIN={prefix}_dir VALUE=1",
                f"SET_PIN PIN={prefix}_pwm VALUE=1",
                f"SET_PIN PIN={prefix}_en VALUE=1",
            ]
        elif req.action == "forward":
            scripts += [
                f"SET_PIN PIN={prefix}_dir VALUE=0",
                f"SET_PIN PIN={prefix}_pwm VALUE={speed:.3f}",
            ]
        else:
            # Назад: L_PWM (DIR) держим в 1, а R_PWM (STEP) — ШИМ.
            # У BTS7960 «оба входа в 1» = тормоз, поэтому едет только та часть
            # периода, где R_PWM = 0, то есть скважность нужно инвертировать:
            # duty = 1 - speed  ->  среднее напряжение = speed.
            scripts += [
                f"SET_PIN PIN={prefix}_dir VALUE=1",
                f"SET_PIN PIN={prefix}_pwm VALUE={1.0 - speed:.3f}",
            ]

    drive_dir = 0 if is_stop else (1 if req.action == "forward" else -1)
    _drive[req.device] = drive_dir

    dir_macro = "BELT_DIR" if req.device == "conveyor" else "LINEAR_DIR"
    scripts.insert(
        0, f"SET_GCODE_VARIABLE MACRO={dir_macro} VARIABLE=dir VALUE={drive_dir}"
    )

    for script in scripts:
        send_gcode(script, 20.0)

    if is_stop:
        edge_st["dir"] = 0
        edge_st["blocked"] = False
    elif req.action == "forward":
        edge_st["dir"] = 1
    else:
        edge_st["dir"] = -1

    if is_stop and driver != "vnh3asp30":
        # после торможения снимаем EN: мост полностью выключается
        time.sleep(0.3)
        en_off = f"SET_PIN PIN={prefix}_en VALUE=0"
        send_gcode(en_off, 20.0)
        scripts.append(en_off)

    return {
        "result": "ok",
        "device": req.device,
        "driver": driver,
        "action": req.action,
        "speed": 0.0 if is_stop else speed,
        "scripts": scripts,
    }


@app.post("/api/edge")
def set_edge(req: EdgeModeRequest) -> dict:
    """Переключатель режима: движение запускают «Вперёд»/«Назад»."""
    device = req.device if req.device in _edge else "conveyor"
    st = _edge[device]
    st["enabled"] = bool(req.enabled)
    if not req.enabled:
        st["blocked"] = False
    return {
        "result": "ok",
        "device": device,
        "enabled": st["enabled"],
        "note": "режим не запускает привод — используй «Вперёд»/«Назад»",
    }


@app.post("/api/conveyor/edge")
def conveyor_edge(req: EdgeModeRequest) -> dict:
    """Совместимость: то же для конвейера."""
    req.device = "conveyor"
    return set_edge(req)


@app.post("/api/en")
def set_en(req: EnRequest) -> dict:
    info = moon("/printer/info")["result"]
    if info.get("state") != "ready":
        raise HTTPException(409, info.get("state_message") or f"Klipper: {info.get('state')}")
    device = "conveyor" if req.device == "conveyor" else "linear"
    driver = _load_actuators()[device]
    if driver == "vnh3asp30":
        raise HTTPException(
            409,
            "у VNH3ASP30 нет управляемого EN (ENA/ENB подтянуты на плате); "
            "направление — INA/INB, стоп — INA=INB=0",
        )
    prefix = "conveyor" if req.device == "conveyor" else "z"
    value = 1 if req.enabled else 0
    script = f"SET_PIN PIN={prefix}_en VALUE={value}"
    send_gcode(script, 5.0)
    return {
        "result": "ok",
        "device": req.device,
        "driver": driver,
        "enabled": req.enabled,
        "script": script,
    }


@app.post("/api/move_xy")
def move_xy(req: MoveXYRequest) -> dict:
    info = moon("/printer/info")["result"]
    if info.get("state") != "ready":
        raise HTTPException(
            409, info.get("state_message") or f"Klipper: {info.get('state')}"
        )
    if not all(map(math.isfinite, (req.dx, req.dy, req.speed))):
        raise HTTPException(400, "dx/dy/speed должны быть числами")
    try:
        return _run_move([("X", req.dx), ("Y", req.dy)], max(0.1, req.speed))
    except HTTPException as exc:
        raise _friendly_gcode_error(exc)


@app.post("/api/enable")
def enable(req: EnableRequest) -> dict:
    limits = _axis_limits()
    x_max = float((limits.get("x") or {}).get("max") or 68.0)
    y_max = float((limits.get("y") or {}).get("max") or 19.0)
    x = req.x if req.x is not None else round(x_max / 2.0, 2)
    y = req.y if req.y is not None else round(y_max / 2.0, 2)
    z = req.z if req.z is not None else 100.0
    script = (
        f"SET_KINEMATIC_POSITION X={x:.3f} "
        f"Y={y:.3f} Z={z:.3f}"
    )
    send_gcode(script, 10.0)
    return {"result": "ok", "script": script}


@app.post("/api/hold")
def hold(req: HoldRequest) -> dict:
    if req.enabled:
        script = "\n".join(
            f"SET_STEPPER_ENABLE STEPPER=stepper_{axis} ENABLE=1"
            for axis in ("x", "y", "z")
        )
    else:
        script = "M18"
    send_gcode(script, 10.0)
    return {"result": "ok", "hold": req.enabled, "script": script}


@app.post("/api/restart")
def restart() -> dict:
    # запоминаем, где стояли и был ли ток, чтобы вернуть стенд в работу
    try:
        pos = current_position()
    except HTTPException:
        pos = [0.0, 0.0, 0.0]
    try:
        steppers = moon(
            "/printer/objects/query?stepper_enable=steppers"
        )["result"]["status"].get("stepper_enable", {}).get("steppers", {})
        was_held = any(steppers.values()) if steppers else False
    except HTTPException:
        was_held = False

    _klippy_restarting.set()
    try:
        moon("/printer/firmware_restart", "POST", 15.0)
        state = _wait_ready(25.0)
    finally:
        _klippy_restarting.clear()

    restored = []
    if state == "ready":
        # после FIRMWARE_RESTART Klipper «не хоумлен»: G1 отклоняется.
        # На стенде возвращаем прежнюю позицию (как кнопка «Разрешить движение»).
        script = (
            f"SET_KINEMATIC_POSITION X={pos[0]:.3f} Y={pos[1]:.3f} Z={pos[2]:.3f}"
        )
        try:
            send_gcode(script, 10.0)
            restored.append("движение разрешено")
        except HTTPException:
            pass
        if was_held:
            try:
                send_gcode(
                    "\n".join(
                        f"SET_STEPPER_ENABLE STEPPER=stepper_{axis} ENABLE=1"
                        for axis in ("x", "y", "z")
                    ),
                    10.0,
                )
                restored.append("ток подан")
            except HTTPException:
                pass
    return {
        "result": "ok",
        "state": state,
        "position": {"x": pos[0], "y": pos[1], "z": pos[2]},
        "restored": restored,
    }


@app.post("/api/stop")
def stop() -> dict:
    moon("/printer/emergency_stop", "POST", 10.0)
    return {"result": "ok"}


@app.post("/api/gcode")
def gcode(req: GcodeRequest) -> dict:
    send_gcode(req.script, 60.0)
    return {"result": "ok"}


def _load_jog_settings() -> dict:
    try:
        data = yaml.safe_load(JOG_YAML.read_text())
    except OSError:
        return {"move_x": 0.0, "move_y": 0.0}
    except yaml.YAMLError as exc:
        raise HTTPException(400, f"jog.yaml: {exc}")
    if not isinstance(data, dict):
        return {"move_x": 0.0, "move_y": 0.0}
    try:
        return {
            "move_x": float(data.get("move_x", 0.0)),
            "move_y": float(data.get("move_y", 0.0)),
            "speed_x": float(data.get("speed_x", 20.0)),
            "speed_y": float(data.get("speed_y", 10.0)),
        }
    except (TypeError, ValueError):
        raise HTTPException(400, "jog.yaml: move_x/move_y/speed_x/speed_y должны быть числами")


@app.get("/api/jog/settings")
def get_jog_settings() -> dict:
    return _load_jog_settings()


@app.put("/api/jog/settings")
def put_jog_settings(req: JogSettingsRequest) -> dict:
    for name, value in (("move_x", req.move_x), ("move_y", req.move_y)):
        if not math.isfinite(value) or abs(value) > 10000:
            raise HTTPException(400, f"{name}: нужно число в пределах ±10000")
    for name, value in (("speed_x", req.speed_x), ("speed_y", req.speed_y)):
        if not math.isfinite(value) or value <= 0 or value > 500:
            raise HTTPException(400, f"{name}: скорость от 0.1 до 500 мм/с")
    if JOG_YAML.exists():
        shutil.copy2(JOG_YAML, JOG_YAML.with_name(JOG_YAML.name + ".bak"))
    JOG_YAML.write_text(
        "# Значения по умолчанию для X и Y (пульт → Настройка).\n"
        "#   move_x/move_y — стартовая цель на главной, мм\n"
        "#   speed_x/speed_y — скорость перемещений по умолчанию, мм/с\n"
        f"move_x: {req.move_x:g}\n"
        f"move_y: {req.move_y:g}\n"
        f"speed_x: {req.speed_x:g}\n"
        f"speed_y: {req.speed_y:g}\n"
    )
    _scenario_speed["x"] = req.speed_x
    _scenario_speed["y"] = req.speed_y
    return {
        "result": "ok",
        "path": str(JOG_YAML),
        "move_x": req.move_x,
        "move_y": req.move_y,
        "speed_x": req.speed_x,
        "speed_y": req.speed_y,
    }


@app.get("/api/config")
def get_config() -> dict:
    data = _load_yaml()
    entries = {}
    for key, entry in data.items():
        if not isinstance(entry, dict):
            continue
        entries[key] = {
            "label": entry.get("label", key),
            "pin": entry.get("pin", ""),
            "mode": _polarity_mode(entry),
            "stepper": entry.get("stepper", ""),
            "button": entry.get("button", ""),
        }
    return {
        "path": str(CONFIG_YAML),
        "text": CONFIG_YAML.read_text(),
        "entries": entries,
        "x_max": data.get("x_max"),
        "y_max": data.get("y_max"),
    }


@app.put("/api/config")
def put_config(req: ConfigRequest) -> dict:
    try:
        data = yaml.safe_load(req.text)
    except yaml.YAMLError as exc:
        raise HTTPException(400, f"YAML: {exc}")
    _validate_endstops(data)
    shutil.copy2(CONFIG_YAML, CONFIG_YAML.with_name(CONFIG_YAML.name + ".bak"))
    CONFIG_YAML.write_text(req.text)
    return {"result": "ok", "path": str(CONFIG_YAML)}


@app.put("/api/config/polarity")
def put_polarity(req: PolarityRequest) -> dict:
    text = CONFIG_YAML.read_text()
    for key, mode in req.polarity.items():
        if mode not in ("high", "low", "low_pullup"):
            raise HTTPException(400, f"{key}: полярность high/low/low_pullup")
        text = _set_polarity_entry(text, key, mode)
    if req.x_max is not None:
        text = _set_max(text, "x_max", req.x_max)
    if req.y_max is not None:
        text = _set_max(text, "y_max", req.y_max)
    data = yaml.safe_load(text)
    _validate_endstops(data)
    shutil.copy2(CONFIG_YAML, CONFIG_YAML.with_name(CONFIG_YAML.name + ".bak"))
    CONFIG_YAML.write_text(text)
    return {"result": "ok", "path": str(CONFIG_YAML)}


@app.post("/api/config/apply")
def apply_config() -> dict:
    data = _load_yaml()
    _validate_endstops(data)
    changes = _apply_printer_cfg(data)
    text = _gen_endstops_cfg(data)
    if ENDSTOPS_CFG.exists():
        shutil.copy2(ENDSTOPS_CFG, ENDSTOPS_CFG.with_name(ENDSTOPS_CFG.name + ".bak"))
    ENDSTOPS_CFG.write_text(text)
    return {
        "result": "ok",
        "changes": changes,
        "printer_cfg": str(PRINTER_CFG),
        "endstops_cfg": str(ENDSTOPS_CFG),
    }


@app.get("/api/actuators")
def get_actuators() -> dict:
    cfg = _load_actuators()
    speeds = _load_speeds()
    return {
        "linear": cfg["linear"],
        "conveyor": cfg["conveyor"],
        "speed_linear": speeds["linear"],
        "speed_conveyor": speeds["conveyor"],
        "edge_resume": _load_edge_resume("conveyor"),
        "edge_resume_linear": _load_edge_resume("actuator"),
        "drivers": list(DRIVERS),
        "pins": ACT_PINS,
        "path": str(ACT_YAML),
        "cfg_path": str(ACT_CFG),
    }


@app.put("/api/actuators")
def put_actuators(req: ActuatorsRequest) -> dict:
    drivers = _load_actuators()
    speeds = _load_speeds()
    if req.linear:
        drivers["linear"] = req.linear
    if req.conveyor:
        drivers["conveyor"] = req.conveyor
    if req.speed_linear is not None:
        speeds["linear"] = int(req.speed_linear)
    if req.speed_conveyor is not None:
        speeds["conveyor"] = int(req.speed_conveyor)
    edge = {
        "conveyor": req.edge_resume or _load_edge_resume("conveyor"),
        "actuator": req.edge_resume_linear or _load_edge_resume("actuator"),
    }
    _write_actuators(drivers, speeds, edge)
    return {
        "result": "ok",
        "path": str(ACT_YAML),
        "linear": drivers["linear"],
        "conveyor": drivers["conveyor"],
        "speed_linear": speeds["linear"],
        "speed_conveyor": speeds["conveyor"],
        "edge_resume": edge["conveyor"],
        "edge_resume_linear": edge["actuator"],
    }


@app.post("/api/actuators/apply")
def apply_actuators() -> dict:
    cfg = _load_actuators()
    text = _gen_actuators_cfg(cfg)
    # проверка: одинаковые пины в двух output_pin Klipper не примет
    if ACT_CFG.exists():
        shutil.copy2(ACT_CFG, ACT_CFG.with_name(ACT_CFG.name + ".bak"))
    ACT_CFG.write_text(text)

    restart = "skip"
    _klippy_restarting.set()
    try:
        moon("/printer/firmware_restart", method="POST", timeout=15)
        restart = "ok"
    except HTTPException as exc:
        restart = f"ошибка: {exc.detail}"
    finally:
        _klippy_restarting.clear()

    # ждём, пока Klipper снова станет ready, чтобы вернуть честный результат
    state = "offline"
    deadline = time.time() + 25.0
    while time.time() < deadline:
        try:
            state = moon("/printer/info", timeout=5)["result"].get("state", "unknown")
        except HTTPException:
            state = "offline"
        if state == "ready":
            break
        time.sleep(0.5)

    return {
        "result": "ok",
        "linear": cfg["linear"],
        "conveyor": cfg["conveyor"],
        "path": str(ACT_CFG),
        "firmware_restart": restart,
        "state": state,
        "text": text,
    }


# --------------------------------------------------------------- сценарий
# Нумерованный список команд цикла. Хранится в config/scenario.yaml,
# выполняется в отдельном потоке; шаги можно прервать кнопкой «Стоп».

SCENARIO_DIR = PROJECT / "config" / "scenarios"
SCENARIO_YAML = SCENARIO_DIR / "current.yaml"      # рабочая копия для «Пуск»
SCENARIOS_YAML = SCENARIO_DIR                       # папка со сценариями
SCENARIO_SETTINGS = SCENARIO_DIR / "settings.yaml"  # какой сценарий открывать


def _load_scenario_default() -> str:
    """Сценарий по умолчанию: какой открывать при входе на вкладку."""
    try:
        raw = yaml.safe_load(SCENARIO_SETTINGS.read_text()) or {}
    except (OSError, yaml.YAMLError):
        raw = {}
    value = str((raw or {}).get("default", "1")).strip()
    return value if value in SCENARIO_SLOTS else ""


def _save_scenario_default(slot: str) -> None:
    SCENARIO_DIR.mkdir(parents=True, exist_ok=True)
    SCENARIO_SETTINGS.write_text(
        yaml.safe_dump({"default": slot}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

# Три готовых сценария: их можно загрузить, поправить и сохранить обратно.
SCENARIO_SLOTS = tuple(str(i) for i in range(1, 11))


def _seed_scenarios() -> dict:
    return {
        "1": {
            "title": "Оси: проверка хода X и Y",
            "steps": [
                {"cmd": "home_xy"},
                {"cmd": "speed_x", "value": 10},
                {"cmd": "speed_y", "value": 5},
                {"cmd": "move_x", "value": 30},
                {"cmd": "pause", "ms": 500},
                {"cmd": "move_x", "value": 45},
                {"cmd": "pause", "ms": 500},
                {"cmd": "move_y", "value": 10},
                {"cmd": "pause", "ms": 500},
                {"cmd": "move_x", "value": 30},
                {"cmd": "cycle", "value": 1},
            ],
        },
        "2": {
            "title": "Конвейер: движение до датчика",
            "steps": [
                {"cmd": "edge_conveyor", "flag": "on"},
                {"cmd": "conveyor_move", "dir": "forward"},
                {"cmd": "pause", "ms": 5000},
                {"cmd": "conveyor_stop"},
                {"cmd": "edge_conveyor", "flag": "off"},
                {"cmd": "cycle", "value": 1},
            ],
        },
        "3": {
            "title": "Захват: движение до датчика",
            "steps": [
                {"cmd": "edge_actuator", "flag": "on"},
                {"cmd": "actuator_move", "dir": "forward"},
                {"cmd": "pause", "ms": 3000},
                {"cmd": "actuator_move", "dir": "back"},
                {"cmd": "actuator_stop"},
                {"cmd": "edge_actuator", "flag": "off"},
                {"cmd": "cycle", "value": 1},
            ],
        },
    }


def _slot_file(slot: str) -> Path:
    """Файл сценария: «1»…«10» → scenario_N.yaml, иное имя — как есть."""
    slot = str(slot)
    if slot.isdigit():
        return SCENARIO_DIR / f"scenario_{slot}.yaml"
    if not slot.endswith(".yaml"):
        slot += ".yaml"
    return SCENARIO_DIR / slot


def _migrate_scenarios() -> None:
    """Перенести старые файлы (config/scenario.yaml, config/scenarios.yaml)."""
    SCENARIO_DIR.mkdir(parents=True, exist_ok=True)
    old_dir = PROJECT / "config"
    legacy_lib = old_dir / "scenarios.yaml"
    legacy_one = old_dir / "scenario.yaml"
    if legacy_lib.exists():
        try:
            raw = yaml.safe_load(legacy_lib.read_text()) or {}
            blocks = raw.get("scenarios") if isinstance(raw, dict) else None
            if isinstance(blocks, dict) and blocks:
                _save_scenarios(blocks)
            legacy_lib.rename(legacy_lib.with_suffix(".yaml.migrated"))
        except (OSError, yaml.YAMLError):
            pass
    if legacy_one.exists():
        try:
            if not SCENARIO_YAML.exists():
                SCENARIO_YAML.write_text(legacy_one.read_text(), encoding="utf-8")
            legacy_one.rename(legacy_one.with_suffix(".yaml.migrated"))
        except OSError:
            pass


def _open_default_scenario() -> bool:
    """Открывать ли на старте сценарий «по умолчанию» (из «Настройки»)."""
    default = _load_scenario_default()
    if not default:
        return False
    return _slot_file(default).exists()


def _load_scenarios() -> dict:
    """Все сценарии из config/scenarios/*.yaml (кроме settings и current)."""
    SCENARIO_DIR.mkdir(parents=True, exist_ok=True)
    skip = {SCENARIO_SETTINGS.name, SCENARIO_YAML.name}
    data: dict = {}
    for path in sorted(SCENARIO_DIR.glob("*.yaml")):
        if path.name in skip or path.name.endswith(".bak"):
            continue
        stem = path.stem
        slot = stem[len("scenario_"):] if stem.startswith("scenario_") else stem
        try:
            raw = yaml.safe_load(path.read_text()) or {}
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(raw, dict) or not raw.get("steps"):
            continue
        data[slot] = {
            "title": raw.get("title") or f"Сценарий {slot}",
            "steps": raw.get("steps") or [],
            "file": str(path),
        }
    if not data:
        _migrate_scenarios()
    if not data:
        data = _seed_scenarios()
        _save_scenarios(data)
    return data


def _save_scenarios(data: dict) -> None:
    SCENARIO_DIR.mkdir(parents=True, exist_ok=True)
    for slot, item in data.items():
        if slot not in SCENARIO_SLOTS:
            continue
        path = _slot_file(slot)
        if path.exists():
            shutil.copy2(path, path.with_suffix(".yaml.bak"))
        tmp = path.with_suffix(".yaml.tmp")
        tmp.write_text(
            yaml.safe_dump(
                {"title": item.get("title", f"Сценарий {slot}"),
                 "steps": _clean_steps(item.get("steps", []))},
                allow_unicode=True, sort_keys=False,
            ),
            encoding="utf-8",
        )
        tmp.replace(path)

SCENARIO_CMDS: dict[str, dict] = {
    "home_x": {"label": "Домой X", "params": [], "group": "Домой"},
    "home_y": {"label": "Домой Y", "params": [], "group": "Домой"},
    "home_xy": {"label": "Домой X, Y", "params": [], "group": "Домой"},
    "speed_x": {"label": "Скорость по X", "params": ["value"], "group": "Скорости"},
    "speed_y": {"label": "Скорость по Y", "params": ["value"], "group": "Скорости"},
    "speed_conveyor": {
        "label": "Скорость конвейера, %", "params": ["value"], "group": "Скорости",
    },
    "speed_actuator": {
        "label": "Скорость захвата, %", "params": ["value"], "group": "Скорости",
    },
    "move_x": {"label": "Движение по X к координате", "params": ["value"], "group": "Движение по координатам"},
    "move_y": {"label": "Движение по Y к координате", "params": ["value"], "group": "Движение по координатам"},
    "move_xy": {"label": "Движение по XY к координате", "params": ["value", "value2"], "group": "Движение по координатам"},
    "edge_conveyor": {"label": "Флаг: до датчика — конвейер", "params": ["flag"], "group": "Режим «до датчика»"},
    "edge_actuator": {"label": "Флаг: до датчика — захват", "params": ["flag"], "group": "Режим «до датчика»"},
    "resume_conveyor": {"label": "Флаг: после датчика — конвейер", "params": ["mode"], "group": "Режим «до датчика»"},
    "resume_actuator": {"label": "Флаг: после датчика — захват", "params": ["mode"], "group": "Режим «до датчика»"},
    "actuator_move": {"label": "Захват: вперёд/назад", "params": ["dir"], "group": "Приводы"},
    "actuator_stop": {"label": "Захват: стоп", "params": [], "group": "Приводы"},
    "conveyor_move": {"label": "Конвейер: вперёд/назад", "params": ["dir"], "group": "Приводы"},
    "conveyor_stop": {"label": "Конвейер: стоп", "params": [], "group": "Приводы"},
    "nop": {
        "label": "NOP — пропустить шаг (заглушка)",
        "params": [],
        "group": "Служебные",
    },
    "break": {
        "label": "Завершить сценарий (стоп)",
        "params": [],
        "group": "Служебные",
    },
    "wait_sensor": {
        "label": "Ждать датчик",
        "params": ["device", "mode", "ms"],
        "group": "Датчики",
    },
    "pause": {"label": "Пауза", "params": ["ms"], "group": "Служебные"},
    "cycle": {
        "label": "Цикл (повторов, 0 — бесконечно)",
        "group": "Служебные",
        "params": ["value"],
    },
    "gcode": {"label": "G-code команда", "params": ["text"], "group": "Служебные"},
}

class ScenarioBreak(Exception):
    """Выход из сценария по команде «Завершить цикл» (не ошибка)."""


_scenario = {"state": "idle", "index": 0, "total": 0, "message": "", "error": ""}
_scenario_running = threading.Event()
_scenario_log: list[str] = []


def _scn_log(line: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    _scenario_log.append(f"{stamp}  {line}")
    del _scenario_log[:-300]
_scenario_stop = threading.Event()
_scenario_speed = {"x": None, "y": None, "conveyor": None, "actuator": None}


def _scenario_axis_speed(axis: str) -> float:
    """Скорость оси: из сценария, иначе — дефолт из config/jog.yaml."""
    value = _scenario_speed.get(axis)
    if value is None:
        value = _load_jog_settings().get(f"speed_{axis}", 20.0 if axis == "x" else 10.0)
    return max(0.1, float(value))


def _scenario_drive_speed(device: str) -> float:
    """Скорость привода: из сценария, иначе — дефолт из config/actuators.yaml."""
    key = "conveyor" if device == "conveyor" else "actuator"
    value = _scenario_speed.get(key)
    if value is None:
        speeds = _load_speeds()
        value = speeds["conveyor"] if device == "conveyor" else speeds["linear"]
    return max(0.0, min(1.0, float(value) / 100.0))


def _load_scenario() -> list[dict]:
    try:
        raw = yaml.safe_load(SCENARIO_YAML.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return []
    steps = raw.get("steps") if isinstance(raw, dict) else None
    if not isinstance(steps, list):
        return []
    out = []
    for st in steps:
        if not isinstance(st, dict):
            continue
        cmd = str(st.get("cmd", ""))
        if cmd not in SCENARIO_CMDS:
            continue
        out.append({
            "cmd": cmd,
            "value": st.get("value"),
            "value2": st.get("value2"),
            "dir": st.get("dir"),
            "flag": st.get("flag"),
            "mode": st.get("mode"),
            "device": st.get("device"),
            "ms": st.get("ms"),
            "text": st.get("text"),
            "note": st.get("note"),
        })
    return out


def _clean_steps(steps: list[dict]) -> list[dict]:
    """Убрать пустые параметры — YAML читаемее."""
    out = []
    for st in steps:
        item = {k: v for k, v in st.items() if v is not None and v != ""}
        if "cmd" in item:
            out.append(item)
    return out


def _save_scenario(steps: list[dict]) -> None:
    SCENARIO_YAML.parent.mkdir(parents=True, exist_ok=True)
    if SCENARIO_YAML.exists():
        shutil.copy2(SCENARIO_YAML, SCENARIO_YAML.with_suffix(".yaml.bak"))
    tmp = SCENARIO_YAML.with_suffix(".yaml.tmp")
    tmp.write_text(
        yaml.safe_dump({"steps": _clean_steps(steps)}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    tmp.replace(SCENARIO_YAML)


def _num(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _axis_limit(axis: str) -> float:
    """Верхний предел оси из endstops.yaml (без обращения к Klipper)."""
    try:
        data = _load_yaml()
    except HTTPException:
        return 1e9
    key = f"{axis}_max"
    try:
        return float(data.get(key, 1e9))
    except (TypeError, ValueError):
        return 1e9


def _check_target(axis: str, value: float) -> None:
    limit = _axis_limit(axis)
    if value < 0 or value > limit:
        raise HTTPException(
            400, f"{axis.upper()} {value:g} мм вне пределов 0…{limit:g}"
        )


def _scenario_step(step: dict) -> str:
    """Выполнить один шаг сценария, вернуть описание для лога."""
    cmd = step["cmd"]
    if cmd in ("home_x", "home_y", "home_xy"):
        axis = {"home_x": "x", "home_y": "y", "home_xy": "xy"}[cmd]
        home(HomeRequest(axis=axis))
        return f"G28 {axis.upper()}"
    if cmd in ("speed_x", "speed_y"):
        key = "x" if cmd == "speed_x" else "y"
        _scenario_speed[key] = max(0.1, _num(step.get("value"), _scenario_axis_speed(key)))
        return f"скорость {key.upper()} = {_scenario_speed[key]:g} мм/с"
    if cmd in ("speed_conveyor", "speed_actuator"):
        key = "conveyor" if cmd == "speed_conveyor" else "actuator"
        _scenario_speed[key] = max(0.0, min(100.0, _num(step.get("value"), 15)))
        return f"скорость {key} = {_scenario_speed[key]:g} %"
    if cmd in ("move_x", "move_y"):
        key = "x" if cmd == "move_x" else "y"
        target = _num(step.get("value"))
        _check_target(key, target)
        pos = current_position()
        idx = AXIS_INDEX[key]
        jog(JogRequest(axis=key, distance=target - pos[idx], speed=_scenario_axis_speed(key)))
        return f"{key.upper()} → {target:g} мм"
    if cmd == "move_xy":
        tx, ty = _num(step.get("value")), _num(step.get("value2"))
        _check_target("x", tx)
        _check_target("y", ty)
        pos = current_position()
        move_xy(MoveXYRequest(dx=tx - pos[0], dy=ty - pos[1], speed=_scenario_axis_speed("x")))
        return f"XY → {tx:g}, {ty:g} мм"
    if cmd in ("edge_conveyor", "edge_actuator"):
        dev = "conveyor" if cmd == "edge_conveyor" else "actuator"
        on = str(step.get("flag") or "on").lower() in ("on", "1", "true", "вкл")
        set_edge(EdgeModeRequest(device=dev, enabled=on))
        return f"режим до датчика ({dev}) {'вкл' if on else 'выкл'}"
    if cmd in ("resume_conveyor", "resume_actuator"):
        dev = "conveyor" if cmd == "resume_conveyor" else "actuator"
        mode = "manual" if str(step.get("mode")).lower() == "manual" else "auto"
        key = "edge_resume" if dev == "conveyor" else "edge_resume_linear"
        put_actuators(ActuatorsRequest(**{key: mode}))
        return f"после датчика ({dev}): {mode}"
    if cmd in ("actuator_move", "conveyor_move"):
        dev = "actuator" if cmd == "actuator_move" else "conveyor"
        direction = "back" if str(step.get("dir")).lower() == "back" else "forward"
        speed = _scenario_drive_speed(dev)
        actuator(ActuatorRequest(device=dev, action=direction, speed=speed))
        return f"{dev}: {direction}"
    if cmd in ("actuator_stop", "conveyor_stop"):
        dev = "actuator" if cmd == "actuator_stop" else "conveyor"
        actuator(ActuatorRequest(device=dev, action="stop", speed=0))
        return f"{dev}: стоп"
    if cmd == "gcode":
        script = str(step.get("text") or "").strip()
        if not script:
            raise HTTPException(400, "пустая G-code команда")
        send_gcode(script, 60.0)
        return "G-code: " + script.replace("\n", " ")[:60]
    if cmd == "nop":
        return "пропуск шага (NOP)"
    if cmd == "break":
        raise ScenarioBreak()
    if cmd == "wait_sensor":
        dev = "actuator" if str(step.get("device")) == "actuator" else "conveyor"
        wait_off = str(step.get("mode")) == "off"
        timeout_ms = int(_num(step.get("ms"), 0))
        deadline = time.monotonic() + (timeout_ms / 1000.0 if timeout_ms > 0 else 0.0)
        while True:
            if _scenario_stop.is_set():
                raise HTTPException(409, "сценарий остановлен")
            state = _edge_sensor_state(dev)
            if wait_off:
                if state is False:
                    return f"датчик ({dev}) освободился"
            elif state:
                return f"датчик ({dev}) сработал"
            if timeout_ms > 0 and time.monotonic() > deadline:
                what = "не освободился" if wait_off else "не сработал"
                raise HTTPException(408, f"датчик ({dev}) {what} за {timeout_ms} мс")
            time.sleep(0.25)
    if cmd == "pause":
        ms = max(0, int(_num(step.get("ms"), 0)))
        end = time.monotonic() + ms / 1000.0
        while time.monotonic() < end:
            if _scenario_stop.is_set():
                raise HTTPException(409, "сценарий остановлен")
            time.sleep(0.02)
        return f"пауза {ms} мс"
    raise HTTPException(400, f"неизвестная команда {cmd}")


def _scenario_worker(steps: list[dict]) -> None:
    """Выполнить сценарий. Шаг «цикл» задаёт число повторов всего сценария
    (0 — бесконечно)."""
    global _scenario
    rounds = 1          # без шага «цикл» — один проход
    has_cycle = False
    body = []
    for step in steps:
        if step["cmd"] == "cycle":
            has_cycle = True
            count = int(_num(step.get("value"), 0))
            rounds = None if count <= 0 else count
        else:
            body.append(step)
    _scenario_running.set()
    _scenario.update(
        state="running", index=0, total=len(body), message="", error="",
        round=0, rounds=rounds or 0,
    )
    _scn_log(f"пуск: шагов {len(body)}, кругов {'∞' if rounds is None else rounds}")
    try:
        if not body:
            _scenario.update(state="idle", message="в сценарии только «цикл» — нечего выполнять")
            return
        round_no = 0
        while True:
            round_no += 1
            _scenario["round"] = round_no
            for i, step in enumerate(body, start=1):
                if _scenario_stop.is_set():
                    break
                _scenario["index"] = i
                desc = _scenario_step(step)
                suffix = "∞" if rounds is None else str(rounds)
                _scenario["message"] = f"круг {round_no}/{suffix}, шаг {i}/{len(body)}: {desc}"
                _scn_log(f"круг {round_no}/{suffix}  шаг {i}/{len(body)}  {desc}")
            if _scenario_stop.is_set():
                break
            if rounds is not None and round_no >= rounds:
                break
        if _scenario_stop.is_set():
            _scenario.update(state="idle", message="остановлен")
            _scn_log("остановлено пользователем")
        else:
            _scenario.update(state="idle", message=f"сценарий выполнен: кругов {round_no}")
            _scn_log(f"готово: кругов {round_no}")
    except ScenarioBreak:
        _scn_log(
            "остановлено командой «Завершить сценарий» "
            f"на круге {_scenario.get('round', 1)}"
        )
        _scenario.update(
            state="idle",
            message=f"завершено командой «Завершить цикл» (круг {_scenario.get('round', 1)})",
        )
    except HTTPException as exc:
        if _scenario_stop.is_set():
            _scenario.update(state="idle", message="остановлен")
            _scn_log("остановлено пользователем")
        else:
            step_no = _scenario.get("index", 0)
            total_no = _scenario.get("total", 0)
            text = f"шаг {step_no}/{total_no}: {exc.detail}"
            _scenario.update(state="error", error=str(exc.detail), message=text)
            _scn_log(f"ОШИБКА {text}")
    except Exception as exc:  # noqa: BLE001
        step_no = _scenario.get("index", 0)
        text = f"шаг {step_no}/{_scenario.get('total', 0)}: {exc}"
        _scenario.update(state="error", error=str(exc), message=text)
        _scn_log(f"ОШИБКА {text}")
    finally:
        _scenario_running.clear()
        _scenario_stop.clear()


@app.get("/api/scenario")
def get_scenario() -> dict:
    return {
        "steps": _load_scenario(),
        "commands": SCENARIO_CMDS,
        "speed": dict(_scenario_speed),
        "status": dict(_scenario),
        "path": str(SCENARIO_YAML),
        "library": {
            slot: {"title": item.get("title", f"Сценарий {slot}"),
                   "steps": len(item.get("steps") or []),
                   "file": item.get("file", str(_slot_file(slot)))}
            for slot, item in _load_scenarios().items()
        },
        "library_path": str(SCENARIO_DIR),
        "slots": sorted(
            set(SCENARIO_SLOTS) | set(_load_scenarios().keys()),
            key=lambda v: (0, int(v)) if str(v).isdigit() else (1, str(v)),
        ),
        "log": _scenario_log[-300:],
        "default": _load_scenario_default(),
        "settings_path": str(SCENARIO_SETTINGS),
        "open_default": _open_default_scenario(),
    }


@app.put("/api/scenario")
def put_scenario(req: ScenarioRequest) -> dict:
    steps = []
    for st in req.steps:
        item = st.model_dump()
        if item["cmd"] not in SCENARIO_CMDS:
            raise HTTPException(400, f"неизвестная команда {item['cmd']}")
        steps.append(item)
    _save_scenario(steps)
    return {"result": "ok", "steps": steps, "path": str(SCENARIO_YAML)}


# ------------------------------------------------- калибровка единиц X/Y
def _stepper_values(axis: str) -> dict:
    """Текущие параметры [stepper_x]/[stepper_y] из printer.cfg."""
    section = f"[stepper_{axis}]"
    out: dict[str, float] = {}
    inside = False
    for raw in PRINTER_CFG.read_text(errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            inside = line == section
            continue
        if not inside or ":" not in line:
            continue
        key, _, value = line.partition(":")
        try:
            out[key.strip()] = float(value.strip())
        except ValueError:
            continue
    return out


def _calibration_preview(axis: str, commanded: float, measured: float) -> dict:
    if commanded <= 0 or measured <= 0:
        raise HTTPException(400, "заданное и реальное расстояния должны быть > 0")
    cfg = _stepper_values(axis)
    rd = cfg.get("rotation_distance")
    if not rd:
        raise HTTPException(400, f"в printer.cfg нет rotation_distance для {axis}")
    micro = cfg.get("microsteps", 16.0)
    # 200 полных шагов на оборот — стандарт для NEMA17
    spm_old = 200.0 * micro / rd
    new_rd = rd * (measured / commanded)
    spm_new = 200.0 * micro / new_rd
    return {
        "axis": axis,
        "rotation_distance": round(rd, 4),
        "microsteps": micro,
        "steps_per_mm": round(spm_old, 3),
        "new_rotation_distance": round(new_rd, 4),
        "new_steps_per_mm": round(spm_new, 3),
        "correction": round(measured / commanded, 5),
        "commanded": commanded,
        "measured": measured,
        # рекомендация по новой команде, чтобы проверить: commanded * correction
    }


@app.get("/api/calibration")
def get_calibration() -> dict:
    out = {}
    for axis in ("x", "y"):
        cfg = _stepper_values(axis)
        out[axis] = {
            "rotation_distance": cfg.get("rotation_distance"),
            "microsteps": cfg.get("microsteps"),
            "position_max": cfg.get("position_max"),
        }
    return {"axes": out, "path": str(PRINTER_CFG)}


@app.post("/api/calibration/preview")
def calibration_preview(req: CalibrationRequest) -> dict:
    return _calibration_preview(req.axis, req.commanded, req.measured)


@app.post("/api/calibration/apply")
def calibration_apply(req: CalibrationRequest) -> dict:
    preview = _calibration_preview(req.axis, req.commanded, req.measured)
    new_rd = preview["new_rotation_distance"]
    lines = PRINTER_CFG.read_text().splitlines()
    section = f"[stepper_{req.axis}]"
    inside = False
    changed = False
    for i, raw in enumerate(lines):
        stripped = raw.split("#", 1)[0].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            inside = stripped == section
            continue
        if inside and stripped.startswith("rotation_distance:"):
            comment = raw.split("#", 1)[1] if "#" in raw else ""
            lines[i] = f"rotation_distance: {new_rd:g}" + (f"   #{comment}" if comment else "")
            changed = True
            break
    if not changed:
        raise HTTPException(400, f"не нашёл rotation_distance в {section}")
    shutil.copy2(PRINTER_CFG, PRINTER_CFG.with_name(PRINTER_CFG.name + ".bak"))
    PRINTER_CFG.write_text("\n".join(lines) + "\n")
    try:
        send_gcode("FIRMWARE_RESTART", 20.0)
    except HTTPException:
        pass
    return {**preview, "result": "ok", "path": str(PRINTER_CFG)}



@app.post("/api/scenario/settings")
def scenario_settings(req: ScenarioDefaultRequest) -> dict:
    slot = req.default
    if slot and slot not in SCENARIO_SLOTS:
        raise HTTPException(400, f"слот должен быть одним из {list(SCENARIO_SLOTS)}")
    _save_scenario_default(slot)
    return {"result": "ok", "default": slot or "", "path": str(SCENARIO_SETTINGS)}


@app.post("/api/scenario/load")
def load_scenario_slot(req: ScenarioSlotRequest) -> dict:
    data = _load_scenarios()
    slot = str(req.slot)
    if slot not in data:
        raise HTTPException(404, f"нет сценария {slot}")
    steps = [
        {k: st.get(k) for k in ("cmd", "value", "value2", "dir", "flag", "mode",
                                "device", "ms", "text", "note")}
        for st in (data[slot].get("steps") or [])
        if isinstance(st, dict) and st.get("cmd") in SCENARIO_CMDS
    ]
    if req.save:
        _save_scenario(steps)
    return {
        "result": "ok",
        "slot": slot,
        "title": data[slot].get("title", f"Сценарий {slot}"),
        "steps": steps,
        "saved": req.save,
        "path": str(SCENARIO_YAML),
    }


@app.post("/api/scenario/save_as")
def save_scenario_slot(req: ScenarioSlotRequest) -> dict:
    data = _load_scenarios()
    slot = str(req.slot).strip()
    if not slot or "/" in slot or "\\" in slot or ".." in slot:
        raise HTTPException(400, "недопустимое имя сценария")
    steps = [
        st.model_dump() for st in (req.steps or [])
        if st.cmd in SCENARIO_CMDS
    ]
    if not steps and not req.steps:
        steps = _load_scenario()
    data[slot] = {
        "title": req.title or data.get(slot, {}).get("title") or f"Сценарий {slot}",
        "steps": steps,
    }
    _save_scenarios(data)
    _save_scenario(_load_scenario() if not req.steps else steps)
    return {
        "result": "ok",
        "slot": slot,
        "title": data[slot]["title"],
        "steps": steps,
        "path": str(SCENARIOS_YAML),
    }


@app.post("/api/scenario/run")
def run_scenario() -> dict:
    if _scenario["state"] == "running":
        raise HTTPException(409, "сценарий уже выполняется")
    steps = _load_scenario()
    if not steps:
        raise HTTPException(400, "сценарий пуст")
    info = moon("/printer/info")["result"]
    if info.get("state") != "ready":
        raise HTTPException(409, info.get("state_message") or f"Klipper: {info.get('state')}")
    _scenario_stop.clear()
    threading.Thread(target=_scenario_worker, args=(steps,), daemon=True).start()
    return {"result": "ok", "total": len(steps)}


@app.post("/api/scenario/stop")
def stop_scenario() -> dict:
    """Остановить сценарий и заглушить приводы (лента/захват)."""
    _scenario_stop.set()
    errors = []
    for dev in ("conveyor", "actuator"):
        try:
            actuator(ActuatorRequest(device=dev, action="stop", speed=0.0))
        except HTTPException as exc:
            errors.append(f"{dev}: {exc.detail}")
    return {"result": "ok", "errors": errors}



@app.post("/api/restart_stack")
def restart_stack() -> dict:
    if os.name == "nt":
        raise HTTPException(
            400,
            "перезапуск стека — только на Linux-стенде: на Windows пульт "
            "подключается к Moonraker на стенде по JOG_MOON_URL",
        )
    # Предпроверка: без платы 2_pult_start.sh упадёт, а стек уже остановлен
    # (был случай: рестарт погасил всё и не поднял обратно).
    try:
        serial = ""
        for raw in PRINTER_CFG.read_text(errors="replace").splitlines():
            stripped = raw.split("#", 1)[0].strip()
            if stripped.startswith("serial:"):
                serial = stripped.partition(":")[2].strip()
                break
        if serial and not Path(serial).exists():
            raise HTTPException(
                409,
                f"плата не видна: {serial} — стек НЕ остановлен. "
                "Проверь USB/питание Monster8 (ls /dev/serial/by-id).",
            )
    except HTTPException:
        raise
    except OSError:
        pass
    script = (
        "sleep 0.5; "
        f"{PROJECT}/scripts/3_pult_stop.sh; "
        f"{PROJECT}/scripts/2_pult_start.sh"
    )
    RESTART_LOG.parent.mkdir(parents=True, exist_ok=True)
    log = open(RESTART_LOG, "a", encoding="utf-8")
    log.write(f"\n=== restart {datetime.now().isoformat(timespec='seconds')} ===\n")
    log.flush()
    subprocess.Popen(
        ["/bin/sh", "-c", script],
        cwd=str(PROJECT),
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
    )
    return {"result": "ok", "message": "перезапуск стека запущен"}


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.middleware("http")
async def no_store(request, call_next):
    """Статика пульта не кешируется: правки app.js/style.css видно сразу."""
    resp = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@app.get("/")
def index():
    html = (BASE / "static" / "index.html").read_text()
    # ?v=<mtime> — гарантия, что браузер возьмёт свежие app.js/style.css
    for name in ("style.css", "app.js"):
        f = BASE / "static" / name
        ver = int(f.stat().st_mtime) if f.exists() else 0
        html = html.replace(f"/static/{name}", f"/static/{name}?v={ver}")
    return HTMLResponse(html, headers={"Cache-Control": "no-store, max-age=0"})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8081)
