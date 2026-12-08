"use strict";

/* ------------------------------------------------------------------ helpers */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

let state = null;
let paramsData = null;
let ws = null;
let wsRetryTimer = null;
let logLastId = 0;
let jogStep = 1;
let toastTimer = null;

const STATE_LABELS = {
  idle: "ГОТОВ",
  homing: "ХОУМИНГ",
  running: "ЦИКЛ",
  paused: "ПАУЗА",
  error: "ОШИБКА",
  estop: "E-STOP",
};

const STEP_ORDER = [
  "park", "wait_box", "approach", "insert", "lift", "transfer", "lower", "release", "return",
];
const STEP_LABELS = {
  park: "Парк",
  wait_box: "Ожидание коробки",
  approach: "Подход к ленте",
  insert: "Ввод вилки",
  lift: "Подъём / захват",
  transfer: "Перенос",
  lower: "Опускание на стол",
  release: "Освобождение",
  return: "Возврат в парк",
};

const P_FIELDS = [
  { g: "Геометрия коробки и вилки", path: "geometry.belt_z", label: "Лента над столом", unit: "мм", step: 1 },
  { g: "Геометрия коробки и вилки", path: "geometry.box_height", label: "Высота коробки", unit: "мм", step: 1 },
  { g: "Геометрия коробки и вилки", path: "geometry.box_base", label: "Сторона основания", unit: "мм", step: 1 },
  { g: "Геометрия коробки и вилки", path: "geometry.box_top", label: "Сторона верха", unit: "мм", step: 1 },
  { g: "Геометрия коробки и вилки", path: "geometry.fork_gap", label: "Просвет вилки G", unit: "мм", step: 0.5 },
  { g: "Геометрия коробки и вилки", path: "geometry.rod_diameter", label: "Диаметр штыря", unit: "мм", step: 0.5 },

  { g: "Точки захвата", path: "points.x_home", label: "X парковки", unit: "мм", step: 1, teach: true },
  { g: "Точки захвата", path: "points.x_pick", label: "X захвата", unit: "мм", step: 1, teach: true },
  { g: "Точки захвата", path: "points.x_drop", label: "X выкладки", unit: "мм", step: 1, teach: true },

  { g: "Высоты", path: "points.y_safe", label: "Y безопасная", unit: "мм", step: 1, teach: true },
  { g: "Высоты", path: "points.y_insert", label: "Y ввода", unit: "мм", step: 1, teach: true },
  { g: "Высоты", path: "points.y_lift", label: "Y подъёма", unit: "мм", step: 1, teach: true },
  { g: "Высоты", path: "points.y_place", label: "Y постановки", unit: "мм", step: 1, teach: true },
  { g: "Высоты", path: "points.y_release", label: "Y освобождения", unit: "мм", step: 1, teach: true },

  { g: "Скорости, мм/с", path: "speeds.x", label: "X перемещение", unit: "мм/с", step: 5 },
  { g: "Скорости, мм/с", path: "speeds.y", label: "Y перемещение", unit: "мм/с", step: 5 },
  { g: "Скорости, мм/с", path: "speeds.y_slow", label: "Y медленно (ввод/подъём)", unit: "мм/с", step: 1 },
  { g: "Скорости, мм/с", path: "speeds.belt", label: "Лента (стенд)", unit: "мм/с", step: 10 },

  { g: "Тайминги, с", path: "timings.belt_timeout", label: "Ожидание коробки", unit: "с", step: 1 },
  { g: "Тайминги, с", path: "timings.sensor_settle", label: "Пауза после датчика", unit: "с", step: 0.01 },
  { g: "Тайминги, с", path: "timings.actuator_timeout", label: "Таймаут линейника", unit: "с", step: 0.5 },
  { g: "Тайминги, с", path: "timings.sensor_poll", label: "Опрос датчиков", unit: "с", step: 0.01 },

  { g: "Пределы осей", path: "travel.x_min", label: "X минимум", unit: "мм", step: 1 },
  { g: "Пределы осей", path: "travel.x_max", label: "X максимум", unit: "мм", step: 1 },
  { g: "Пределы осей", path: "travel.y_min", label: "Y минимум", unit: "мм", step: 1 },
  { g: "Пределы осей", path: "travel.y_max", label: "Y максимум", unit: "мм", step: 1 },
];

/* ------------------------------------------------------------------ api */

