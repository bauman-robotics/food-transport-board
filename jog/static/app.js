const $ = (id) => document.getElementById(id);

const state = {
  step: Number(localStorage.getItem("jog.step") || 5),
  speedX: Number(localStorage.getItem("jog.speedX") || 20),
  speedY: Number(localStorage.getItem("jog.speedY") || 10),
  speedXTouched: false,
  speedYTouched: false,
  busy: false,
  restartPending: false,
  warnedShutdown: false,
  last: null,
  cfgLoaded: false,
  lastLog: "",
  esTimer: null,
  scnTimer: null,
  speedTouched: false,
  esBusy: false,
  restarting: false,
  entries: {},
};

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* no body */ }
  if (!res.ok) {
    const detail = data && data.detail;
    throw new Error(typeof detail === "string" ? detail : `HTTP ${res.status}`);
  }
  return data;
}

function log(msg, isErr = false) {
  const el = $("log");
  if (!el) return;
  if (!isErr && msg === state.lastLog && el.lastChild) return;
  state.lastLog = msg;
  const line = document.createElement("div");
  line.className = "log-line" + (isErr ? " err" : "");
  line.textContent = msg;
  el.appendChild(line);
  while (el.children.length > 60) el.removeChild(el.firstChild);
  el.scrollTop = el.scrollHeight;
}

function fmt(n) { return Number(n).toFixed(1); }

const ES_LABELS = {
  TRIGGERED: "сработал",
  open: "не сработал",
  "нажат": "сработал",
  "отпущен": "не сработал",
};
function esText(st) { return ES_LABELS[st] || st || "—"; }

function setEs(id, label, st, onState) {
  const el = $(id);
  el.textContent = `${label} ${esText(st)}`;
  el.classList.toggle("on", st === onState);
}

function syncSpeeds() {
  const hint = $("jogHint");
  if (hint) {
    hint.textContent = `шаг ${state.step} мм · X ${state.speedX} мм/с · Y ${state.speedY} мм/с`;
  }
}

function syncChips() {
  document.querySelectorAll("#steps .chip").forEach((c) =>
    c.classList.toggle("active", Number(c.dataset.step) === state.step));
  if (!state.speedXTouched) $("speedX").value = state.speedX;
  if (!state.speedYTouched) $("speedY").value = state.speedY;
  $("speedXVal").textContent = state.speedX;
  $("speedYVal").textContent = state.speedY;
  $("jogHint").textContent =
    `шаг ${state.step} мм · X ${state.speedX} мм/с · Y ${state.speedY} мм/с`;
  $("stepXMinus").textContent = `X −${state.step}`;
  $("stepXPlus").textContent = `X +${state.step}`;
  $("stepYMinus").textContent = `Y −${state.step}`;
  $("stepYPlus").textContent = `Y +${state.step}`;
  $("stepXMinus").dataset.tip = `Переместить X на ${state.step} мм в минус`;
  $("stepXPlus").dataset.tip = `Переместить X на ${state.step} мм в плюс`;
  $("stepYMinus").dataset.tip = `Переместить Y на ${state.step} мм в минус`;
  $("stepYPlus").dataset.tip = `Переместить Y на ${state.step} мм в плюс`;
}

function setBusy(b) {
  state.busy = b;
  document.querySelectorAll(".jogbtn, .chip, .btn").forEach((el) => (el.disabled = b));
  $("findXplus").disabled = b;
  // стоп и прерывание доступны всегда (кроме offline)
  const offline = state.last ? state.last.state === "offline" : false;
  $("stop").disabled = offline;
  // прерывать можно только пока движение идёт

}

function render(s) {
  state.last = s;
  const badge = $("state");
  const labels = {
    ready: "готов", shutdown: "shutdown", startup: "старт", offline: "нет связи",
  };
  badge.textContent = labels[s.state] || s.state;
  badge.className = "badge " + s.state;

  $("posX").textContent = fmt(s.position.x);
  $("posY").textContent = fmt(s.position.y);
  const lim = s.limits || {};
  syncSlider("x", lim.x, s.position.x);
  syncSlider("y", lim.y, s.position.y);
  $("limX").textContent = lim.x ? `${fmt(lim.x[0])}…${fmt(lim.x[1])}` : "";
  $("limY").textContent = lim.y ? `${fmt(lim.y[0])}…${fmt(lim.y[1])}` : "";
  $("vel").textContent = fmt(s.velocity);
  const homed = $("homed");
  homed.textContent = s.homed || "—";
  homed.classList.toggle("warn", !s.homed);

  const list = s.endstop_list || [];
  const chipFor = (e) => {
    const chip = document.createElement("span");
    const on = ["TRIGGERED", "нажат"].includes(e.state);
    chip.className = "es" + (on ? " on" : "");
    chip.textContent = `${e.label} ${esText(e.state)}`;
    if (e.note) chip.title = e.note;
    return chip;
  };
  const esBox = $("esList");
  if (esBox) {
    esBox.replaceChildren(...list.filter((e) => !e.key.startsWith("z_")).map(chipFor));
  }
  const zBox = $("esZList");
  if (zBox) {
    zBox.replaceChildren(
      ...list.filter((e) => e.key.startsWith("z_")).map((e) => {
        const line = document.createElement("div");
        line.className = "es-line";
        line.appendChild(chipFor(e));
        if (e.note) {
          const note = document.createElement("span");
          note.className = "es-note";
          note.textContent = e.note;
          line.appendChild(note);
        }
        return line;
      }),
    );
  }

  const ready = s.state === "ready";
  const hold = s.hold !== false;
  const holdBadge = $("holdBadge");
  if (s.state === "offline") {
    holdBadge.textContent = "—";
    holdBadge.className = "badge";
  } else {
    holdBadge.textContent = hold ? "вкл" : "выкл";
    holdBadge.className = "badge " + (hold ? "ready" : "off");
  }
  $("moveX").disabled = !ready || state.busy || !hold;
  $("moveY").disabled = !ready || state.busy || !hold;
  $("moveXY").disabled = !ready || state.busy || !hold;

  $("actForward").disabled = !ready || state.busy;
  $("actBack").disabled = !ready || state.busy;
  $("actStop").disabled = !ready || state.busy;
  $("convForward").disabled = !ready || state.busy;
  $("convBack").disabled = !ready || state.busy;
  $("convStop").disabled = !ready || state.busy;
  $("convEdge").disabled = !ready || state.busy;
  if ($("actEdge")) $("actEdge").disabled = !ready || state.busy;
  $("actEnOn").disabled = !ready || state.busy;
  $("actEnOff").disabled = !ready || state.busy;
  $("convEnOn").disabled = !ready || state.busy;
  $("convEnOff").disabled = !ready || state.busy;
  $("stepXMinus").disabled = !ready || state.busy || !hold;
  $("stepXPlus").disabled = !ready || state.busy || !hold;
  $("stepYMinus").disabled = !ready || state.busy || !hold;
  $("stepYPlus").disabled = !ready || state.busy || !hold;
  $("enable").disabled = state.busy || s.state === "offline";
  $("holdOn").disabled = s.state === "offline" || hold || state.busy;
  $("holdOff").disabled = s.state === "offline" || !hold || state.busy;
  $("homeX").disabled = !ready || state.busy;
  $("homeY").disabled = !ready || state.busy;
  $("homeXY").disabled = !ready || state.busy;
  $("stop").disabled = s.state === "offline";

  const drive = s.drive || {};
  const mark = (id, on) => {
    const el = $(id);
    if (el) el.classList.toggle("green", !!on);
  };
  mark("actForward", drive.actuator === 1);
  mark("actBack", drive.actuator === -1);
  mark("convForward", drive.conveyor === 1);
  mark("convBack", drive.conveyor === -1);
  mark("holdOn", s.hold === true);
  mark("holdOff", s.hold === false);
  const homedStr = String(s.homed || "");
  mark("enable", homedStr.includes("x") && homedStr.includes("y"));

  const edge = s.edge || {};
  const edgeView = (btnId, lampId, st) => {
    const btn = $(btnId);
    const lamp = $(lampId);
    const info = st || {};
    if (btn) {
      const on = !!info.enabled;
      btn.classList.toggle("green", on);
      btn.textContent = on ? "До датчика вперёд: вкл" : "До датчика вперёд";
    }
    if (lamp) {
      const seen = !!info.sensor;
      lamp.textContent = seen ? "датчик: сработал" : "датчик: свободен";
      lamp.className = "badge " + (seen ? "" : "ready");
    }
  };
  edgeView("convEdge", "convEdgeLamp", edge.conveyor);
  edgeView("actEdge", "actEdgeLamp", edge.actuator);

  const drv = (s.drivers) || {};
  const vnhLinear = drv.linear === "vnh3asp30";
  const vnhConv = drv.conveyor === "vnh3asp30";
  if ($("actEnOn")) {
    $("actEnOn").hidden = vnhLinear;
    $("actEnOff").hidden = vnhLinear;
    $("convEnOn").hidden = vnhConv;
    $("convEnOff").hidden = vnhConv;
  }

  const scn = s.scenario || {};
  const scnRunning = scn.state === "running";
  if ($("scnRun")) $("scnRun").disabled = scnRunning || state.busy;
  if ($("scnStop")) $("scnStop").disabled = !scnRunning;
  if ($("scnMsg")) {
    if (scnRunning) {
      setMsg("scnMsg", scn.message || "выполняется…", true);
    } else if (scn.state === "error") {
      setMsg("scnMsg", "Ошибка сценария: " + (scn.error || scn.message), false);
    } else if (scenarioState.wasRunning) {
      // только что завершился/остановлен — показываем итог
      setMsg("scnMsg", scn.message || "сценарий завершён", true);
    }
  }
  scenarioState.wasRunning = scnRunning;

  if (state.restartPending) {
    state.restartPending = false;
    log("Стек перезапущен — пульт на связи, можно работать.");
  } else if (!ready && s.state === "shutdown") {
    if (!state.warnedShutdown) {
      state.warnedShutdown = true;
      log("Klipper в shutdown: нажми «Перезапуск прошивки», затем «Разрешить движение».", true);
    }
  }
}

