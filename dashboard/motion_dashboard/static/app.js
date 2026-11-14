"use strict";
/* Дашборд Motion Logger: раз на секунду бере /api/state і малює лічильники, карту, графік і таблиці.
   Дані з лога вставляються лише через textContent (не innerHTML), щоб рядок лога не міг додати розмітку. */

// Пороги фільтра руху (README репозиторію, core/motion_defaults.h): вхід 0,03 g, вихід 0,015 g.
const THRESHOLD_ENTER_G = 0.03;
const THRESHOLD_EXIT_G = 0.015;
const POLL_MS = 1000;
const REASONS = {
  utc_far_from_clock: "час UTC з GPS не збігається з годинником Pi",
  outside_region: "позиція поза очікуваним регіоном",
  jump: "стрибок позиції швидше за 100 м/с",
};
const SOURCE_TEXT = {
  idle: "очікування", connecting: "підключення…", connected: "підключено", reconnecting: "перепідключення…",
  reading: "читання файлу", waiting: "чекаю файл", finished: "файл прочитано", stopped: "зупинено", error: "помилка",
};

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}
function fmtTime(ms) {
  const s = Math.floor(ms / 1000), m = Math.floor(s / 60);
  return m + ":" + String(s % 60).padStart(2, "0") + "." + String(Math.round(ms % 1000)).padStart(3, "0");
}
function fmtBytes(b) { return b < 1024 ? b + " Б" : b < 1048576 ? (b / 1024).toFixed(1) + " КБ" : (b / 1048576).toFixed(2) + " МБ"; }
function fmtNum(x, d) { return typeof x === "number" ? x.toFixed(d) : "—"; }

/* ---------- лічильники ---------- */
function renderTiles(c) {
  const tiles = [
    ["Подій", c.events_total, Object.entries(c.events).map(([k, v]) => k + " " + v).join(", ") || "—"],
    ["Рядків лога", c.lines, c.bad_lines ? "пошкоджених: " + c.bad_lines : "пошкоджених нема"],
    ["Швидкість запису", c.rate_lines_s.toFixed(1) + " р/с", fmtBytes(Math.round(c.rate_bytes_s)) + "/с, за 10 с"],
    ["Прийнято з лога", fmtBytes(c.bytes), c.duplicates ? "дублів відкинуто: " + c.duplicates : "дублів нема"],
    ["GPS-точок", c.gps_fix, "підозрілих: " + c.gps_suspicious + ", без фіксації: " + c.gps_nofix],
    ["Запусків плати", c.boots, "рядків open у логу"],
  ];
  const box = document.getElementById("tiles");
  box.replaceChildren(...tiles.map(([label, value, sub]) => {
    const t = el("div", "tile");
    t.append(el("div", "label", label), el("div", "value", String(value)), el("div", "sub", sub));
    return t;
  }));
}

/* ---------- стан джерела ---------- */
function renderStatus(snap, failed) {
  const dot = document.getElementById("status-dot"), text = document.getElementById("status-text");
  if (failed) { dot.className = "dot bad"; text.textContent = "Нема зв'язку з дашбордом"; return; }
  const s = snap.source;
  const cls = s.status === "connected" || s.status === "reading" || s.status === "finished" ? "ok"
            : s.status === "error" ? "bad" : "warn";
  dot.className = "dot " + cls;
  const label = s.kind === "ssh" ? "Pi по SSH" : s.kind === "file" ? "Файл" : "Джерело";
  text.textContent = label + ": " + (SOURCE_TEXT[s.status] || s.status) + (s.detail ? " · " + s.detail : "");
}

/* ---------- події ---------- */
function renderEvents(snap) {
  const body = document.querySelector("#events-table tbody");
  const rows = snap.events.slice(-30).reverse();
  document.getElementById("events-empty").hidden = rows.length > 0;
  body.replaceChildren(...rows.map((e) => {
    const tr = el("tr");
    const badge = el("span", "badge " + (["MOVE_START", "MOVE_STOP", "FREE_FALL", "IMPACT"].includes(e.event) ? e.event : "other"), e.event);
    const details = [];
    if (e.duration_ms !== undefined) details.push("тривалість " + e.duration_ms + " мс");
    if (e.magnitude_g !== undefined) details.push("модуль " + fmtNum(e.magnitude_g, 2) + " g");
    const tdBadge = el("td"); tdBadge.append(badge);
    tr.append(el("td", null, "#" + e.boot + " · " + fmtTime(e.t_ms)), tdBadge, el("td", "wrap", details.join(", ") || "—"));
    return tr;
  }));
}