function fmtError(payload) {
  if (!payload) return "Ошибка запроса";
  const d = payload.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) {
    return d
      .map((e) => {
        const loc = Array.isArray(e.loc) ? e.loc.filter((x) => x !== "body").join(".") : "";
        return (loc ? loc + ": " : "") + (e.msg || "неверное значение");
      })
      .join("; ");
  }
  return "Ошибка: " + JSON.stringify(payload);
}

async function api(path, opts = {}) {
  const res = await fetch("/api" + path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let payload = null;
    try {
      payload = await res.json();
    } catch (e) {
      /* not json */
    }
    throw new Error(fmtError(payload));
  }
  if (res.status === 204) return null;
  return res.json();
}

async function refreshState() {
  try {
    state = await api("/state");
    render();
  } catch (e) {
    /* WS переподключится */
  }
}

async function command(path, body, timeoutMs = 0) {
  try {
    const opts = { method: "POST" };
    if (body !== undefined) opts.body = JSON.stringify(body);
    const promise = api(path, opts);
    const res = await promise;
    if (res && res.message) toast(res.message, "ok");
  } catch (e) {
    toast(e.message, "err");
  }
  await refreshState();
}

function toast(msg, kind = "") {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast show " + kind;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    t.className = "toast " + kind;
  }, 3600);
}

/* ------------------------------------------------------------------ websocket */

function setWs(ok) {
  const b = $("#ws");
  b.textContent = ok ? "WS ●" : "WS ○";
  b.className = "badge " + (ok ? "ok" : "bad");
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  try {
    ws = new WebSocket(`${proto}://${location.host}/ws`);
  } catch (e) {
    scheduleWs();
    return;
  }
  ws.onopen = () => setWs(true);
  ws.onclose = () => {
    setWs(false);
    ws = null;
    scheduleWs();
  };
  ws.onerror = () => {
    try {
      ws.close();
    } catch (e) {
      /* ignore */
    }
  };
  ws.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch (e) {
      return;
    }
    if (msg.type === "state") {
      state = msg.data;
      render();
    }
  };
}

function scheduleWs() {
  clearTimeout(wsRetryTimer);
  wsRetryTimer = setTimeout(connectWS, 1500);
}

/* ------------------------------------------------------------------ svg scene */

const SC = { y0: -80, y1: 400, z0: -20, z1: 640, left: 48, top: 26, right: 424, bottom: 552 };
let S = 0.8;
let OX = 0;
let OY = 0;
let svgEls = {};

function X(y) {
  return OX + y * S;
}
function Y(z) {
  return OY - z * S;
}

function el(tag, attrs, parent) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}

function svgText(parent, x, y, str, opts = {}) {
  const t = el(
    "text",
    {
      x,
      y,
      fill: "#8a8784",
      "font-size": 9,
      "font-family": "ui-monospace, SFMono-Regular, Menlo, monospace",
      ...opts,
    },
    parent
  );
  t.textContent = str;
  return t;
}