async function refresh() {
  try {
    const s = await api("/api/status");
    render(s);
  } catch (e) {
    log(e.message, true);
  }
}

async function jog(axis, sign, btn = null) {
  if (state.busy) return;
  if (!state.last || state.last.state !== "ready") {
    log("Klipper не готов: " + (state.last ? state.last.state : "нет данных"), true);
    return;
  }
  if (!state.last.homed) {
    log("Ось не хоумлена — нажми «Домой X/Y» или «Разрешить движение».", true);
    return;
  }
  setBusy(true);
  if (btn) btn.classList.add("green");
  const distance = sign * state.step;
  const speed = axis === "x" ? state.speedX : state.speedY;
  log(`G1 ${axis.toUpperCase()}${distance > 0 ? "+" : ""}${distance} @ ${speed} мм/с …`);
  try {
    const r = await api("/api/jog", {
      method: "POST",
      body: JSON.stringify({ axis, distance, speed }),
    });
    log(`ok · ${r.script} · X=${fmt(r.position.x)} Y=${fmt(r.position.y)}`);
  } catch (e) {
    log(e.message, true);
  } finally {
    if (btn) btn.classList.remove("green");
    setBusy(false);
    await refresh();
    syncChips();
  }
}


/* --------------------------------------------- пересчёт единиц X/Y */

async function loadCalibration() {
  try {
    const d = await api("/api/calibration");
    const axis = ($("calAxis") && $("calAxis").value) || "x";
    const info = (d.axes || {})[axis] || {};
    if ($("calCurrent")) {
      $("calCurrent").textContent = info.rotation_distance
        ? `сейчас rotation_distance = ${info.rotation_distance}, микрошагов ${info.microsteps}`
        : "не найдено в printer.cfg";
    }
  } catch (e) {
    if ($("calCurrent")) $("calCurrent").textContent = "ошибка: " + e.message;
  }
}

async function calibratePreview(apply = false) {
  const axis = $("calAxis").value;
  const commanded = Number($("calCommanded").value);
  const measured = Number($("calMeasured").value);
  if (!(commanded > 0) || !(measured > 0)) {
    setMsg("calMsg", "Нужны положительные «задано» и «измерено», мм", false);
    return;
  }
  try {
    const url = apply ? "/api/calibration/apply" : "/api/calibration/preview";
    const d = await api(url, {
      method: "POST",
      body: JSON.stringify({ axis, commanded, measured }),
    });
    const text =
      `${axis.toUpperCase()}: rotation_distance ${d.rotation_distance} → ${d.new_rotation_distance}` +
      ` (${d.steps_per_mm} → ${d.new_steps_per_mm} шаг/мм, поправка ×${d.correction}).` +
      (apply ? " Записано в printer.cfg, идёт перезапуск прошивки." : "");
    setMsg("calMsg", text, true);
    await loadCalibration();
  } catch (e) {
    setMsg("calMsg", "Ошибка: " + e.message, false);
  }
}

async function loadMoveSettings() {
  const msg = $("moveMsg");
  try {
    const r = await api("/api/jog/settings");
    $("setMoveX").value = r.move_x ?? 0;
    $("setMoveY").value = r.move_y ?? 0;
    if ($("setSpeedX")) $("setSpeedX").value = r.speed_x ?? 20;
    if ($("setSpeedY")) $("setSpeedY").value = r.speed_y ?? 10;
    if (!state.speedXTouched && Number.isFinite(Number(r.speed_x))) {
      state.speedX = Number(r.speed_x);
      $("speedX").value = state.speedX;
      $("speedXVal").textContent = state.speedX;
    }
    if (!state.speedYTouched && Number.isFinite(Number(r.speed_y))) {
      state.speedY = Number(r.speed_y);
      $("speedY").value = state.speedY;
      $("speedYVal").textContent = state.speedY;
    }
    syncSpeeds();
    // стартовые значения из config/jog.yaml сразу подставляются в поля движения
    // на главной; «трогаем» их, чтобы первый render не затёр их позицией
    [["x", r.move_x], ["y", r.move_y]].forEach(([axis, value]) => {
      const num = numEl(axis);
      const sl = sliderEl(axis);
      if (num) num.value = value ?? 0;
      if (sl) {
        const v = Number(value ?? 0);
        sl.value = String(Math.min(Math.max(v, Number(sl.min)), Number(sl.max)));
      }
      sliderTouched[axis] = true;
    });
    msg.classList.remove("err");
    msg.textContent = "Загружено из config/jog.yaml";
  } catch (e) {
    msg.classList.add("err");
    msg.textContent = e.message;
  }
}

async function saveMoveSettings() {
  const msg = $("moveMsg");
  const move_x = Number($("setMoveX").value);
  const move_y = Number($("setMoveY").value);
  const speed_x = Number($("setSpeedX").value);
  const speed_y = Number($("setSpeedY").value);
  if (!Number.isFinite(move_x) || !Number.isFinite(move_y)) {
    msg.classList.add("err");
    msg.textContent = "Нужны числа по X и Y";
    return;
  }
  try {
    const r = await api("/api/jog/settings", {
      method: "PUT",
      body: JSON.stringify({ move_x, move_y, speed_x, speed_y }),
    });
    [["x", r.move_x], ["y", r.move_y]].forEach(([axis, value]) => {
      const num = numEl(axis);
      const sl = sliderEl(axis);
      if (num) num.value = value;
      if (sl) sl.value = String(value);
      sliderTouched[axis] = true;
    });
    msg.classList.remove("err");
    msg.textContent =
      `Сохранено в ${r.path}: X ${r.move_x} мм / ${r.speed_x} мм/с, Y ${r.move_y} мм / ${r.speed_y} мм/с`;
  } catch (e) {
    msg.classList.add("err");
    msg.textContent = e.message;
  }
}

async function loadSpeeds() {
  try {
    const d = await api("/api/actuators");
    $("setSpeedLinear").value = d.speed_linear;
    $("setSpeedConveyor").value = d.speed_conveyor;
    setMsg("speedsMsg", `загружено: линейный ${d.speed_linear} %, конвейер ${d.speed_conveyor} %`, true);
    applyDefaultSpeeds(d.speed_linear, d.speed_conveyor);
  } catch (e) {
    setMsg("speedsMsg", "не прочитано: " + e.message, false);
  }
}