/* ---------- графік (SVG без бібліотек) ---------- */
function svgEl(name, attrs, text) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  return e;
}
function renderChart(snap) {
  const svg = document.getElementById("chart"), note = document.getElementById("chart-note");
  const W = 600, H = 240, L = 44, R = 12, T = 12, B = 28;
  svg.replaceChildren();
  const pts = snap.accel.filter((p) => typeof p.avg_dev_g === "number");
  if (pts.length < 2) {
    svg.append(svgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle" }, "Даних про рух ще нема"));
    note.textContent = "";
    return;
  }
  const t0 = pts[0].t_ms, t1 = pts[pts.length - 1].t_ms;
  const maxY = Math.max(0.12, ...pts.map((p) => p.avg_dev_g)) * 1.1;
  const x = (t) => L + ((t - t0) / Math.max(1, t1 - t0)) * (W - L - R);
  const y = (g) => T + (1 - g / maxY) * (H - T - B);
  const css = getComputedStyle(document.documentElement);
  const color = (n) => css.getPropertyValue(n).trim();

  // смуги «рух: так»
  let runStart = null;
  const closeRun = (endT) => {
    if (runStart !== null) svg.append(svgEl("rect", { x: x(runStart), y: T, width: Math.max(1, x(endT) - x(runStart)), height: H - T - B, fill: color("--accent"), opacity: "0.12" }));
    runStart = null;
  };
  pts.forEach((p) => { if (p.moving) { if (runStart === null) runStart = p.t_ms; } else closeRun(p.t_ms); });
  closeRun(t1);

  // осі, сітка, пороги
  for (let i = 0; i <= 4; i++) {
    const g = (maxY * i) / 4;
    svg.append(svgEl("line", { x1: L, x2: W - R, y1: y(g), y2: y(g), stroke: color("--line"), "stroke-width": "1" }));
    svg.append(svgEl("text", { x: L - 6, y: y(g) + 4, "text-anchor": "end" }, g.toFixed(2)));
  }
  for (const [g, label] of [[THRESHOLD_ENTER_G, "вхід 0,03"], [THRESHOLD_EXIT_G, "вихід 0,015"]]) {
    svg.append(svgEl("line", { x1: L, x2: W - R, y1: y(g), y2: y(g), stroke: color("--warn"), "stroke-dasharray": "4 3", "stroke-width": "1" }));
    svg.append(svgEl("text", { x: W - R, y: y(g) - 3, "text-anchor": "end" }, label + " g"));
  }
  const step = Math.max(1, Math.ceil((t1 - t0) / 1000 / 8 / 5) * 5);
  for (let s = Math.ceil(t0 / 1000 / step) * step; s * 1000 <= t1; s += step) {
    svg.append(svgEl("text", { x: x(s * 1000), y: H - 10, "text-anchor": "middle" }, s + " с"));
  }
  svg.append(svgEl("text", { x: 4, y: 10 }, "g"));

  // крива
  svg.append(svgEl("polyline", { points: pts.map((p) => x(p.t_ms).toFixed(1) + "," + y(p.avg_dev_g).toFixed(1)).join(" "), fill: "none", stroke: color("--accent"), "stroke-width": "1.8" }));

  // події поточного запуску
  const evColor = { MOVE_START: "--ev-move", MOVE_STOP: "--ev-stop", FREE_FALL: "--ev-fall", IMPACT: "--ev-impact" };
  snap.events.filter((e) => e.boot === snap.boot.index && e.t_ms >= t0 && e.t_ms <= t1).forEach((e, i) => {
    const c = color(evColor[e.event] || "--muted");
    svg.append(svgEl("line", { x1: x(e.t_ms), x2: x(e.t_ms), y1: T, y2: H - B, stroke: c, "stroke-width": "1.5" }));
    // підписи сусідніх подій зсуваємо по висоті, щоб не накладались
    const right = x(e.t_ms) > W - 90;
    svg.append(svgEl("text", { x: x(e.t_ms) + (right ? -3 : 3), y: T + 10 + (i % 3) * 12, "text-anchor": right ? "end" : "start" }, e.event));
  });
  note.textContent = "Запуск #" + snap.boot.index + ": " + pts.length + " с, синя крива — середнє відхилення довжини вектора від повільного середнього, g; блідо-синя смуга — фільтр каже «рух».";
}

function renderSensors(snap) {
  const parts = [];
  const a = snap.accel2_last, g = snap.gyro_last;
  if (a && typeof a.x_g === "number") parts.push("ADXL345: |a| = " + Math.sqrt(a.x_g ** 2 + a.y_g ** 2 + a.z_g ** 2).toFixed(3) + " g");
  if (g) parts.push("гіроскоп MPU6050: " + [g.x_dps, g.y_dps, g.z_dps].map((v) => fmtNum(v, 2)).join(" / ") + " °/с, температура " + fmtNum(g.temp_c, 1) + " °C");
  document.getElementById("sensors-note").textContent = parts.join(" · ");
}

/* ---------- GPS: карта і таблиця ---------- */
const COLOR_MOVING = "#f0a050", COLOR_STILL = "#1f6feb";
const EVENT_COLORS = { MOVE_START: "#2e7d32", MOVE_STOP: "#6b7280", FREE_FALL: "#b54708", IMPACT: "#c62828" };
let map = null, validLayer = null, suspectLayer = null, eventLayer = null, lastValidCount = 0;
function initMap() {
  const note = document.getElementById("map-note");
  if (typeof L === "undefined") {
    document.getElementById("map").hidden = true;
    note.textContent = "Карта недоступна: бібліотека Leaflet не завантажилась (потрібен інтернет). Позиції дивись у таблиці нижче.";
    note.className = "note warn";
    return;
  }
  map = L.map("map", { zoomControl: true }).setView([50.45, 30.52], 5);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "&copy; OpenStreetMap" }).addTo(map);
  validLayer = L.layerGroup().addTo(map);
  suspectLayer = L.layerGroup().addTo(map);
  eventLayer = L.layerGroup().addTo(map);
}
function reasonsText(p) { return p.reasons.map((r) => REASONS[r] || r).join("; "); }
function renderGps(snap) {
  const valid = snap.gps.filter((p) => !p.suspicious), suspect = snap.gps.filter((p) => p.suspicious);
  const note = document.getElementById("map-note");
  if (map) {
    validLayer.clearLayers(); suspectLayer.clearLayers(); eventLayer.clearLayers();
    // трек ділимо на відрізки за станом: «рух» (помаранчевий) і «спокій» (синій); розрив понад 10 с чи інший запуск = нова лінія
    let run = [], runKey = null, prev = null;
    const flush = () => {
      if (run.length > 1) L.polyline(run, { color: runKey === true ? COLOR_MOVING : COLOR_STILL, weight: 3 }).addTo(validLayer);
      run = [];
    };
    valid.forEach((p) => {
      const key = p.moving === true;
      const contiguous = prev && p.boot === prev.boot && p.t_ms - prev.t_ms <= 10000;
      if (!contiguous) flush();
      else if (key !== runKey) { flush(); run = [[prev.lat, prev.lon]]; }  // нова лінія починається в кінці попередньої
      runKey = key; run.push([p.lat, p.lon]); prev = p;
    });
    flush();
    // події: маркер у місці найближчої GPS-точки
    snap.events.filter((e) => e.lat !== undefined).forEach((e) => {
      L.circleMarker([e.lat, e.lon], { radius: 7, color: EVENT_COLORS[e.event] || "#6b7280", fillColor: EVENT_COLORS[e.event] || "#6b7280", fillOpacity: 0.85, weight: 2 })
        .bindTooltip(e.event + " · #" + e.boot + " · " + fmtTime(e.t_ms) + (e.magnitude_g !== undefined ? " · " + fmtNum(e.magnitude_g, 2) + " g" : "")).addTo(eventLayer);
    });
    // підозрілі позиції не з'єднуємо лінією і не вважаємо справжнім треком
    suspect.forEach((p) => L.circleMarker([p.lat, p.lon], { radius: 6, color: "#c62828", fill: false, dashArray: "3 3", weight: 2 })
      .bindTooltip("Підозріла: " + reasonsText(p)).addTo(suspectLayer));
    map.invalidateSize();  // перший опит приходить до того, як контейнер карти отримав розмір
    if (valid.length && lastValidCount === 0) map.fitBounds(L.latLngBounds(valid.map((p) => [p.lat, p.lon])).pad(0.3), { maxZoom: 17 });
    lastValidCount = valid.length;
    if (!valid.length && suspect.length) map.fitBounds(L.latLngBounds(suspect.map((p) => [p.lat, p.lon])).pad(0.5), { maxZoom: 5 });
  }
  if (map) {
    note.className = suspect.length && !valid.length ? "note warn" : "note";
    note.textContent = !snap.gps.length ? "Позицій з фіксацією ще нема (без фіксації: " + snap.counters.gps_nofix + ")."
      : valid.length + " достовірних точок: синя лінія — фільтр руху каже «спокій», помаранчева — «рух»; кола на карті — події (зелене MOVE_START, сіре MOVE_STOP, помаранчеве FREE_FALL, червоне IMPACT)"
        + (suspect.length ? "; " + suspect.length + " підозрілих (червоні пунктирні кола, без лінії: сигнал, імовірно, підмінений)" : "") + ".";
  }
  const body = document.querySelector("#gps-table tbody");
  body.replaceChildren(...snap.gps.slice(-8).reverse().map((p) => {
    const tr = el("tr");
    const st = el("td", "wrap"); st.append(el("span", "badge " + (p.suspicious ? "suspicious" : "ok"), p.suspicious ? "підозріла" : "ок"));
    if (p.suspicious) st.append(" " + reasonsText(p));
    tr.append(el("td", null, "#" + p.boot + " · " + fmtTime(p.t_ms)), el("td", null, fmtNum(p.lat, 5)), el("td", null, fmtNum(p.lon, 5)), el("td", null, p.sats === undefined || p.sats === null ? "—" : String(p.sats)), st);
    return tr;
  }));
}

/* ---------- цикл опитування ---------- */
let busy = false;
async function poll() {
  if (busy) return;
  busy = true;
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const snap = await r.json();
    renderStatus(snap, false); renderTiles(snap.counters); renderEvents(snap); renderChart(snap); renderSensors(snap); renderGps(snap);
  } catch (err) {
    renderStatus(null, true);
  } finally {
    busy = false;
  }
}
initMap();
poll();
setInterval(poll, POLL_MS);