function buildScene() {
  const svg = $("#scene");
  const w = SC.right - SC.left;
  const h = SC.bottom - SC.top;
  S = Math.min(w / (SC.y1 - SC.y0), h / (SC.z1 - SC.z0));
  OX = SC.left - SC.y0 * S;
  OY = SC.bottom + SC.z0 * S;
  svg.innerHTML = "";

  // фон — едва заметная шахматная доска, привет lichess
  const defs = el("defs", {}, svg);
  const pat = el("pattern", { id: "boardpat", width: 96, height: 96, patternUnits: "userSpaceOnUse" }, defs);
  el("rect", { width: 96, height: 96, fill: "#1b1a17" }, pat);
  el("rect", { width: 48, height: 48, fill: "#201e1b" }, pat);
  el("rect", { x: 48, y: 48, width: 48, height: 48, fill: "#201e1b" }, pat);
  el("rect", { x: 0, y: 0, width: 440, height: 580, fill: "url(#boardpat)" }, svg);

  // сетка
  const grid = el("g", { stroke: "#34312e", "stroke-width": 1 }, svg);
  for (let y = -80; y <= 400; y += 100) {
    el("line", { x1: X(y), y1: Y(0), x2: X(y), y2: Y(640) }, grid);
  }
  for (let z = 0; z <= 600; z += 100) {
    el("line", { x1: X(-80), y1: Y(z), x2: X(400), y2: Y(z) }, grid);
  }

  // оси
  svgText(svg, X(0), Y(-70), "0");
  for (let y = 100; y <= 400; y += 100) svgText(svg, X(y) - 10, Y(-70), String(y));
  svgText(svg, SC.right - 28, Y(-70), "Y, мм");
  for (let z = 100; z <= 600; z += 100) svgText(svg, 12, Y(z) + 3, String(z));

  // стол
  el(
    "rect",
    { x: X(-80), y: Y(0), width: (400 + 80) * S, height: 20, fill: "#2f2c29", stroke: "#4a4641" },
    svg
  );
  svgText(svg, X(-74), Y(0) + 14, "СТОЛ", { fill: "#9a9691" });

  // лента
  const belt = el("g", {}, svg);
  el(
    "rect",
    { x: X(-75), y: Y(400), width: 150 * S, height: Math.max(5, 8 * S), fill: "#12110f", stroke: "#4a4641" },
    belt
  );
  el("circle", { cx: X(-75), cy: Y(396), r: 5.5, fill: "#3d3a37", stroke: "#4a4641" }, belt);
  el("circle", { cx: X(75), cy: Y(396), r: 5.5, fill: "#3d3a37", stroke: "#4a4641" }, belt);
  svgText(belt, X(-74), Y(400) - 10, "ЛЕНТА 400", { fill: "#9a9691" });

  // зона выкладки (обновляется)
  const zone = el("g", { id: "zone" }, svg);
  svgEls.zoneLine = el(
    "line",
    { stroke: "#6b9bd2", "stroke-width": 1.2, "stroke-dasharray": "4 4", opacity: 0.65 },
    zone
  );
  svgEls.zoneText = svgText(zone, SC.right - 6, SC.top + 26, "выкладка", {
    fill: "#8fb0d6",
    "text-anchor": "end",
  });

  // центр ленты (обновляется)
  svgEls.centerLine = el(
    "line",
    { stroke: "#3d3a37", "stroke-width": 1, "stroke-dasharray": "2 6" },
    svg
  );

  // коробка на ленте/в вилке и уже поставленная на стол
  svgEls.box = el(
    "polygon",
    { fill: "rgba(181,136,99,0.22)", stroke: "#b58863", "stroke-width": 1.4, "stroke-linejoin": "round" },
    svg
  );
  svgEls.box2 = el(
    "polygon",
    { fill: "rgba(181,136,99,0.07)", stroke: "rgba(181,136,99,0.5)", "stroke-width": 1, "stroke-dasharray": "3 3", "stroke-linejoin": "round" },
    svg
  );

  // вилка
  const fork = el("g", { id: "fork" }, svg);
  svgEls.mast = el("line", { stroke: "#4a4641", "stroke-width": 2 }, fork);
  svgEls.carriage = el("rect", { rx: 4, fill: "#3d3a37", stroke: "#5a554f" }, fork);
  svgEls.bar = el("line", { stroke: "#cfcfcf", "stroke-width": 4, "stroke-linecap": "round" }, fork);
  svgEls.p1 = el("rect", { rx: 3, fill: "#e6e3df", stroke: "#f0efed", "stroke-width": 0.8 }, fork);
  svgEls.p2 = el("rect", { rx: 3, fill: "#e6e3df", stroke: "#f0efed", "stroke-width": 0.8 }, fork);
  svgEls.s2 = el("circle", { r: 3.5, fill: "#4a4641" }, fork);

  // S1
  svgEls.s1dot = el("circle", { cx: X(96), cy: Y(410), r: 4, fill: "#4a4641" }, svg);
  svgText(svg, X(104), Y(410) + 3, "S1");

  // подпись вилки
  svgEls.forkLabel = svgText(svg, 0, 0, "вилка", { fill: "#a8a5a1" });
}