async function saveSpeeds() {
  const linear = Number($("setSpeedLinear").value);
  const conveyor = Number($("setSpeedConveyor").value);
  if (!(linear >= 0 && linear <= 100) || !(conveyor >= 0 && conveyor <= 100)) {
    setMsg("speedsMsg", "скорость должна быть 0…100 %", false);
    return;
  }
  try {
    const d = await api("/api/actuators", {
      method: "PUT",
      body: JSON.stringify({ speed_linear: linear, speed_conveyor: conveyor }),
    });
    setMsg("speedsMsg", `ОК, сохранено: линейный ${d.speed_linear} %, конвейер ${d.speed_conveyor} %`, true);
    state.speedTouched = false;
    applyDefaultSpeeds(d.speed_linear, d.speed_conveyor);
  } catch (e) {
    setMsg("speedsMsg", "Ошибка: " + e.message, false);
  }
}

function applyDefaultSpeeds(linear, conveyor) {
  if (linear !== undefined && !state.speedTouched) {
    $("actSpeed").value = linear;
    $("actSpeedVal").textContent = linear;
  }
  if (conveyor !== undefined && !state.speedTouched) {
    $("convSpeed").value = conveyor;
    $("convSpeedVal").textContent = conveyor;
  }
}

/* --------------------------------------------------------- позиции X/Y */

const sliderIds = { x: "slideX", y: "slideY" };
const numIds = { x: "customX", y: "customY" };
const sliderTouched = { x: false, y: false };

function sliderEl(axis) {
  return $(sliderIds[axis]);
}

function numEl(axis) {
  return $(numIds[axis]);
}

function syncSlider(axis, range, position) {
  const sl = sliderEl(axis);
  if (!sl) return;
  if (range) {
    sl.min = String(range[0]);
    sl.max = String(range[1]);
    const lim = $(axis === "x" ? "axisLimX" : "axisLimY");
    if (lim) lim.textContent = `${fmt(range[0])}…${fmt(range[1])} мм`;
  }
  sl.disabled = !state.last || state.last.state !== "ready" || state.busy;
  if (!sliderTouched[axis]) {
    const lo = Number(sl.min);
    const hi = Number(sl.max);
    const value = Math.min(Math.max(Number(position), lo), hi);
    sl.value = String(value);
    const num = numEl(axis);
    if (num && document.activeElement !== num) num.value = String(value);
  }
}

function onSliderInput(axis) {
  const sl = sliderEl(axis);
  if (!sl) return;
  sliderTouched[axis] = true;
  const num = numEl(axis);
  if (num) num.value = sl.value;
}

function onNumInput(axis) {
  const num = numEl(axis);
  const sl = sliderEl(axis);
  if (!num || !sl) return;
  const v = Number(num.value);
  if (!Number.isFinite(v)) return;
  sliderTouched[axis] = true;
  sl.value = String(Math.min(Math.max(v, Number(sl.min)), Number(sl.max)));
}

function targetOf(axis) {
  const num = numEl(axis);
  const sl = sliderEl(axis);
  const raw = num && num.value !== "" ? Number(num.value) : Number(sl.value);
  return Number.isFinite(raw) ? raw : Number(sl.value);
}

function setMsg(id, text, ok = true) {
  const el = $(id);
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("ok", !!ok);
}

async function loadActuators() {
  try {
    const d = await api("/api/actuators");
    $("drvLinear").value = d.linear;
    $("drvConveyor").value = d.conveyor;
    if ($("edgeResume") && d.edge_resume) $("edgeResume").value = d.edge_resume;
    if ($("edgeResumeLinear") && d.edge_resume_linear) {
      $("edgeResumeLinear").value = d.edge_resume_linear;
    }
    if (d.speed_linear !== undefined) {
      $("setSpeedLinear").value = d.speed_linear;
      $("setSpeedConveyor").value = d.speed_conveyor;
      applyDefaultSpeeds(d.speed_linear, d.speed_conveyor);
    }
  } catch (e) {
    setMsg("drvMsg", "не прочитан actuators.yaml: " + e.message, false);
  }
}

async function saveActuators() {
  try {
    const d = await api("/api/actuators", {
      method: "PUT",
      body: JSON.stringify({ linear: $("drvLinear").value, conveyor: $("drvConveyor").value }),
    });
    setMsg(
      "drvMsg",
      `ОК, сохранено: линейный — ${d.linear}, конвейер — ${d.conveyor}. ` +
        "Дальше «Применить к Klipper»: пересоберёт actuators.cfg и перезапустит прошивку.",
      true,
    );
  } catch (e) {
    $("drvMsg").textContent = e.message;
  }
}

async function applyActuators() {
  const btn = $("drvApply");
  btn.disabled = true;
  setMsg("drvMsg", "Применяю: пересобираю actuators.cfg и перезапускаю прошивку…", true);
  try {
    const d = await api("/api/actuators/apply", { method: "POST" });
    const ok = d.state === "ready";
    setMsg(
      "drvMsg",
      `${ok ? "ОК, применено" : "Применено, но Klipper не готов"}: ` +
        `линейный — ${d.linear}, конвейер — ${d.conveyor}; ` +
        `actuators.cfg пересобран, перезапуск прошивки — ${d.firmware_restart}, ` +
        `состояние Klipper: ${d.state}.`,
      ok,
    );
  } catch (e) {
    setMsg("drvMsg", "Ошибка: " + e.message, false);
  } finally {
    btn.disabled = false;
    await refresh();
  }
}

function renderDriverHints() {
  const linear = $("drvLinear").value;
  const conveyor = $("drvConveyor").value;
  const vnh = (v) => v === "vnh3asp30";
  const note = [];
  if (vnh(linear)) note.push("линейный — VNH3ASP30: EN-кнопки не работают");
  if (vnh(conveyor)) note.push("конвейер — VNH3ASP30: EN-кнопки не работают");
  if (note.length) setMsg("drvMsg", note.join("; ") + ".", false);
}

async function toggleEdge(device, title) {
  if (state.busy) return;
  if (!state.last || state.last.state !== "ready") {
    log("Klipper не готов: " + (state.last ? state.last.state : "нет данных"), true);
    return;
  }
  const cur = (state.last.edge || {})[device] || {};
  const enabled = !cur.enabled;
  setBusy(true);
  try {
    const r = await api("/api/edge", {
      method: "POST",
      body: JSON.stringify({ device, enabled }),
    });
    log(`${title}: режим «до датчика» ${r.enabled ? "включён" : "выключен"}`);
  } catch (e) {
    log(e.message, true);
  } finally {
    setBusy(false);
    await refresh();
  }
}

function conveyorEdge() {
  return toggleEdge("conveyor", "Конвейер");
}

function actuatorEdge() {
  return toggleEdge("actuator", "Захват");
}

async function saveEdgeResumeLinear() {
  try {
    const mode = $("edgeResumeLinear").value;
    const d = await api("/api/actuators", {
      method: "PUT",
      body: JSON.stringify({ edge_resume_linear: mode }),
    });
    setMsg(
      "edgeMsgLinear",
      `ОК, сохранено: после датчика — ${d.edge_resume_linear === "auto" ? "ехать автоматически" : "ждать команды"}.`,
      true,
    );
  } catch (e) {
    setMsg("edgeMsgLinear", "Ошибка: " + e.message, false);
  }
}

async function saveEdgeResume() {
  try {
    const mode = $("edgeResume").value;
    const d = await api("/api/actuators", {
      method: "PUT",
      body: JSON.stringify({ edge_resume: mode }),
    });
    setMsg(
      "edgeMsg",
      `ОК, сохранено: после датчика — ${d.edge_resume === "auto" ? "ехать автоматически" : "ждать команды"}.`,
      true,
    );
  } catch (e) {
    setMsg("edgeMsg", "Ошибка: " + e.message, false);
  }
}

async function setEn(device, enabled) {
  if (state.busy) return;
  if (!state.last || state.last.state !== "ready") {
    log("Klipper не готов: " + (state.last ? state.last.state : "нет данных"), true);
    return;
  }
  setBusy(true);
  try {
    const r = await api("/api/en", { method: "POST", body: JSON.stringify({ device, enabled }) });
    log(`${device === "conveyor" ? "Конвейер" : "Привод"}: EN ${enabled ? "вкл" : "выкл"} (${r.script})`);
  } catch (e) {
    log(e.message, true);
  } finally {
    setBusy(false);
    await refresh();
  }
}

function logClear() {
  const el = $("log");
  if (el) el.innerHTML = "";
  state.lastLog = "";
}

async function logCopy() {
  const el = $("log");
  const text = el ? Array.from(el.children).map((l) => l.textContent).join("\n") : "";
  try {
    await navigator.clipboard.writeText(text);
    log("Лог скопирован в буфер обмена.");
  } catch (e) {
    log("Не удалось скопировать: " + e.message, true);
  }
}

async function actuator(action, device = "actuator") {
  if (state.busy) return;
  if (!state.last || state.last.state !== "ready") {
    log("Klipper не готов: " + (state.last ? state.last.state : "нет данных"), true);
    return;
  }
  const isConv = device === "conveyor";
  const speed = Number(isConv ? $("convSpeed").value : $("actSpeed").value) / 100;
  setBusy(true);
  try {
    await api("/api/actuator", {
      method: "POST",
      body: JSON.stringify({ device, action, speed }),
    });
    const badge = $(isConv ? "convBadge" : "actBadge");
    badge.textContent = action === "forward" ? "вперёд" : action === "back" ? "назад" : "стоп";
    badge.className = "badge " + (action === "stop" ? "" : "ready");
    const en = $(isConv ? "convEnBadge" : "actEnBadge");
    en.textContent = action === "stop" ? "EN off" : "EN on";
    en.className = "badge " + (action === "stop" ? "" : "ready");
    log(`${isConv ? "Конвейер" : "Привод"}: ${action} · ${Math.round(speed * 100)}%`);
  } catch (e) {
    log(e.message, true);
  } finally {
    setBusy(false);
    await refresh();
  }
}

async function moveAxis(axis) {
  if (state.busy) return;
  if (!state.last || state.last.state !== "ready") {
    log("Klipper не готов: " + (state.last ? state.last.state : "нет данных"), true);
    return;
  }
  if (!state.last.homed) {
    log("Ось не хоумлена — нажми «Домой X/Y» или «Разрешить движение».", true);
    return;
  }
  const target = targetOf(axis);
  const current = Number(state.last.position[axis]);
  const delta = target - current;
  const range = (state.last.limits || {})[axis];
  if (range && (target < range[0] || target > range[1])) {
    log(`${axis.toUpperCase()}: ${target} вне пределов ${range[0]}…${range[1]}`, true);
    return;
  }
  if (Math.abs(delta) < 1e-6) {
    log(`${axis.toUpperCase()} уже в позиции ${fmt(target)}`);
    return;
  }
  setBusy(true);
  const btn = axis === "x" ? $("moveX") : $("moveY");
  if (btn) btn.classList.add("green");
  const speedAxis = axis === "x" ? state.speedX : state.speedY;
  log(`G1 ${axis.toUpperCase()}${fmt(target)} @ ${speedAxis} мм/с …`);
  try {
    const r = await api("/api/jog", {
      method: "POST",
      body: JSON.stringify({ axis, distance: delta, speed: speedAxis }),
    });
    log(`ok · X=${fmt(r.position.x)} Y=${fmt(r.position.y)}`);
  } catch (e) {
    log(e.message, true);
  } finally {
    if (btn) btn.classList.remove("green");
    setBusy(false);
    await refresh();
  }
}

async function moveXY() {
  if (state.busy) return;
  if (!state.last || state.last.state !== "ready") {
    log("Klipper не готов: " + (state.last ? state.last.state : "нет данных"), true);
    return;
  }
  const homed = state.last.homed || "";
  if (!homed.includes("x") || !homed.includes("y")) {
    log("Для XY нужны обе оси — нажми «Домой XY».", true);
    return;
  }
  const tx = targetOf("x");
  const ty = targetOf("y");
  const dx = tx - Number(state.last.position.x);
  const dy = ty - Number(state.last.position.y);
  if (Math.abs(dx) < 1e-6 && Math.abs(dy) < 1e-6) {
    log("Уже в выбранной позиции");
    return;
  }
  setBusy(true);
  const xyBtn = $("moveXY");
  if (xyBtn) xyBtn.classList.add("green");
  const speedXY = Math.min(state.speedX, state.speedY);
  log(`G1 X${fmt(tx)} Y${fmt(ty)} @ ${speedXY} мм/с …`);
  try {
    const r = await api("/api/move_xy", {
      method: "POST",
      body: JSON.stringify({ dx, dy, speed: speedXY }),
    });
    log(`ok · X=${fmt(r.position.x)} Y=${fmt(r.position.y)}`);
  } catch (e) {
    log(e.message, true);
  } finally {
    if (xyBtn) xyBtn.classList.remove("green");
    setBusy(false);
    await refresh();
  }
}

async function homeAxis(axis) {
  if (state.busy) return;
  if (!state.last || state.last.state !== "ready") {
    log("Klipper не готов: " + (state.last ? state.last.state : "нет данных"), true);
    return;
  }
  setBusy(true);
  log(`G28 ${axis.toUpperCase()} — хоуминг по концевику…`);
  try {
    const r = await api("/api/home", {
      method: "POST",
      body: JSON.stringify({ axis }),
    });
    const p = r.position;
    log(`ok · ${r.script} · X=${fmt(p.x)} Y=${fmt(p.y)} Z=${fmt(p.z)}`);
  } catch (e) {
    log(e.message, true);
  } finally {
    setBusy(false);
    await refresh();
  }
}

async function setHold(enabled) {
  if (state.busy) return;
  setBusy(true);
  log(enabled ? "SET_STEPPER_ENABLE x/y/z · беру ток…" : "M18 · снимаю удержание…");
  try {
    const r = await api("/api/hold", {
      method: "POST",
      body: JSON.stringify({ enabled }),
    });
    log(`ok · ${r.script.split("\n").join(" · ")}`);
  } catch (e) {
    log(e.message, true);
  } finally {
    setBusy(false);
    await refresh();
  }
}


/* ----------------------------------------------------------- сценарий */

const scenarioState = {
  steps: [], commands: {}, loaded: false, library: {},
  slots: [], defaultSlot: "", appliedDefault: false, dirty: false,
};

function scnDecimals(cmd) {
  return ["pause", "speed_x", "speed_y"].includes(cmd) ? 0 : 1;
}

function applyStepDefaults(step) {
  const cmd = step.cmd;
  if ((cmd === "speed_x" || cmd === "speed_y") && step.value == null) step.value = 10;
  if ((cmd === "speed_conveyor" || cmd === "speed_actuator") && step.value == null) step.value = 15;
  if (cmd.startsWith("move_") && step.value == null) step.value = 0;
  if (cmd === "move_xy") {
    if (step.value == null) step.value = Number(state.last?.position?.x ?? 0);
    if (step.value2 == null) step.value2 = Number(state.last?.position?.y ?? 0);
  }
  if (cmd === "pause" && step.ms == null) step.ms = 1000;
  if (cmd === "cycle" && step.value == null) step.value = 1;
  if (cmd === "wait_sensor") {
    step.device = step.device || "conveyor";
    step.mode = step.mode || "on";
    if (step.ms == null) step.ms = 15000;
  }
  if (cmd === "edge_conveyor" || cmd === "edge_actuator") step.flag = step.flag || "on";
  if (cmd === "resume_conveyor" || cmd === "resume_actuator") step.mode = step.mode || "auto";
  if (cmd === "actuator_move" || cmd === "conveyor_move") step.dir = step.dir || "forward";
}

const SCENARIO_GROUPS = [
  "Домой",
  "Скорости",
  "Движение по координатам",
  "Приводы",
  "Режим «до датчика»",
  "Датчики",
  "Служебные",
];

function scenarioSelect(row, step, idx) {
  const sel = document.createElement("select");
  sel.className = "sel";
  const entries = Object.entries(scenarioState.commands);
  SCENARIO_GROUPS.forEach((groupName) => {
    const inGroup = entries.filter(([, info]) => (info.group || "Служебные") === groupName);
    if (!inGroup.length) return;
    const grp = document.createElement("optgroup");
    grp.label = groupName;
    inGroup.forEach(([key, info]) => {
      const opt = document.createElement("option");
      opt.value = key;
      opt.textContent = info.label;
      grp.appendChild(opt);
    });
    sel.appendChild(grp);
  });
  sel.value = step.cmd;
  sel.addEventListener("change", () => {
    step.cmd = sel.value;
    applyStepDefaults(step);
    renderScenarioRow(row, step, idx);
    scenarioDirty();
  });
  return sel;
}