function renderScene() {
  if (!svgEls.box) return;
  const st = state;
  if (!st) return;
  const p = paramsData && paramsData.params;
  const g = p ? p.geometry : { fork_gap: 124, box_base: 108, box_top: 132, box_height: 120 };
  const sim = st.sim;
  const fy = sim && sim.fork ? sim.fork.x : st.position.x;
  const fz = sim && sim.fork ? sim.fork.y : st.position.y;
  const gap = g.fork_gap;
  const half = gap / 2;

  // вилка
  const xl = X(fy - half);
  const xr = X(fy + half);
  const yz = Y(fz);
  const cw = 26;
  const ch = Math.max(14, 40 * S);
  const carTop = Y(fz + 45) - ch;
  svgEls.mast.setAttribute("x1", X(fy));
  svgEls.mast.setAttribute("y1", yz);
  svgEls.mast.setAttribute("x2", X(fy));
  svgEls.mast.setAttribute("y2", Math.max(SC.top, carTop - 8));
  svgEls.bar.setAttribute("x1", xl);
  svgEls.bar.setAttribute("y1", yz);
  svgEls.bar.setAttribute("x2", xr);
  svgEls.bar.setAttribute("y2", yz);
  const pw = 9;
  svgEls.p1.setAttribute("x", xl - pw / 2);
  svgEls.p1.setAttribute("y", yz - pw / 2);
  svgEls.p1.setAttribute("width", pw);
  svgEls.p1.setAttribute("height", pw);
  svgEls.p2.setAttribute("x", xr - pw / 2);
  svgEls.p2.setAttribute("y", yz - pw / 2);
  svgEls.p2.setAttribute("width", pw);
  svgEls.p2.setAttribute("height", pw);
  svgEls.carriage.setAttribute("x", X(fy) - cw / 2);
  svgEls.carriage.setAttribute("y", carTop);
  svgEls.carriage.setAttribute("width", cw);
  svgEls.carriage.setAttribute("height", ch);
  svgEls.s2.setAttribute("cx", X(fy));
  svgEls.s2.setAttribute("cy", yz);
  svgEls.s2.setAttribute("fill", st.sensors.s2 ? "#7fa650" : "#4a4641");
  svgEls.forkLabel.setAttribute("x", SC.right - 6);
  svgEls.forkLabel.setAttribute("y", SC.top + 12);
  svgEls.forkLabel.setAttribute("text-anchor", "end");
  svgEls.forkLabel.textContent = `вилка · G = ${gap.toFixed(1)} мм`;

  // зона выкладки и центр ленты
  const yDrop = p ? p.points.y_drop : 300;
  const yPick = p ? p.points.y_pick : 0;
  svgEls.zoneLine.setAttribute("x1", X(yDrop));
  svgEls.zoneLine.setAttribute("x2", X(yDrop));
  svgEls.zoneLine.setAttribute("y1", Y(0));
  svgEls.zoneLine.setAttribute("y2", Y(50));
  svgEls.zoneText.textContent = `выкладка · y = ${yDrop.toFixed(0)} мм`;
  svgEls.centerLine.setAttribute("x1", X(yPick));
  svgEls.centerLine.setAttribute("x2", X(yPick));
  svgEls.centerLine.setAttribute("y1", Y(0));
  svgEls.centerLine.setAttribute("y2", Y(430));

  // коробки
  const drawBox = (poly, b, held) => {
    if (!b || !b.state) {
      poly.style.display = "none";
      return;
    }
    const pts = [
      [b.y - g.box_base / 2, 0],
      [b.y + g.box_base / 2, 0],
      [b.y + g.box_top / 2, g.box_height],
      [b.y - g.box_top / 2, g.box_height],
    ]
      .map(([yy, zz]) => `${X(yy).toFixed(1)},${Y(b.z + zz).toFixed(1)}`)
      .join(" ");
    poly.setAttribute("points", pts);
    poly.style.display = "";
    if (held) { poly.setAttribute("stroke", "#f0d9b5"); poly.setAttribute("fill", "rgba(240,217,181,0.13)"); }
  };
  drawBox(svgEls.box, sim ? sim.box : null, true);
  drawBox(svgEls.box2, sim ? sim.placed_box : null, false);

  svgEls.s1dot.setAttribute("fill", st.sensors.s1 ? "#7fa650" : "#4a4641");
}

/* ------------------------------------------------------------------ steps / sensors / status */

function buildStepList() {
  const ol = $("#steps");
  ol.innerHTML = "";
  STEP_ORDER.forEach((key, i) => {
    const li = document.createElement("li");
    li.dataset.step = key;
    li.innerHTML = `<span class="idx">${i + 1}</span><span>${STEP_LABELS[key] || key}</span>`;
    ol.appendChild(li);
  });
}

function renderSteps() {
  if (!state) return;
  const idx = state.state === "running" || state.state === "paused" ? state.step_index : 0;
  $$("#steps li").forEach((li, i) => {
    li.className = "";
    if (idx && i + 1 < idx) li.classList.add("done");
    else if (idx && i + 1 === idx) li.classList.add("active");
  });
  const label = $("#step-label");
  if (state.step && idx) {
    label.textContent = `${idx}/${state.step_total} · ${STEP_LABELS[state.step] || state.step}`;
  } else {
    label.textContent = "—";
  }
}