function numberInput(value, step, placeholder) {
  const input = document.createElement("input");
  input.type = "number";
  input.className = "num";
  input.step = String(step);
  input.placeholder = placeholder;
  if (value !== null && value !== undefined) input.value = String(value);
  return input;
}

function stepToYaml(step) {
  const lines = [`- cmd: ${step.cmd}`];
  const add = (key, value) => {
    if (value === null || value === undefined || value === "") return;
    lines.push(`  ${key}: ${value}`);
  };
  add("value", step.value);
  add("value2", step.value2);
  add("dir", step.dir);
  add("flag", step.flag);
  add("mode", step.mode);
  add("device", step.device);
  add("ms", step.ms);
  if (step.text) lines.push(`  text: "${String(step.text).replace(/"/g, '\\"')}"`);
  if (step.note) lines.push(`  note: "${String(step.note).replace(/"/g, '\\"')}"`);
  return lines.join("\n");
}

async function copyScenarioStep(step) {
  const yamlText = stepToYaml(step);
  const label = (scenarioState.commands[step.cmd] || {}).label || step.cmd;
  try {
    await navigator.clipboard.writeText(yamlText);
    setMsg("scnMsg", `Скопировано: ${label}`, true);
  } catch (e) {
    setMsg("scnMsg", "Не удалось скопировать, текст: " + yamlText.replace(/\n/g, " | "), false);
  }
}

function renderScenarioRow(row, step, idx) {
  row.replaceChildren();
  const num = document.createElement("span");
  num.className = "scenario-num";
  num.textContent = String(idx + 1);
  row.appendChild(num);

  row.appendChild(scenarioSelect(row, step, idx));

  const copy = document.createElement("button");
  copy.className = "btn scenario-mini";
  copy.textContent = "⧉";
  copy.title = "Скопировать шаг в буфер обмена (YAML)";
  copy.addEventListener("click", () => copyScenarioStep(step));
  row.appendChild(copy);

  const params = document.createElement("div");
  params.className = "scenario-params";
  const info = scenarioState.commands[step.cmd] || { params: [] };
  const fields = info.params || [];

  if (fields.includes("value")) {
    const isCycle = step.cmd === "cycle";
    const isPercent = step.cmd === "speed_conveyor" || step.cmd === "speed_actuator";
    const input = numberInput(
      step.value,
      isCycle ? 1 : scnDecimals(step.cmd),
      isCycle ? "раз, 0 — ∞" : isPercent ? "% (по умолчанию из настроек)" : "мм",
    );
    if (isCycle) input.min = "0";
    input.addEventListener("input", () => { step.value = Number(input.value); scenarioDirty(); });
    params.appendChild(input);
  }
  if (fields.includes("value2")) {
    const input = numberInput(step.value2, 1, "Y, мм");
    input.addEventListener("input", () => { step.value2 = Number(input.value); scenarioDirty(); });
    params.appendChild(input);
  }
  if (fields.includes("dir")) {
    const sel = document.createElement("select");
    sel.className = "sel sel-small";
    ["forward", "back"].forEach((v) => {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = v === "forward" ? "вперёд" : "назад";
      sel.appendChild(o);
    });
    sel.value = step.dir === "back" ? "back" : "forward";
    sel.addEventListener("change", () => { step.dir = sel.value; scenarioDirty(); });
    params.appendChild(sel);
  }
  if (fields.includes("flag")) {
    const sel = document.createElement("select");
    sel.className = "sel sel-small";
    [["on", "включить"], ["off", "выключить"]].forEach(([v, label]) => {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = label;
      sel.appendChild(o);
    });
    sel.value = step.flag === "off" ? "off" : "on";
    sel.addEventListener("change", () => { step.flag = sel.value; scenarioDirty(); });
    params.appendChild(sel);
  }
  if (fields.includes("mode") && step.cmd !== "wait_sensor") {
    const sel = document.createElement("select");
    sel.className = "sel sel-small";
    [["auto", "ехать дальше"], ["manual", "ждать команды"]].forEach(([v, label]) => {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = label;
      sel.appendChild(o);
    });
    sel.value = step.mode === "manual" ? "manual" : "auto";
    sel.addEventListener("change", () => { step.mode = sel.value; scenarioDirty(); });
    params.appendChild(sel);
  }
  if (fields.includes("device")) {
    const sel = document.createElement("select");
    sel.className = "sel sel-small";
    [["conveyor", "конвейер"], ["actuator", "захват"]].forEach(([v, label]) => {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = label;
      sel.appendChild(o);
    });
    sel.value = step.device === "actuator" ? "actuator" : "conveyor";
    sel.addEventListener("change", () => { step.device = sel.value; scenarioDirty(); });
    params.appendChild(sel);
  }
  if (fields.includes("mode") && step.cmd === "wait_sensor") {
    const sel = document.createElement("select");
    sel.className = "sel sel-small";
    [["on", "срабатывания"], ["off", "освобождения"]].forEach(([v, label]) => {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = label;
      sel.appendChild(o);
    });
    sel.value = step.mode === "off" ? "off" : "on";
    sel.addEventListener("change", () => { step.mode = sel.value; scenarioDirty(); });
    params.appendChild(sel);
  }
  if (fields.includes("text")) {
    const input = document.createElement("input");
    input.type = "text";
    input.className = "num scn-text";
    input.placeholder = "например: G28 X или SET_PIN PIN=z_en VALUE=1";
    input.value = step.text || "";
    input.addEventListener("input", () => { step.text = input.value; scenarioDirty(); });
    params.appendChild(input);
  }
  if (fields.includes("ms")) {
    const input = numberInput(step.ms, 10, "мс");
    input.addEventListener("input", () => { step.ms = Number(input.value); scenarioDirty(); });
    params.appendChild(input);
  }
  row.appendChild(params);

  const note = document.createElement("input");
  note.type = "text";
  note.className = "num scn-note";
  note.placeholder = "комментарий";
  note.title = "Комментарий к шагу (сохраняется в сценарии)";
  note.value = step.note || "";
  note.addEventListener("input", () => { step.note = note.value; scenarioDirty(); });
  row.appendChild(note);

  const tools = document.createElement("div");
  tools.className = "scenario-tools";

  const insert = document.createElement("button");
  insert.className = "btn scenario-mini";
  insert.textContent = "+";
  insert.title = "Вставить шаг после этого";
  insert.addEventListener("click", () => {
    const fresh = { cmd: "pause", ms: 500 };
    applyStepDefaults(fresh);
    scenarioState.steps.splice(idx + 1, 0, fresh);
    renderScenario();
  });
  tools.appendChild(insert);

  const up = document.createElement("button");
  up.className = "btn scenario-mini";
  up.textContent = "↑";
  up.title = "Переместить шаг выше";
  up.disabled = idx === 0;
  up.addEventListener("click", () => {
    const [item] = scenarioState.steps.splice(idx, 1);
    scenarioState.steps.splice(idx - 1, 0, item);
    renderScenario();
  });
  tools.appendChild(up);

  row.appendChild(tools);

  const del = document.createElement("button");
  del.className = "btn red scenario-del";
  del.textContent = "Удалить";
  del.addEventListener("click", () => {
    scenarioState.steps.splice(idx, 1);
    renderScenario();
    scenarioDirty();
  });
  row.appendChild(del);
}

function renderScenario() {
  const box = $("scenarioRows");
  if (!box) return;
  box.replaceChildren();
  scenarioState.steps.forEach((step, idx) => {
    const row = document.createElement("div");
    row.className = "scenario-row";
    renderScenarioRow(row, step, idx);
    box.appendChild(row);
  });
  if (!scenarioState.steps.length) {
    const empty = document.createElement("div");
    empty.className = "actions-note";
    empty.textContent = "Пока пусто — нажми «Добавить шаг».";
    box.appendChild(empty);
  }
}

function renderScenarioLog(lines) {
  const box = $("scnLog");
  if (!box) return;
  const text = (lines || []).slice(-60).join("\n");
  if (box.textContent === text) return;
  box.textContent = text;
  box.scrollTop = box.scrollHeight;
}