function setSensor(id, on, alarm = false) {
  const el = $(id);
  el.classList.toggle("on", !!on && !alarm);
  el.classList.toggle("alarm", !!alarm);
}

function renderStatus() {
  if (!state) return;
  const st = state.state;
  const pill = $("#state");
  pill.textContent = STATE_LABELS[st] || st;
  pill.className = "state-pill " + st;

  const mode = $("#mode");
  mode.textContent = state.is_sim ? "SIM" : "HW";
  mode.className = "badge " + (state.is_sim ? "" : "hw");

  $("#counter").textContent = `готово ${state.counters.boxes_done} · ошибок ${state.counters.errors}`;
  $("#pos-x").textContent = Number(state.position.x).toFixed(1);
  $("#pos-y").textContent = Number(state.position.y).toFixed(1);
  const act = { front: "вперёд", back: "назад", unknown: "—" }[state.outputs.actuator] || "—";
  $("#pos-act").textContent = act;

  setSensor("#s-s1", state.sensors.s1);
  setSensor("#s-s2", state.sensors.s2);
  setSensor("#s-estop", false, state.state === "estop" || state.sensors.estop);

  const homed = $("#homed");
  homed.textContent = state.homed ? "дома" : "не дома";
  homed.style.color = state.homed ? "var(--green)" : "var(--amber)";

  const banner = $("#banner");
  if (state.error) {
    banner.textContent = state.error;
    banner.className = "banner";
  } else {
    banner.className = "banner hidden";
  }

  $("#scene-hint").textContent = state.is_sim ? "цифровой двойник" : "реальное железо";
}

/* ------------------------------------------------------------------ log */

function renderLog() {
  if (!state) return;
  const log = $("#log");
  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 48;
  let added = 0;
  for (const entry of state.logs || []) {
    if (entry.id <= logLastId) continue;
    logLastId = entry.id;
    const div = document.createElement("div");
    div.className = "entry " + entry.level;
    const t = new Date(entry.ts * 1000);
    const hh = String(t.getHours()).padStart(2, "0");
    const mm = String(t.getMinutes()).padStart(2, "0");
    const ss = String(t.getSeconds()).padStart(2, "0");
    div.innerHTML = `<span class="t">${hh}:${mm}:${ss}</span><span class="lvl">${entry.level}</span><span class="msg"></span>`;
    div.querySelector(".msg").textContent = entry.msg;
    log.appendChild(div);
    added++;
  }
  if (added && nearBottom) log.scrollTop = log.scrollHeight;
  $("#log-count").textContent = `${logLastId} записей`;
}

/* ------------------------------------------------------------------ params */

function getPath(obj, path) {
  return path.split(".").reduce((o, k) => (o == null ? o : o[k]), obj);
}
function setPath(obj, path, value) {
  const parts = path.split(".");
  let o = obj;
  for (let i = 0; i < parts.length - 1; i++) o = o[parts[i]];
  o[parts[parts.length - 1]] = value;
}

function fmtValue(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "";
  if (Math.abs(n) >= 100) return n.toFixed(0);
  if (Math.abs(n) >= 10) return String(Math.round(n * 10) / 10);
  return String(Math.round(n * 100) / 100);
}

function renderParams() {
  const form = $("#params-form");
  form.innerHTML = "";
  if (!paramsData) return;
  const groups = new Map();
  for (const f of P_FIELDS) {
    if (!groups.has(f.g)) groups.set(f.g, []);
    groups.get(f.g).push(f);
  }
  for (const [title, fields] of groups) {
    const fs = document.createElement("fieldset");
    const legend = document.createElement("legend");
    legend.textContent = title;
    fs.appendChild(legend);
    const wrap = document.createElement("div");
    wrap.className = "fields";
    for (const f of fields) {
      const value = getPath(paramsData.params, f.path);
      const div = document.createElement("div");
      div.className = "field";
      const label = document.createElement("label");
      label.textContent = f.label;
      label.setAttribute("for", "inp-" + f.path.replace(/\./g, "-"));
      const row = document.createElement("div");
      row.className = "row";
      const input = document.createElement("input");
      input.type = "number";
      input.step = String(f.step);
      input.value = fmtValue(value);
      input.id = "inp-" + f.path.replace(/\./g, "-");
      input.dataset.path = f.path;
      input.addEventListener("input", () => {
        $("#params-status").textContent = "есть несохранённые изменения";
        $("#btn-save").classList.add("primary");
      });
      row.appendChild(input);
      if (f.unit) {
        const unit = document.createElement("span");
        unit.className = "unit";
        unit.textContent = f.unit;
        row.appendChild(unit);
      }
      if (f.teach) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "teach";
        btn.textContent = "взять";
        btn.title = "Записать текущую позицию в эту точку";
        btn.addEventListener("click", () => teachPoint(f.path.split(".")[1]));
        row.appendChild(btn);
      }
      div.appendChild(label);
      div.appendChild(row);
      wrap.appendChild(div);
    }
    fs.appendChild(wrap);
    form.appendChild(fs);
  }
  $("#params-status").textContent = "";
}

function collectParams() {
  const out = JSON.parse(JSON.stringify(paramsData.params));
  $$("#params-form input[data-path]").forEach((inp) => {
    const v = Number(inp.value);
    if (Number.isFinite(v)) setPath(out, inp.dataset.path, v);
  });
  return out;
}

function renderDerived() {
  const host = $("#derived");
  const warnHost = $("#warnings");
  host.innerHTML = "";
  warnHost.innerHTML = "";
  if (!paramsData) return;
  const d = paramsData.derived;
  const tiles = [
    ["Высота зависания", `${d.h_hang.toFixed(1)} мм`],
    ["Центр масс", `${d.z_cg.toFixed(1)} мм`],
    ["Окно зазора", `${d.gap_min.toFixed(0)}…${d.gap_max.toFixed(0)}`],
  ];
  for (const [label, value] of tiles) {
    const div = document.createElement("div");
    div.className = "d";
    div.innerHTML = `<label></label><b></b>`;
    div.querySelector("label").textContent = label;
    div.querySelector("b").textContent = value;
    host.appendChild(div);
  }
  const lo = Math.min(d.gap_min, d.gap) - 20;
  const hi = Math.max(d.gap_max, d.gap) + 20;
  const pct = (v) => Math.max(0, Math.min(100, ((v - lo) / (hi - lo)) * 100));
  const bar = document.createElement("div");
  bar.className = "gap-bar";
  bar.innerHTML =
    `<div class="zone"></div><div class="mark"></div>` +
    `<span class="cap l">${lo.toFixed(0)}</span><span class="cap r">${hi.toFixed(0)}</span>`;
  const zone = bar.querySelector(".zone");
  zone.style.left = pct(d.gap_min) + "%";
  zone.style.width = Math.max(0, pct(d.gap_max) - pct(d.gap_min)) + "%";
  bar.querySelector(".mark").style.left = pct(d.gap) + "%";
  bar.title = `G = ${d.gap.toFixed(1)} мм; окно ${d.gap_min.toFixed(1)}…${d.gap_max.toFixed(1)} мм`;
  host.appendChild(bar);

  const warnings = paramsData.warnings || [];
  if (warnings.length === 0) {
    const ok = document.createElement("div");
    ok.className = "w";
    ok.style.borderColor = "#1d3a25";
    ok.style.background = "#0d1a12";
    ok.style.color = "#bfe8cc";
    ok.textContent = "Геометрия в норме: окно захвата и точка зависания сходятся.";
    warnHost.appendChild(ok);
  } else {
    for (const w of warnings) {
      const div = document.createElement("div");
      div.className = "w";
      div.textContent = w;
      warnHost.appendChild(div);
    }
  }
}

async function loadParams() {
  try {
    paramsData = await api("/params");
    renderParams();
    renderDerived();
  } catch (e) {
    toast(e.message, "err");
  }
}

async function saveParams() {
  if (!paramsData) return;
  try {
    const body = collectParams();
    const res = await api("/params", { method: "PUT", body: JSON.stringify(body) });
    paramsData = res;
    renderParams();
    renderDerived();
    renderScene();
    toast("Параметры сохранены", "ok");
  } catch (e) {
    toast(e.message, "err");
  }
}

async function resetParams() {
  try {
    paramsData = await api("/params/reset", { method: "POST" });
    renderParams();
    renderDerived();
    renderScene();
    toast("Параметры сброшены к умолчанию", "ok");
  } catch (e) {
    toast(e.message, "err");
  }
}