function markScenarioStep(status) {
  const rows = document.querySelectorAll(".scenario-row");
  const idx = Number(status && status.index) || 0;
  const state = status && status.state;
  rows.forEach((row, i) => {
    row.classList.toggle("active", state === "running" && i + 1 === idx);
    row.classList.toggle("failed", state === "error" && i + 1 === idx);
  });
}

async function pollScenario() {
  try {
    const d = await api("/api/scenario");
    renderScenarioLog(d.log || []);
    markScenarioStep(d.status);
  } catch (e) {
    /* тихо: опрос не должен мешать */
  }
}

function startScenarioPoll() {
  stopScenarioPoll();
  pollScenario();
  state.scnTimer = setInterval(pollScenario, 1500);
}

function stopScenarioPoll() {
  if (state.scnTimer) clearInterval(state.scnTimer);
  state.scnTimer = null;
}

async function loadScenario() {
  try {
    const d = await api("/api/scenario");
    scenarioState.commands = d.commands || {};
    scenarioState.steps = d.steps || [];
    scenarioState.library = d.library || {};
    scenarioState.slots = (d.slots || Object.keys(scenarioState.library)).map(String);
    scenarioState.defaultSlot = d.default || "";
    scenarioState.openDefault = !!d.open_default;
    scenarioState.loaded = true;
    if ($("scnLibPath") && d.library_path) $("scnLibPath").textContent = d.library_path;
    renderScenarioSlots();
    renderScenario();
    renderScenarioTools();
    if ($("scnDefault")) $("scnDefault").value = scenarioState.defaultSlot || "";
    if (!scenarioState.appliedDefault && scenarioState.openDefault && scenarioState.defaultSlot) {
      scenarioState.appliedDefault = true;
      // показываем сценарий по умолчанию, НЕ перезаписывая рабочую копию
      await loadScenarioSlot(scenarioState.defaultSlot, true, false);
      return;
    }
    if ($("scnSlot")) $("scnSlot").value = "__current__";
    scenarioState.appliedDefault = true;
    setMsg("scnMsg", "Загружено шагов: " + scenarioState.steps.length, true);
    renderScenarioLog(d.log || []);
  } catch (e) {
    setMsg("scnMsg", "Ошибка загрузки: " + e.message, false);
  }
}

function renderScenarioTools() {
  const box = $("scnSaveAs");
  if (box) {
    box.replaceChildren();
    scenarioState.slots.forEach((slot) => {
      const btn = document.createElement("button");
      btn.className = "btn scenario-mini";
      btn.textContent = slot;
      btn.title = `Записать текущий список в сценарий ${slot}`;
      btn.addEventListener("click", () => saveScenarioAs(slot));
      box.appendChild(btn);
    });
  }
  const sel = $("scnDefault");
  if (sel) {
    const cur = sel.value;
    sel.replaceChildren();
    scenarioState.slots.forEach((slot) => {
      const info = scenarioState.library[slot];
      const o = document.createElement("option");
      o.value = slot;
      o.textContent = info ? `Сценарий ${slot}: ${info.title}` : `Сценарий ${slot}`;
      sel.appendChild(o);
    });
    const none = document.createElement("option");
    none.value = "";
    none.textContent = "не загружать (как есть)";
    sel.appendChild(none);
    sel.value = cur && (cur === "" || scenarioState.slots.includes(cur)) ? cur : scenarioState.defaultSlot || "";
  }
}

function renderScenarioSlots() {
  const sel = $("scnSlot");
  if (!sel) return;
  const current = sel.value || "1";
  sel.replaceChildren();
  scenarioState.slots.forEach((slot) => {
    const info = scenarioState.library[slot];
    const o = document.createElement("option");
    o.value = slot;
    o.textContent = info
      ? `Сценарий ${slot}: ${info.title} (${info.steps} шагов)`
      : `Сценарий ${slot}: пусто`;
    sel.appendChild(o);
  });
  const cur = document.createElement("option");
  cur.value = "__current__";
  cur.textContent = "рабочая копия (current.yaml)";
  sel.appendChild(cur);
  if (current === "__current__" || scenarioState.slots.includes(current)) sel.value = current;
}

async function saveScenarioDefault() {
  try {
    const value = $("scnDefault").value;
    const d = await api("/api/scenario/settings", {
      method: "POST",
      body: JSON.stringify({ default: value }),
    });
    scenarioState.defaultSlot = d.default;
    setMsg(
      "scnDefaultMsg",
      d.default
        ? `ОК, сохранено: при открытии вкладки грузится «Сценарий ${d.default}».`
        : "ОК, сохранено: вкладка открывается с текущим списком.",
      true,
    );
  } catch (e) {
    setMsg("scnDefaultMsg", "Ошибка: " + e.message, false);
  }
}

async function copyScenarioLog() {
  try {
    const d = await api("/api/scenario");
    const lines = d.log || [];
    if (!lines.length) {
      setMsg("scnMsg", "Лог сценария пуст", false);
      return;
    }
    await navigator.clipboard.writeText(lines.join("\n"));
    setMsg("scnMsg", `Скопировано строк лога: ${lines.length}`, true);
  } catch (e) {
    setMsg("scnMsg", "Не удалось скопировать: " + e.message, false);
  }
}

async function copyScenarioPath() {
  const path = ($("scnLibPath") && $("scnLibPath").textContent) || "config/scenarios";
  try {
    await navigator.clipboard.writeText(path);
    setMsg("scnMsg", "Путь скопирован: " + path, true);
  } catch (e) {
    setMsg("scnMsg", "Не удалось скопировать автоматически, путь: " + path, false);
  }
}

async function loadScenarioSlot(slotArg, quiet = false, save = true) {
  const slot = slotArg || $("scnSlot").value;
  if (slot === "__current__") {
    try {
      const d = await api("/api/scenario");
      scenarioState.steps = d.steps || [];
      renderScenario();
      scenarioState.dirty = false;
      setMsg("scnMsg", `Рабочая копия: шагов ${scenarioState.steps.length}`, true);
    } catch (e) {
      setMsg("scnMsg", "Ошибка: " + e.message, false);
    }
    return;
  }
  try {
    const d = await api("/api/scenario/load", {
      method: "POST",
      body: JSON.stringify({ slot, save }),
    });
    scenarioState.steps = d.steps || [];
    if ($("scnSlot")) $("scnSlot").value = slot;
    renderScenario();
    setMsg("scnMsg", `Загружен сценарий ${slot}: ${d.title}, шагов ${scenarioState.steps.length}`, true);
  } catch (e) {
    setMsg("scnMsg", "Ошибка загрузки: " + e.message, false);
  }
}

async function saveScenarioAs(slot) {
  try {
    const d = await api("/api/scenario/save_as", {
      method: "POST",
      body: JSON.stringify({ slot, steps: scenarioState.steps }),
    });
    scenarioState.library[slot] = { title: d.title, steps: (d.steps || []).length };
    renderScenarioSlots();
    scenarioState.dirty = false;
    setMsg("scnMsg", `Сохранено как сценарий ${slot}: ${d.title}, шагов ${(d.steps || []).length}`, true);
  } catch (e) {
    setMsg("scnMsg", "Ошибка сохранения: " + e.message, false);
  }
}

async function saveScenario() {
  try {
    const d = await api("/api/scenario", {
      method: "PUT",
      body: JSON.stringify({ steps: scenarioState.steps }),
    });
    scenarioState.dirty = false;
    setMsg("scnMsg", `ОК, сохранено шагов: ${d.steps.length}`, true);
  } catch (e) {
    setMsg("scnMsg", "Ошибка: " + e.message, false);
  }
}

async function runScenario() {
  try {
    const d = await api("/api/scenario/run", { method: "POST", body: "{}" });
    scenarioState.wasRunning = true;
    setMsg("scnMsg", `Пуск: шагов ${d.total}`, true);
  } catch (e) {
    setMsg("scnMsg", "Ошибка: " + e.message, false);
  }
}

async function stopScenario() {
  try {
    await api("/api/scenario/stop", { method: "POST", body: "{}" });
    scenarioState.wasRunning = true;   /* итог покажет ближайший render */
  } catch (e) {
    setMsg("scnMsg", "Ошибка: " + e.message, false);
  }
}

function scenarioDirty() {
  scenarioState.dirty = true;
  const el = $("scnMsg");
  if (el) el.textContent = "● есть несохранённые изменения — нажми «Сохранить» или «Сохранить как»";
}