async function teachPoint(point) {
  try {
    const res = await api("/teach", { method: "POST", body: JSON.stringify({ point }) });
    paramsData = res;
    renderParams();
    renderDerived();
    toast(`Точка ${point} записана`, "ok");
  } catch (e) {
    toast(e.message, "err");
  }
}

/* ------------------------------------------------------------------ controls */

function renderControls() {
  if (!state) return;
  const st = state.state;
  const idle = st === "idle";
  const active = st === "running" || st === "paused";

  $("#btn-start").disabled = !(idle && state.homed);
  $("#btn-home").disabled = ["running", "paused", "homing", "estop"].includes(st);
  $("#btn-pause").disabled = !active;
  $("#btn-pause").textContent = st === "paused" ? "Продолжить" : "Пауза";
  $("#btn-stop").disabled = !active;
  $("#btn-reset").disabled = !(st === "error" || st === "estop");

  $$("[data-jog]").forEach((b) => (b.disabled = !idle));
  $$("#jog-steps .chip").forEach((c) => (c.disabled = !idle));
  $("#btn-belt-on").disabled = !idle;
  $("#btn-belt-off").disabled = !idle;
  $("#btn-act-ext").disabled = !idle;
  $("#btn-act-ret").disabled = !idle;
  $("#btn-act-stop").disabled = !idle;
  $("#btn-sim-load").disabled = !idle;
  $("#btn-sim-reset").disabled = !idle;
}

function renderSim() {
  if (!state) return;
  const panel = $("#sim-panel");
  panel.classList.toggle("hidden", !state.is_sim);
  if (!state.is_sim || !state.sim) return;
  const sim = state.sim;
  $("#sim-info").textContent =
    `в очереди: ${sim.boxes_left} · на столе: ${sim.placed} · масштаб ×${sim.scale.toFixed(1)}` +
    (sim.belt ? " · лента идёт" : "");
}

function render() {
  renderStatus();
  renderSteps();
  renderScene();
  renderLog();
  renderControls();
  renderSim();
}

/* ------------------------------------------------------------------ bindings */

function bind() {
  $("#btn-estop").addEventListener("click", () => command("/estop"));
  $("#btn-home").addEventListener("click", () => command("/home"));
  $("#btn-start").addEventListener("click", () => command("/cycle/start"));
  $("#btn-pause").addEventListener("click", () => {
    command(state && state.state === "paused" ? "/cycle/resume" : "/cycle/pause");
  });
  $("#btn-stop").addEventListener("click", () => command("/cycle/stop"));
  $("#btn-reset").addEventListener("click", () => command("/reset"));

  $$("[data-jog]").forEach((b) => {
    b.addEventListener("click", () => {
      const axis = b.dataset.jog;
      const dir = Number(b.dataset.dir);
      command("/jog", { axis, delta: dir * jogStep });
    });
  });
  $$("#jog-steps .chip").forEach((c) => {
    c.addEventListener("click", () => {
      jogStep = Number(c.dataset.step);
      $$("#jog-steps .chip").forEach((x) => x.classList.toggle("active", x === c));
    });
  });

  $("#btn-belt-on").addEventListener("click", () => command("/belt", { on: true }));
  $("#btn-belt-off").addEventListener("click", () => command("/belt", { on: false }));
  $("#btn-act-ext").addEventListener("click", () => command("/actuator", { action: "extend" }));
  $("#btn-act-ret").addEventListener("click", () => command("/actuator", { action: "retract" }));
  $("#btn-act-stop").addEventListener("click", () => command("/actuator", { action: "stop" }));

  $("#btn-sim-load").addEventListener("click", () => command("/sim", { action: "load" }));
  $("#btn-sim-reset").addEventListener("click", () => command("/sim", { action: "reset" }));

  $("#btn-save").addEventListener("click", (e) => {
    e.preventDefault();
    saveParams();
  });
  $("#btn-defaults").addEventListener("click", (e) => {
    e.preventDefault();
    resetParams();
  });
  $("#params-form").addEventListener("submit", (e) => {
    e.preventDefault();
    saveParams();
  });
}

/* ------------------------------------------------------------------ init */

async function init() {
  buildScene();
  buildStepList();
  bind();
  await loadParams();
  await refreshState();
  connectWS();
  setInterval(() => {
    if (ws && ws.readyState === 1) ws.send("ping");
  }, 5000);
}

document.addEventListener("DOMContentLoaded", init);