function scenarioAdd() {
  const step = { cmd: "pause", ms: 1000 };
  applyStepDefaults(step);
  scenarioState.steps.push(step);
  renderScenario();
  scenarioDirty();
}

async function enableMotion() {
  if (state.busy) return;
  setBusy(true);
  try {
    const r = await api("/api/enable", { method: "POST", body: "{}" });
    log(`ok · ${r.script}`);
  } catch (e) {
    log(e.message, true);
  } finally {
    setBusy(false);
    await refresh();
  }
}

function setCfgMsg(msg, isErr = false) {
  const el = $("cfgMsg");
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle("err", !!isErr);
}

function confirmLeaveScenario() {
  if (!scenarioState.dirty) return true;
  return window.confirm("В сценарии есть несохранённые изменения. Уйти без сохранения?");
}

window.addEventListener("beforeunload", (e) => {
  if (scenarioState.dirty) {
    e.preventDefault();
    e.returnValue = "";
  }
});

function showTab(name) {
  if (name !== "scenario" && scenarioState.dirty && !confirmLeaveScenario()) return;
  document.querySelectorAll(".tab").forEach((t) =>
    t.classList.toggle("active", t.dataset.tab === name));
  $("tab-pult").hidden = name !== "pult";
  $("tab-cfg").hidden = name !== "cfg";
  $("tab-set").hidden = name !== "set";
  $("tab-scenario").hidden = name !== "scenario";
  if (name === "cfg" && !state.cfgLoaded) loadConfig();
  if (name === "set") loadCalibration();
  if ((name === "scenario" || name === "set") && !scenarioState.loaded) loadScenario();
  if (name !== "set") stopEsLive();
}

function renderPolarity() {
  const box = $("polList");
  if (!box) return;
  box.innerHTML = "";
  const modes = [
    ["high", "высокий", "Активный высокий: замыкание на + (4 В), пин без ^ и !"],
    ["low", "низкий", "Активный низкий без pull-up: NO на GND, пин !"],
    ["low_pullup", "низкий + pull-up", "Активный низкий с внутренним pull-up: пин ^!"],
  ];
  Object.entries(state.entries || {}).forEach(([key, entry]) => {
    const row = document.createElement("div");
    row.className = "pol-row";

    const name = document.createElement("span");
    name.className = "pol-name";
    name.textContent = entry.label || key;
    row.appendChild(name);

    const pin = document.createElement("span");
    pin.className = "pol-pin";
    pin.textContent = entry.pin || "";
    row.appendChild(pin);

    const chips = document.createElement("div");
    chips.className = "pol-chips";
    modes.forEach(([mode, label, tip]) => {
      const btn = document.createElement("button");
      btn.className = "chip" + (entry.mode === mode ? " active" : "");
      btn.textContent = label;
      btn.dataset.tip = tip;
      btn.addEventListener("click", () => {
        entry.mode = mode;
        renderPolarity();
      });
      chips.appendChild(btn);
    });
    row.appendChild(chips);

    const kind = document.createElement("span");
    kind.className = "pol-kind";
    kind.textContent = entry.stepper || (entry.button ? "button " + entry.button : "");
    row.appendChild(kind);

    box.appendChild(row);
  });
}

async function loadConfig() {
  setCfgMsg("Загружаю…");
  try {
    const r = await api("/api/config");
    state.entries = r.entries || {};
    $("cfgPath").textContent = r.path;
    $("xMax").value = r.x_max ?? "";
    $("yMax").value = r.y_max ?? "";
    renderPolarity();
    state.cfgLoaded = true;
    setCfgMsg("Загружено: " + r.path);
  } catch (e) {
    setCfgMsg(e.message, true);
  }
}

async function saveConfig() {
  const polarity = {};
  Object.entries(state.entries || {}).forEach(([key, entry]) => {
    polarity[key] = entry.mode;
  });
  const xMax = Number($("xMax").value);
  const yMax = Number($("yMax").value);
  if (!Number.isFinite(xMax) || xMax <= 0) {
    setCfgMsg("X max: нужно число больше 0", true);
    return;
  }
  if (!Number.isFinite(yMax) || yMax <= 0) {
    setCfgMsg("Y max: нужно число больше 0", true);
    return;
  }
  try {
    const r = await api("/api/config/polarity", {
      method: "PUT",
      body: JSON.stringify({ polarity, x_max: xMax, y_max: yMax }),
    });
    state.cfgLoaded = true;
    setCfgMsg("Сохранено в конфиг: " + r.path + " (старый — .bak). Дальше — «Применить к Klipper».");
  } catch (e) {
    setCfgMsg(e.message, true);
  }
}

async function applyConfig() {
  if (!confirm("Применить YAML: обновить endstop_pin в printer.cfg и пересобрать endstops.cfg?\nСтарые файлы сохранятся как .bak.")) return;
  try {
    const r = await api("/api/config/apply", { method: "POST" });
    const ch = r.changes && r.changes.length ? r.changes.join("; ") : "изменений в printer.cfg нет";
    setCfgMsg("Применено. " + ch + ". Перезапусти прошивку (или «Перезапуск стека»).");
    state.cfgLoaded = false;
  } catch (e) {
    setCfgMsg(e.message, true);
  }
}

async function restartStack() {
  if (!confirm("Перезапустить стек: ./scripts/3_pult_stop.sh + ./scripts/2_pult_start.sh?\nПульт пропадёт на 5–15 секунд, страница обновится сама.")) return;
  try {
    await api("/api/restart_stack", { method: "POST" });
    sessionStorage.setItem("stackRestartAt", String(Date.now()));
    log("Перезапуск стека… страница обновится сама, когда пульт поднимется.");
    state.restarting = true;
    $("restartStack").disabled = true;
    setTimeout(() => location.reload(), 15000);
  } catch (e) {
    log(e.message, true);
  }
}

async function readEndstops(quiet = false) {
  if (state.esBusy) return;
  state.esBusy = true;
  const box = $("esResult");
  const raw = $("esRaw");
  raw.className = "log";
  if (!quiet) raw.textContent = "Читаю…";
  try {
    const r = await api("/api/endstops");
    const frag = document.createDocumentFragment();
    (r.entries || []).forEach((entry) => {
      const row = document.createElement("div");
      row.className = "pol-row";

      const name = document.createElement("span");
      name.className = "pol-name";
      name.textContent = entry.label || entry.key;
      row.appendChild(name);

      const pin = document.createElement("span");
      pin.className = "pol-pin";
      pin.textContent = entry.pin || "";
      row.appendChild(pin);

      const chip = document.createElement("span");
      const on = ["TRIGGERED", "нажат"].includes(entry.state);
      chip.className = "es" + (on ? " on" : "");
      chip.textContent = esText(entry.state);
      row.appendChild(chip);

      const kind = document.createElement("span");
      kind.className = "pol-kind";
      kind.textContent = entry.kind === "button" ? "кнопка" : "stepper";
      row.appendChild(kind);

      if (entry.note) {
        const note = document.createElement("span");
        note.className = "pol-note";
        note.textContent = entry.note;
        row.appendChild(note);
      }

      frag.appendChild(row);
    });
    box.replaceChildren(frag);
    raw.textContent = (r.raw || "—") + "  ·  " + new Date().toLocaleTimeString();
    raw.classList.toggle("err", !r.ok);
  } catch (e) {
    raw.textContent = e.message;
    raw.classList.add("err");
  } finally {
    state.esBusy = false;
  }
}

function esLiveBadge(on) {
  const b = $("esLiveBadge");
  if (!b) return;
  b.textContent = on ? "цикл вкл" : "цикл выкл";
  b.className = "badge" + (on ? " ready" : "");
}

function startEsLive() {
  if (state.esTimer) return;
  state.esTimer = setInterval(() => readEndstops(true), 500);
  esLiveBadge(true);
  $("esRaw").textContent = "цикл: опрос каждые 0.5 с…";
  readEndstops(true);
}

function stopEsLive() {
  if (state.esTimer) {
    clearInterval(state.esTimer);
    state.esTimer = null;
  }
  esLiveBadge(false);
}

async function findXplus() {
  const el = $("findResult");
  el.className = "log";
  el.textContent = "Ищу X+: G28 X, затем шаги по 2 мм до срабатывания…";
  setBusy(true);
  try {
    const r = await api("/api/find_xplus", { method: "POST" });
    if (r.found) {
      el.textContent = `X+ найден на X=${r.position.toFixed(1)} мм (после G28 X, шаг 2 мм)`;
    } else {
      el.textContent = `X+ не сработал до ${r.x_plus.toFixed(0)} мм (X=${r.position.toFixed(1)})`;
      el.classList.add("err");
    }
  } catch (e) {
    el.textContent = e.message;
    el.classList.add("err");
  } finally {
    setBusy(false);
    await refresh();
  }
}

async function restartFirmware() {
  if (state.busy) return;
  setBusy(true);
  log("Перезапуск прошивки…");
  try {
    const r = await api("/api/restart", { method: "POST" });
    const extra = (r.restored && r.restored.length) ? " · " + r.restored.join(", ") : "";
    if (r.state === "ready") {
      log(`Прошивка перезапущена, Klipper готов${extra}.`);
    } else {
      log(`Перезапуск отправлен, но Klipper: ${r.state}. Проверь logs/klippy.log.`, true);
    }
  } catch (e) {
    log(e.message, true);
  } finally {
    setBusy(false);
    setTimeout(refresh, 800);
  }
}

async function emergencyStop() {
  // без подтверждения: стоп должен срабатывать мгновенно
  try {
    await api("/api/stop", { method: "POST" });
  } catch (e) {
    log("M112 не принят: " + e.message, true);
  }
  // предупреждение — уже после остановки
  log("M112: аварийный стоп выполнен. Станок стоит; для движения нужен «Перезапуск прошивки».", true);
  alert("АВАРИЙНЫЙ СТОП (M112) выполнен.\n\nСтанок остановлен.\nЧтобы снова двигаться — «Перезапуск прошивки», затем «Разрешить движение».");
  refresh();
}

function bind() {
  document.querySelectorAll("#steps .chip").forEach((c) =>
    c.addEventListener("click", () => {
      state.step = Number(c.dataset.step);
      localStorage.setItem("jog.step", state.step);
      syncChips();
    }));

  $("speedX").addEventListener("input", (e) => {
    state.speedX = Number(e.target.value);
    state.speedXTouched = true;
    localStorage.setItem("jog.speedX", state.speedX);
    $("speedXVal").textContent = state.speedX;
    syncSpeeds();
  });
  $("speedY").addEventListener("input", (e) => {
    state.speedY = Number(e.target.value);
    state.speedYTouched = true;
    localStorage.setItem("jog.speedY", state.speedY);
    $("speedYVal").textContent = state.speedY;
    syncSpeeds();
  });
  syncChips();

  ["x", "y"].forEach((axis) => {
    const sl = sliderEl(axis);
    const num = numEl(axis);
    if (sl) sl.addEventListener("input", () => onSliderInput(axis));
    if (num) num.addEventListener("input", () => onNumInput(axis));
  });
  $("moveX").addEventListener("click", () => moveAxis("x"));
  $("moveY").addEventListener("click", () => moveAxis("y"));
  $("stepXMinus").addEventListener("click", () => jog("x", -1, $("stepXMinus")));
  $("stepXPlus").addEventListener("click", () => jog("x", 1, $("stepXPlus")));
  $("stepYMinus").addEventListener("click", () => jog("y", -1, $("stepYMinus")));
  $("stepYPlus").addEventListener("click", () => jog("y", 1, $("stepYPlus")));
  $("moveXY").addEventListener("click", moveXY);
  $("actForward").addEventListener("click", () => actuator("forward"));
  $("actBack").addEventListener("click", () => actuator("back"));
  $("actStop").addEventListener("click", () => actuator("stop"));
  $("actSpeed").addEventListener("input", (e) => {
    $("actSpeedVal").textContent = e.target.value;
    state.speedTouched = true;
  });
  $("convForward").addEventListener("click", () => actuator("forward", "conveyor"));
  $("convBack").addEventListener("click", () => actuator("back", "conveyor"));
  $("convStop").addEventListener("click", () => actuator("stop", "conveyor"));
  $("convSpeed").addEventListener("input", (e) => {
    $("convSpeedVal").textContent = e.target.value;
    state.speedTouched = true;
  });
  $("actEnOn").addEventListener("click", () => setEn("actuator", true));
  $("actEnOff").addEventListener("click", () => setEn("actuator", false));
  $("convEdge").addEventListener("click", conveyorEdge);
  if ($("actEdge")) $("actEdge").addEventListener("click", actuatorEdge);
  $("convEnOn").addEventListener("click", () => setEn("conveyor", true));
  $("convEnOff").addEventListener("click", () => setEn("conveyor", false));
  $("drvSave").addEventListener("click", saveActuators);
  $("drvApply").addEventListener("click", applyActuators);
  $("drvReload").addEventListener("click", loadActuators);
  $("drvLinear").addEventListener("change", renderDriverHints);
  $("drvConveyor").addEventListener("change", renderDriverHints);
  $("edgeSave").addEventListener("click", saveEdgeResume);
  if ($("edgeSaveLinear")) $("edgeSaveLinear").addEventListener("click", saveEdgeResumeLinear);
  $("saveSpeeds").addEventListener("click", saveSpeeds);
  $("loadSpeeds").addEventListener("click", loadSpeeds);
  $("logClear").addEventListener("click", logClear);
  $("logCopy").addEventListener("click", logCopy);
  $("saveMove").addEventListener("click", saveMoveSettings);
  $("loadMove").addEventListener("click", loadMoveSettings);
  $("holdOn").addEventListener("click", () => setHold(true));
  $("holdOff").addEventListener("click", () => setHold(false));
  if ($("calPreview")) {
    $("calPreview").addEventListener("click", () => calibratePreview(false));
    $("calApply").addEventListener("click", () => calibratePreview(true));
    $("calAxis").addEventListener("change", loadCalibration);
    loadCalibration();
  }
  if ($("scnDefaultSave")) {
    $("scnDefaultSave").addEventListener("click", saveScenarioDefault);
  }
  if ($("scnAdd")) {
    $("scnAdd").addEventListener("click", scenarioAdd);
    $("scnSave").addEventListener("click", saveScenario);
    $("scnRun").addEventListener("click", runScenario);
    $("scnStop").addEventListener("click", stopScenario);
    $("scnLoad").addEventListener("click", loadScenarioSlot);
    if ($("scnCopyPath")) $("scnCopyPath").addEventListener("click", copyScenarioPath);
    if ($("scnCopyLog")) $("scnCopyLog").addEventListener("click", copyScenarioLog);
  }
  $("enable").addEventListener("click", enableMotion);
  $("homeX").addEventListener("click", () => homeAxis("x"));
  $("homeY").addEventListener("click", () => homeAxis("y"));
  $("homeXY").addEventListener("click", () => homeAxis("xy"));
  $("restart").addEventListener("click", restartFirmware);
  $("stop").addEventListener("click", emergencyStop);
  $("restartStack").addEventListener("click", restartStack);

  document.querySelectorAll(".tab").forEach((t) =>
    t.addEventListener("click", () => showTab(t.dataset.tab)));
  $("cfgSave").addEventListener("click", saveConfig);
  $("cfgReload").addEventListener("click", loadConfig);
  $("cfgApply").addEventListener("click", applyConfig);
  $("readEndstops").addEventListener("click", readEndstops);
  $("findXplus").addEventListener("click", findXplus);
  $("esLiveOn").addEventListener("click", startEsLive);
  $("esLiveOff").addEventListener("click", stopEsLive);

  document.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT") return;
    if (e.key === "ArrowLeft") { e.preventDefault(); jog("x", -1); }
    if (e.key === "ArrowRight") { e.preventDefault(); jog("x", 1); }
  });
}

/* раскладка адаптивная (см. style.css) — масштабирование через zoom не нужно */

const _restartAt = Number(sessionStorage.getItem("stackRestartAt") || "0");
if (_restartAt && Date.now() - _restartAt < 120000) {
  sessionStorage.removeItem("stackRestartAt");
  state.restartPending = true;
}

bind();
syncChips();
loadActuators();
loadMoveSettings();
loadScenario();   /* список сценариев нужен и в «Настройке» (по умолчанию) */
refresh();
setInterval(refresh, 600);
