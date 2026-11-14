"use strict";
/* Дашборд Motion Logger: розділи, опитування /api/state раз на секунду, карта, події, керування, сирі дані.
   «Рух» і 3D-плата живуть у views.js і board3d.js. Дані з лога вставляються лише через textContent. */
(function () {
  var U = window.UI, h = U.h, clear = U.clear, num = U.num, clock = U.clock, getJSON = U.getJSON;
  var KNOT = 0.514444;
  // Виміряно 14.11.2026 на платі: при 4–5 супутниках нерухома плата «їхала» зі швидкістю ≈ 1,8 м/с, позиція блукала в середньому на 39 м
  // (до 289 м); при ≥ 6 супутниках швидкість ≈ 0,7 м/с. Тому «точна» позиція це ≥ 6 супутників і hdop ≤ 3.
  var GOOD_SATS = 6, GOOD_HDOP = 3;
  var ICONS = {
    now: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
    motion: "M3 12h4l3-8 4 16 3-8h4",
    map: "M12 21s-6-5.2-6-10a6 6 0 1 1 12 0c0 4.8-6 10-6 10zM12 8.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
    events: "M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01",
    calib: "M12 3v4M12 17v4M3 12h4M17 12h4M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
    control: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
    raw: "M4 5h16v14H4zM4 10h16M10 5v14"
  };
  var TABS = [["now", "Зараз"], ["motion", "Рух"], ["map", "Карта"], ["events", "Події"], ["calib", "Калібр."], ["control", "Керування"], ["raw", "Сирі дані"]];
  var STATUS_TEXT = { idle: "очікування", connecting: "підключення…", connected: "підключено", reconnecting: "перепідключення…",
    reading: "читання файлу", waiting: "чекаю файл", finished: "файл прочитано", stopped: "зупинено", error: "помилка" };
  var REASONS = { utc_far_from_clock: "час UTC з GPS не збігається з годинником Pi", outside_region: "позиція поза очікуваним регіоном", jump: "стрибок позиції швидше за 100 м/с" };

  var snap = null, tab = "now", board = null, map = null, layers = {}, mapFitted = false, eventFilter = "all";
  var $ = function (id) { return document.getElementById(id); };

  // ---------------------------------------------------------------------------------- навігація
  function buildNav() {
    var nav = $("nav");
    TABS.forEach(function (t) {
      var ic = U.svg("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }); ic.appendChild(U.svg("path", { d: ICONS[t[0]] }));
      var b = h("button", { type: "button", "data-tab": t[0], onclick: function () { location.hash = t[0]; } });
      b.appendChild(ic); b.appendChild(h("span", { text: t[1] }));
      nav.appendChild(h("li", {}, b));
    });
  }
  function show(id) {
    if (!TABS.some(function (t) { return t[0] === id; })) id = "now";
    if (tab === "motion" && id !== "motion") window.MotionView.deactivate();
    tab = id;
    TABS.forEach(function (t) { $("view-" + t[0]).hidden = t[0] !== id; });
    Array.prototype.forEach.call($("nav").querySelectorAll("button"), function (b) {
      if (b.getAttribute("data-tab") === id) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
    if (id === "now") { board.redraw(); pollSeries(); }
    if (id === "motion") window.MotionView.activate();
    if (id === "map") { initMap(); pollMap(); }
    if (id === "events") renderEvents();
    if (id === "calib") renderCalib();
    if (id === "control") { Control.ready = false; Control.activate(); }
    if (id === "raw") { pollRaw(); renderCounters(); }
    renderState();
  }

  // ---------------------------------------------------------------------------------- «Зараз»
  function fact(label, value, sub, cls) {
    return h("div", {}, h("dt", { text: label }), h("dd", { "class": cls || "" }, value, sub ? h("small", { text: sub }) : null));
  }
  function hdopWord(v) { return v == null ? "" : v <= 2 ? "точність добра" : v <= 5 ? "точність середня" : "точність погана"; }

  function renderConn() {
    var dot = $("conn-dot"), text = $("conn-text");
    if (!snap) { dot.className = "dot bad"; text.textContent = "Нема зв'язку з дашбордом"; return; }
    var s = snap.source, cls = (s.status === "connected" || s.status === "reading" || s.status === "finished") ? "ok" : s.status === "error" ? "bad" : "warn";
    dot.className = "dot " + cls;
    text.textContent = (s.kind === "ssh" ? "Плата по SSH: " : s.kind === "file" ? "Файл: " : "Джерело: ") + (STATUS_TEXT[s.status] || s.status);
    $("conn").title = s.detail || "";
    $("rail-foot").textContent = snap.now_t_ms != null ? "Плата ввімкнена вже " + U.dur(snap.now_t_ms / 1000) : "";
  }

  // Поправка акселерометра з калібрування (якщо є): (сире − зміщення) · масштаб.
  function corrected(a2) {
    var c = snap && snap.calibration;
    if (!c) return [a2.x_g, a2.y_g, a2.z_g];
    return [(a2.x_g - c.accel_offset[0]) * c.accel_scale, (a2.y_g - c.accel_offset[1]) * c.accel_scale, (a2.z_g - c.accel_offset[2]) * c.accel_scale];
  }
  // У спокої одиничний відлік ADXL345 шумить на ±0,03 g (≈ 2°): без згладжування модель «тремтить». Згладжуємо
  // сильно, коли плата стоїть, і слабко, коли рухається.
  var upSmooth = null;
  function smoothUp(v, moving) {
    var k = moving ? 0.6 : 0.15;   // у спокої v вже середнє за 30 с, тож згладжуємо лише ступінчастість
    upSmooth = upSmooth ? [0, 1, 2].map(function (i) { return upSmooth[i] + (v[i] - upSmooth[i]) * k; }) : v.slice();
    return upSmooth;
  }

  // Коли сталась подія: у поточному запуску плати це «N хв тому» (за часом лога), в одному з попередніх — без точного часу,
  // бо годинник плати до синхронізації не показує справжній час.
  function eventAge(e) {
    if (!snap || snap.now_t_ms == null) return "";
    if (e.boot !== snap.boot.index) return "раніше, до перезапуску плати";
    var s = Math.max(0, (snap.now_t_ms - e.t_ms) / 1000);
    return s < 90 ? num(s, 0) + " с тому" : s < 5400 ? num(s / 60, 0) + " хв тому" : num(s / 3600, 1) + " год тому";
  }
  // Мітка часу події: сьогодні лише години, раніше з датою. Джерело часу (годинник плати, GPS, прибуття) у підказці.
  function eventClock(e) {
    if (e.wall_ms == null) return "";
    var d = new Date(e.wall_ms), now = new Date(), same = d.toDateString() === now.toDateString();
    var t = d.toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    return same ? t : d.toLocaleDateString("uk-UA", { day: "2-digit", month: "2-digit" }) + " " + t;
  }
  function eventText(e) {
    var parts = [];
    if (e.duration_ms != null) parts.push("тривав " + num(e.duration_ms / 1000, 1) + " с");
    if (e.peak_dev_g != null) parts.push("пік " + num(e.peak_dev_g, 3) + " g");
    if (e.magnitude_g != null) parts.push(num(e.magnitude_g, 2) + " g");
    if (e.event === "MOVE_STOP" && e.duration_ms != null && e.duration_ms < 2000) parts.push("короткий, схоже на дотик");
    return parts.join(" · ");
  }

  // Живий потік ≈ 30 Гц: вмикаємо лише на розділах, де є 3D-модель («Зараз», «Калібр.»), і лише коли вкладка видима.
  function syncLive() {
    var want = snap && snap.live && snap.live.enabled && !document.hidden && (tab === "now" || tab === "calib");
    window.LiveView.setCalibration(snap && snap.orientation ? snap.orientation : null);
    if (want) window.LiveView.start(); else if (window.LiveView.es) window.LiveView.stop();
  }

  function renderNow() {
    if (!snap) return;
    var a2 = snap.accel2_last, g = snap.gyro_last, ac = snap.accel_last, c = snap.counters;
    var stateEl = $("now-state"), sub = $("now-sub"), parts = [];
    var flowing = c.rate_lines_s > 0 || (snap.source.kind === "file" && snap.source.status === "finished");
    if (a2 && typeof a2.z_g === "number") {
      var mag = Math.hypot(a2.x_g, a2.y_g, a2.z_g), tilt = Math.acos(Math.max(-1, Math.min(1, a2.z_g / (mag || 1)))) * 180 / Math.PI;
      var still = snap.stillness && snap.stillness.still && !(ac && ac.moving), src = (still && snap.accel2_avg) ? snap.accel2_avg : a2;
      var sv = smoothUp(corrected(src), !still);
      if (!window.LiveView.active()) {   // без живого потоку: модель за 1 відліком на секунду з лога
        board.setPose(sv, undefined, false);
        mag = Math.hypot(sv[0], sv[1], sv[2]); tilt = Math.acos(Math.max(-1, Math.min(1, sv[2] / (mag || 1)))) * 180 / Math.PI;
        parts.push("нахил плати " + num(tilt, 1) + "°" + (still ? " (середнє за 30 с)" : ""));
      }
    }
    if (g && typeof g.x_dps === "number") {
      var b = snap.gyro_bias || [0, 0, 0];
      parts.push("обертання " + num(Math.hypot(g.x_dps - b[0], g.y_dps - b[1], g.z_dps - b[2]), 0) + " °/с");
    }
    var moving = ac && ac.moving;
    if (!snap.counters.lines) { stateEl.textContent = "Чекаю дані з плати…"; stateEl.className = "state"; }
    else if (!flowing) { stateEl.textContent = "Дані не надходять"; stateEl.className = "state"; parts.unshift("останній стан: " + (moving ? "рух" : "спокій")); }
    else if (moving) { stateEl.textContent = "Рухається"; stateEl.className = "state moving"; if (ac.avg_dev_g != null) parts.unshift("відхилення прискорення " + num(ac.avg_dev_g, 3) + " g"); }
    else {
      stateEl.textContent = snap.phase === "stopped" ? "Зупинилась після руху" : snap.phase === "waiting" ? "Стоїть, чекає першого руху" : "Стоїть";
      stateEl.className = "state still"; if (ac && ac.avg_dev_g != null) parts.unshift("відхилення прискорення " + num(ac.avg_dev_g, 3) + " g");
    }
    sub.textContent = parts.join(" · ");
    var leds = snap.phase === "moving" ? [false, true, false] : snap.phase === "stopped" ? [false, false, true] : [true, false, false];
    if (moving) leds = [false, true, false];
    board.setLeds(leds);
    $("now-leds").textContent = "Світлодіоди на моделі показують етап так само, як на платі: 1 — чекає першого руху, 2 — рух, 3 — після зупинки.";

    var gp = snap.gps_row_last, good = snap.gps_last_good, last = snap.gps_last, f = $("now-facts");
    var items = [];
    if (!gp) items.push(fact("GPS", "Даних ще нема", "модуль мовчить або запис без --gps", "warn"));
    else if (!gp.fix) items.push(fact("GPS", "Шукає супутники", "бачить " + (gp.sats == null ? 0 : gp.sats) + "; для позиції треба ≥ 4, для точної ≥ 6 під відкритим небом", "warn"));
    else if (last && last.suspicious) items.push(fact("GPS", "Підозріла позиція", last.reasons.map(function (r) { return REASONS[r] || r; }).join("; "), "bad"));
    else {
      var weak = (last.sats || 0) < GOOD_SATS || (last.hdop != null && last.hdop > GOOD_HDOP);
      items.push(fact("GPS", weak ? "Слабкий сигнал" : "Є позиція", (last.sats == null ? "?" : last.sats) + " супутн. · hdop " + num(last.hdop, 1) + " (" + hdopWord(last.hdop) + ")" +
        (last.speed_knots != null ? " · " + num(last.speed_knots * KNOT, 1) + " м/с" : "") +
        (weak ? ". Менше " + GOOD_SATS + " супутників: позиція й швидкість можуть «стрибати», навіть коли плата стоїть" : ""), weak ? "warn" : "ok"));
    }
    var evTxt = Object.keys(c.events).map(function (k) { return (U.EVENT_NAMES[k] || k) + " " + c.events[k]; }).join(", ");
    items.push(fact("Події", String(c.events_total), evTxt || "ще не було"));
    items.push(c.rate_lines_s > 40 ? fact("Запис", "Читаю історію…", "дашборд наздоганяє лог з плати") :
      fact("Запис", num(snap.rate_log_lines_s, 0) + " рядки/с", "за часом лога (accel, accel2, gyro, gps по одному на секунду); прочитано " + num(c.bytes / 1048576, 2) + " МБ"));
    var sl = snap.stillness;
    if (sl) items.push(fact("Датчики кажуть", sl.still ? "Стоїть" : "Рухається", sl.still ? "відхилення " + num(sl.dev_g, 3) + " g, обертання " + num(sl.gyro_peak_dps, 1) + " °/с" : sl.reasons.join("; "),
      sl.still === !(snap.accel_last && snap.accel_last.moving) ? "" : "warn"));
    if (g && g.temp_c != null) items.push(fact("Температура датчика", num(g.temp_c, 1) + " °C", "MPU6050"));
    items.push(fact("Лог", c.lines + " рядків", c.bad_lines ? "пошкоджених: " + c.bad_lines : "пошкоджених нема"));
    clear(f); items.forEach(function (i) { f.appendChild(i); });

    var feed = $("now-feed"); clear(feed);
    snap.events.slice(-6).reverse().forEach(function (e) {
      feed.appendChild(h("li", {}, h("span", { "class": "ev-dot", style: "background:" + (U.EVENT_COLORS[e.event] || "#8a95a5") }),
        h("span", {}, U.EVENT_NAMES[e.event] || e.event, h("span", { "class": "sub", text: [eventAge(e), eventText(e)].filter(Boolean).join(" · ") })),
        h("span", { "class": "when", title: e.wall_src || "", text: eventClock(e) || clock(e.t_ms) })));
    });
    if (!snap.events.length) feed.appendChild(h("li", {}, h("span"), h("span", { "class": "note", text: "Подій ще нема." }), h("span")));
  }

  function pollSeries() {
    if (tab !== "now") return Promise.resolve();
    return getJSON("/api/series?tail=300").then(function (s) {
      var pts = s.accel.filter(function (a) { return a.avg_dev_g != null; }).map(function (a) { return [(a.t_ms - s.accel[s.accel.length - 1].t_ms) / 1000, a.avg_dev_g]; });
      U.lineChart($("now-chart"), [{ points: pts, color: "#d98a00", fill: true }], { yMin: 0, yAtLeast: 0.05, hlines: [{ y: 0.03, label: "поріг руху 0,03 g", color: "#c8433a" }, { y: 0.015, label: "вихід 0,015 g", color: "#8a95a5" }], yFmt: function (v) { return num(v, 3); }, xFmt: function (v) { return num(Math.round(v / 60 * 10) / 10, 1) + " хв"; } });
      $("now-chart-note").textContent = "Висота лінії — наскільки різко рухалась плата за секунду (g). Шкала фіксована до порога руху: нерухома плата дає лінію біля нуля (≈ 0,002 g, шум датчика), а не «рух». Вище червоної лінії 0,03 g фільтр вважає, що почався рух.";
    }).catch(function () {});
  }

  // ---------------------------------------------------------------------------------- події
  function renderEvents() {
    if (!snap) return;
    var counts = snap.counters.events, chips = $("event-chips"); clear(chips);
    [["all", "Усі " + snap.counters.events_total]].concat(Object.keys(counts).map(function (k) { return [k, (U.EVENT_NAMES[k] || k) + " " + counts[k]]; })).forEach(function (c) {
      chips.appendChild(h("button", { type: "button", "class": "chip", "aria-pressed": eventFilter === c[0] ? "true" : "false", text: c[1], onclick: function () { eventFilter = c[0]; renderEvents(); } }));
    });
    var body = $("events-table").querySelector("tbody"); clear(body);
    var rows = snap.events.filter(function (e) { return eventFilter === "all" || e.event === eventFilter; }).slice().reverse();
    rows.slice(0, 200).forEach(function (e) {
      var det = [];
      var txt = eventText(e);
      if (txt) det.push(txt);
      if (e.lat != null) det.push("є позиція GPS");
      body.appendChild(h("tr", {}, h("td", { title: e.wall_src || "", text: eventClock(e) ? eventClock(e) + " · " + eventAge(e) : (e.boot === snap.boot.index ? eventAge(e) + " (" + clock(e.t_ms) + " від старту плати)" : "раніше, на " + clock(e.t_ms) + " від старту плати") }),
        h("td", {}, h("span", { "class": "ev-dot", style: "background:" + (U.EVENT_COLORS[e.event] || "#8a95a5") }), " " + (U.EVENT_NAMES[e.event] || e.event)),
        h("td", { text: det.join(" · ") || "—" })));
    });
    $("events-empty").hidden = rows.length > 0;
  }

  // ---------------------------------------------------------------------------------- карта
  var COLOR_MOVING = "#d98a00", COLOR_STILL = "#2f6db5";
  function initMap() {
    if (map || typeof L === "undefined") {
      if (typeof L === "undefined") { $("map").hidden = true; $("map-note").textContent = "Карта недоступна: бібліотека Leaflet не завантажилась (потрібен інтернет). Позиції дивись у таблиці."; }
      return;
    }
    map = L.map("map").setView([50.45, 30.52], 5);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "&copy; OpenStreetMap" }).addTo(map);
    layers.valid = L.layerGroup().addTo(map); layers.bad = L.layerGroup().addTo(map); layers.events = L.layerGroup().addTo(map);
    ["map-moving", "map-events", "map-bad", "map-good"].forEach(function (id) { $(id).addEventListener("change", function () { pollMap(); }); });
  }
  function pollMap() {
    if (tab !== "map") return Promise.resolve();
    return getJSON("/api/series").then(function (s) { renderMap(s); }).catch(function () {});
  }
  function fmtLL(v) { return v == null ? "—" : v.toFixed(5); }
  function renderMap(s) {
    var gps = s.gps, bad = gps.filter(function (p) { return p.suspicious; });
    var trusted = gps.filter(function (p) { return !p.suspicious; }), strict = $("map-good").checked;
    // Точні: достатньо супутників і мале hdop. Холодний старт NEO-6M першими хвилинами «блукає» навіть з фіксацією.
    var valid = strict ? trusted.filter(function (p) { return (p.sats || 0) >= GOOD_SATS && p.hdop != null && p.hdop <= GOOD_HDOP; }) : trusted;
    var byMotion = $("map-moving").checked, note = $("map-note");
    if (map) {
      Object.keys(layers).forEach(function (k) { layers[k].clearLayers(); });
      var run = [], key = null, prev = null;
      var flush = function () { if (run.length > 1) L.polyline(run, { color: byMotion ? (key ? COLOR_MOVING : COLOR_STILL) : COLOR_STILL, weight: 3 }).addTo(layers.valid); run = []; };
      valid.forEach(function (p) {
        var k = p.moving === true, contiguous = prev && p.t_ms - prev.t_ms <= 10000;
        if (!contiguous) flush(); else if (k !== key) { flush(); run = [[prev.lat, prev.lon]]; }
        key = k; run.push([p.lat, p.lon]); prev = p;
      });
      flush();
      if (valid.length) { var l = valid[valid.length - 1]; L.circleMarker([l.lat, l.lon], { radius: 6, color: "#121a27", fillColor: "#fff", fillOpacity: 1, weight: 3 }).bindTooltip("Остання позиція").addTo(layers.valid); }
      if ($("map-events").checked && snap) snap.events.filter(function (e) { return e.lat != null && e.boot === s.boot; }).forEach(function (e) {
        var c = U.EVENT_COLORS[e.event] || "#8a95a5";
        L.circleMarker([e.lat, e.lon], { radius: 7, color: c, fillColor: c, fillOpacity: .85, weight: 2 })
          .bindTooltip((U.EVENT_NAMES[e.event] || e.event) + " · " + clock(e.t_ms)).addTo(layers.events);
      });
      if ($("map-bad").checked) bad.forEach(function (p) {
        L.circleMarker([p.lat, p.lon], { radius: 6, color: "#c8433a", fill: false, dashArray: "3 3", weight: 2 }).bindTooltip("Підозріла: " + p.reasons.map(function (r) { return REASONS[r] || r; }).join("; ")).addTo(layers.bad);
      });
      map.invalidateSize();
      if (valid.length && !mapFitted) { map.fitBounds(L.latLngBounds(valid.map(function (p) { return [p.lat, p.lon]; })).pad(.3), { maxZoom: 18 }); mapFitted = true; }
    }
    note.textContent = !gps.length ? "Позицій з фіксацією ще нема." :
      valid.length + " точок на карті" + (strict && trusted.length > valid.length ? " (ще " + (trusted.length - valid.length) + " неточних сховано прапорцем вище)" : "") + ". Помаранчева лінія: плата рухалась, синя: стояла" + (bad.length ? "; " + bad.length + " підозрілих (їх можна показати прапорцем вище)." : ".");
    var body = $("gps-table").querySelector("tbody"); clear(body);
    gps.slice(-8).reverse().forEach(function (p) {
      body.appendChild(h("tr", { "class": p.suspicious ? "suspicious" : "" }, h("td", { text: "№" + p.boot + " · " + clock(p.t_ms) }), h("td", { text: fmtLL(p.lat) }), h("td", { text: fmtLL(p.lon) }),
        h("td", { text: p.sats == null ? "—" : String(p.sats) }), h("td", { text: p.suspicious ? "підозріла: " + p.reasons.map(function (r) { return REASONS[r] || r; }).join("; ") : "ок" })));
    });
  }

  // ---------------------------------------------------------------------------------- сирі дані
  function pollRaw() {
    if (tab !== "raw") return Promise.resolve();
    return getJSON("/api/raw?limit=100&src=" + encodeURIComponent($("raw-src").value)).then(function (r) {
      var body = $("raw-table").querySelector("tbody"); clear(body);
      r.rows.forEach(function (row) {
        body.appendChild(h("tr", {}, h("td", { text: row.t_ms != null ? num(row.t_ms / 1000, 2) : "" }), h("td", { text: row.src }), h("td", { "class": "mono", text: JSON.stringify(row) })));
      });
      $("raw-count").textContent = "Показано " + r.rows.length + " останніх рядків";
    }).catch(function () {});
  }
  function renderCounters() {
    if (!snap) return;
    var c = snap.counters, f = $("raw-counters"); clear(f);
    [["Рядків прийнято", c.lines], ["Пошкоджених", c.bad_lines], ["Дублів відкинуто", c.duplicates], ["Обсяг", num(c.bytes / 1048576, 2) + " МБ"],
     ["Швидкість (за часом лога)", num(snap.rate_log_lines_s, 0) + " рядки/с"], ["GPS з позицією", c.gps_fix], ["GPS без позиції", c.gps_nofix], ["Запусків плати", c.boots]]
      .forEach(function (x) { f.appendChild(fact(x[0], String(x[1]))); });
  }

  // ---------------------------------------------------------------------------------- керування
  function confirmDialog(title, text, okLabel) {
    return new Promise(function (resolve) {
      var d = $("confirm"); $("confirm-title").textContent = title; $("confirm-text").textContent = text; $("confirm-ok").textContent = okLabel || "Підтвердити";
      d.addEventListener("close", function once() { d.removeEventListener("close", once); resolve(d.returnValue === "ok"); });
      if (d.showModal) d.showModal(); else resolve(window.confirm(text));
    });
  }
  function ctl(action, args) { return postJSON("/api/control/" + action, args); }
  function postJSON(url, args) {
    var token = document.querySelector('meta[name="dash-token"]').content;
    return fetch(url, { method: "POST", cache: "no-store", headers: { "Content-Type": "application/json", "X-Dash-Token": token }, body: JSON.stringify(args || {}) })
      .then(function (r) { return r.json().then(function (j) { j.http = r.status; return j; }); })   // код HTTP окремо: поле status зайняте станом майстра
      .catch(function () { return { ok: false, error: "Дашборд не відповідає." }; });
  }
  function say(id, ok, text) { var e = $(id); e.textContent = text; e.className = "result " + (ok ? "ok" : "bad"); }
  function busy(btn, p) { btn.disabled = true; return p.then(function (r) { btn.disabled = false; return r; }); }

  var Control = {
    timer: null, leds: [false, false, false],
    ready: false,
    activate: function () {
      if (!snap) return;
      this.ready = true;
      var on = snap && snap.control && snap.control.enabled;
      $("control-off").hidden = !!on; $("control-body").hidden = !on;
      if (!on) return;
      this.status(); this.nets();
      clearInterval(this.timer); this.timer = setInterval(function () { if (tab === "control" && !document.hidden) Control.status(); else if (tab !== "control") clearInterval(Control.timer); }, 15000);
    },
    status: function () {
      getJSON("/api/control/status").then(function (s) {
        var f = $("st-facts"); clear(f);
        var up = s.uptime_s;
        f.appendChild(fact("Wi-Fi", s.ssid || "не підключена", s.ssid ? (s.signal_dbm != null ? s.signal_dbm + " dBm · " : "") + (s.ip_wlan || "") : "", s.ssid ? "ok" : "bad"));
        f.appendChild(fact("Ethernet", s.ip_eth || "кабель не підключено"));
        f.appendChild(fact("Запис", s.logger === "running" ? "працює" : "зупинено", null, s.logger === "running" ? "ok" : "warn"));
        f.appendChild(fact("Світлодіоди", s.leds === "manual" ? "ручний режим" : "автоматично", s.leds === "manual" ? "запис зупинено, повернеться сам" : null, s.leds === "manual" ? "warn" : ""));
        f.appendChild(fact("Процесор", s.temp_c != null ? num(s.temp_c, 1) + " °C" : "—", s.kernel ? "ядро " + s.kernel : null));
        f.appendChild(fact("Працює вже", up != null ? U.dur(up) : "—"));
        f.appendChild(fact("Розділ даних", s.data_used_pct || "—", s.log_total_bytes != null ? "усі файли лога " + num(s.log_total_bytes / 1048576, 1) + " МБ" : (s.log_bytes != null ? "лог " + num(s.log_bytes / 1048576, 1) + " МБ" : null)));
        Control.logStatus(s);
        Control.wgStatus(s);
      }).catch(function (e) { var f = $("st-facts"); clear(f); f.appendChild(fact("Стан плати", "недоступний", e.message, "bad")); });
    },
    wgStatus: function (s) {
      var f = $("wg-facts"); clear(f);
      var age = s.wg_handshake_age_s;
      if (s.wg_state === "up" && age != null && age <= 180) f.appendChild(fact("Тунель", "Працює", "handshake " + U.dur(age) + " тому", "ok"));
      else if (s.wg_state === "up") f.appendChild(fact("Тунель", "Піднятий, зв'язку з сервером нема", age != null ? "останній handshake " + U.dur(age) + " тому" : "handshake ще не було: нема інтернету чи не синхронізований годинник плати", "warn"));
      else if (s.wg_state === "down") f.appendChild(fact("Тунель", "Вимкнений", "є в образі, але не налаштований (нема /boot/wireguard.txt) або не стартував", "warn"));
      else f.appendChild(fact("Тунель", "Нема в цьому образі", "потрібен образ із S42wireguard", ""));
      if (s.wg_ip) f.appendChild(fact("Адреса в тунелі", s.wg_ip));
      if (s.wg_rx != null) f.appendChild(fact("Трафік тунелю", num((s.wg_rx + s.wg_tx) / 1024, 1) + " КБ", "отримано " + num(s.wg_rx / 1024, 1) + ", надіслано " + num(s.wg_tx / 1024, 1)));
      if (s.wg_pubkey) f.appendChild(fact("Публічний ключ плати", s.wg_pubkey));
    },
    logStatus: function (s) {
      var n = $("log-now");
      if (s.log_max_mb == null) { n.textContent = "Не вдалося прочитати --log-max-mb і --log-keep з /etc/default/motion_logger."; return; }
      var w = s.log_window_days;
      n.textContent = "Зараз: файл " + s.log_max_mb + " МБ × " + (s.log_keep + 1) + " (поточний і " + s.log_keep + " старих), не більше " + (s.log_max_mb * (s.log_keep + 1)) + " МБ; лога вистачає на " + (w ? num(w[0], 1) + "–" + num(w[1], 1) + " діб" : "?") + ".";
    },
    nets: function () {
      ctl("wifi_list").then(function (r) {
        var ul = $("nets"); clear(ul);
        if (!r.ok) { ul.appendChild(h("li", {}, h("span", { "class": "name", text: r.error || "Не вдалося прочитати список." }))); return; }
        r.networks.forEach(function (n) {
          ul.appendChild(h("li", {}, h("span", { "class": "name", text: n.ssid }), h("span", { "class": "tag" + (n.current ? " cur" : ""), text: (n.current ? "підключена зараз · " : "") + (n.secured ? "з паролем" : "відкрита") }),
            h("button", { type: "button", "class": "btn ghost", text: "Видалити", onclick: function () { Control.removeNet(n); } })));
        });
      });
    },
    removeNet: function (n) {
      confirmDialog("Видалити мережу?", "«" + n.ssid + "» зникне зі списку плати" + (n.current ? ". Це мережа, до якої плата підключена зараз." : "."), "Видалити").then(function (ok) {
        if (!ok) return;
        ctl("wifi_remove", { ssid: n.ssid, force_current: !!n.current }).then(function (r) { say("wifi-result", r.ok, r.ok ? "Мережу видалено." : r.error); Control.nets(); });
      });
    }
  };

  function bindControl() {
    $("st-refresh").addEventListener("click", function () { Control.status(); Control.nets(); });
    $("wifi-scan").addEventListener("click", function () {
      var b = $("wifi-scan"); b.textContent = "Шукаю…";
      busy(b, ctl("wifi_scan")).then(function (r) {
        b.textContent = "Знайти мережі навколо";
        if (!r.ok) return say("wifi-result", false, r.error);
        var dl = $("wifi-scan-list"); clear(dl);
        r.found.forEach(function (n) { dl.appendChild(h("option", { value: n.ssid, label: n.signal_dbm + " dBm · " + (n.freq_mhz > 3000 ? "5 ГГц" : "2,4 ГГц") + (n.secured ? "" : " · відкрита") })); });
        say("wifi-result", true, "Знайдено мереж: " + r.found.length + ". Почни вводити назву або відкрий список у полі «Мережа». Плата без 5 ГГц може не бачити частину з них.");
      });
    });
    $("wifi-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      var ssid = $("wifi-ssid").value, psk = $("wifi-psk").value, btn = ev.submitter;
      var send = function (force) {
        busy(btn, ctl("wifi_add", { ssid: ssid, psk: psk, force_current: force })).then(function (r) {
          if (r.code === "current") return confirmDialog("Змінити поточну мережу?", r.error, "Змінити").then(function (ok) { if (ok) send(true); });
          say("wifi-result", r.ok, r.ok ? (r.updated ? "Пароль оновлено." : "Мережу збережено.") + " Щоб плата зайшла в неї, натисни «Підключитись зараз» або перезавантаж плату." : r.error);
          if (r.ok) { $("wifi-psk").value = ""; Control.nets(); }
        });
      };
      send(false);
    });
    $("wifi-apply").addEventListener("click", function () {
      confirmDialog("Перезапустити Wi-Fi на платі?", "Зв'язок із платою зникне на 10–30 с. Якщо жодна збережена мережа не працює, плата лишиться без Wi-Fi (тоді допоможе кабель Ethernet або консоль).", "Перезапустити").then(function (ok) {
        if (ok) busy($("wifi-apply"), ctl("wifi_apply")).then(function (r) { say("wifi-result", r.ok, r.ok ? r.note : r.error); });
      });
    });
    var logEst = function () {
      var m = +$("log-max").value, k = +$("log-keep").value;
      $("log-estimate").textContent = m > 0 && k > 0 ? "Вийде: не більше " + (m * (k + 1)) + " МБ, лога вистачить на " + num(k * m / 34, 1) + "–" + num((k + 1) * m / 24, 1) + " діб." : "";
    };
    ["log-max", "log-keep"].forEach(function (id) { $(id).addEventListener("input", logEst); }); logEst();
    $("log-day").addEventListener("click", function () { $("log-max").value = 12; $("log-keep").value = 3; logEst(); });
    $("log-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      var m = parseInt($("log-max").value, 10), k = parseInt($("log-keep").value, 10);
      confirmDialog("Змінити обмеження лога?", "Файл " + m + " МБ, старих файлів " + k + ": не більше " + (m * (k + 1)) + " МБ. Запис на кілька секунд зупиниться. Старі файли, що не вміщуються, видаляться при наступній ротації.", "Застосувати").then(function (ok) {
        if (ok) busy($("log-apply"), ctl("log_limit", { max_mb: m, keep: k })).then(function (r) { say("log-result", r.ok, r.ok ? r.note : r.error); setTimeout(function () { Control.status(); }, 12000); });
      });
    });
    var row = $("led-row");
    [["Етап 1: чекає", "#5ab0ff"], ["Етап 2: рух", "#ffb02e"], ["Етап 3: зупинка", "#3ddc97"]].forEach(function (l, i) {
      var cb = h("input", { type: "checkbox", id: "led-" + i, onchange: function () { Control.leds[i] = cb.checked; } });
      row.appendChild(h("label", { "class": "led-toggle", style: "--c:" + l[1] }, cb, h("span", { "class": "bulb" }), h("span", { text: l[0] })));
    });
    $("led-apply").addEventListener("click", function () {
      busy($("led-apply"), ctl("led_set", { levels: { 1: Control.leds[0], 2: Control.leds[1], 3: Control.leds[2] } })).then(function (r) { say("led-result", r.ok, r.ok ? r.note : r.error); Control.status(); });
    });
    $("led-auto").addEventListener("click", function () {
      busy($("led-auto"), ctl("led_auto")).then(function (r) {
        say("led-result", r.ok, r.ok ? "Автоматичний режим повернуто, запис іде." : r.error);
        [0, 1, 2].forEach(function (i) { $("led-" + i).checked = false; Control.leds[i] = false; }); Control.status();
      });
    });
    $("wg-restart").addEventListener("click", function () {
      busy($("wg-restart"), ctl("wg_restart")).then(function (r) { say("wg-result", r.ok, r.ok ? r.note : r.error); setTimeout(function () { Control.status(); }, 8000); });
    });
    $("logger-restart").addEventListener("click", function () {
      confirmDialog("Перезапустити запис і датчики?", "Запис на кілька секунд зупиниться, датчики знайдуться заново, у лозі почнеться новий запуск.", "Перезапустити").then(function (ok) {
        if (ok) busy($("logger-restart"), ctl("logger_restart")).then(function (r) { say("svc-result", r.ok, r.ok ? r.note : r.error); });
      });
    });
    $("reboot").addEventListener("click", function () {
      confirmDialog("Перезавантажити плату?", "Плата вимкнеться й завантажиться знову (близько хвилини), дашборд перепідключиться сам. Незбережених даних нема: лог пишеться на карту.", "Перезавантажити").then(function (ok) {
        if (ok) busy($("reboot"), ctl("reboot")).then(function (r) { say("svc-result", r.ok, r.ok ? r.note : r.error); });
      });
    });
  }

  // ---------------------------------------------------------------------------------- калібрування
  function check(label, pass, detail) {
    return h("li", {}, h("span", { "class": "mark " + (pass ? "pass" : "fail"), text: pass ? "✓" : "✗" }), h("span", { text: label }), h("span", { "class": "note", text: detail }));
  }
  function renderCalib() {
    if (!snap) return;
    renderOriSaved();
    var sl = snap.stillness, ul = $("cal-checks"); clear(ul);
    if (!sl) { ul.appendChild(h("li", {}, h("span"), h("span", { "class": "note", text: "Даних ще замало (потрібно кілька секунд)." }), h("span"))); $("cal-verdict").textContent = ""; }
    else {
      ul.appendChild(check("Відхилення прискорення мале", sl.dev_g < 0.012, num(sl.dev_g, 4) + " g (норма < 0,012)"));
      ul.appendChild(check("Гіроскоп не обертається (з поправкою)", sl.gyro_mean_dps < 1.5 && sl.gyro_peak_dps < 4, "середнє " + num(sl.gyro_mean_dps, 2) + ", пік " + num(sl.gyro_peak_dps, 2) + " °/с"));
      ul.appendChild(check("Вектор прискорення стабільний", sl.accel_sd_g < 0.05, "σ " + num(sl.accel_sd_g, 3) + " g (норма < 0,05)"));
      var v = $("cal-verdict"); v.className = "result " + (sl.still ? "ok" : "bad");
      v.textContent = sl.still ? "Плата стоїть. Можна калібрувати." : "Плата не в спокої: " + sl.reasons.join("; ") + ".";
    }
    var g = snap.gyro_last, a2 = snap.accel2_last, c = snap.calibration, tb = $("cal-live").querySelector("tbody"); clear(tb);
    if (g && a2 && typeof g.x_dps === "number" && typeof a2.x_g === "number") {
      var b = c ? c.gyro_bias : [0, 0, 0], ca = corrected(a2);
      ["x", "y", "z"].forEach(function (k, i) {
        tb.appendChild(h("tr", {}, h("td", { text: "Гіроскоп " + k.toUpperCase() + ", °/с" }), h("td", { text: num(g[k + "_dps"], 2) }), h("td", { text: num(g[k + "_dps"] - b[i], 2) }), h("td", { text: "0" })));
      });
      var m0 = Math.hypot(a2.x_g, a2.y_g, a2.z_g), m1 = Math.hypot(ca[0], ca[1], ca[2]);
      tb.appendChild(h("tr", {}, h("td", { text: "Довжина вектора прискорення, g" }), h("td", { text: num(m0, 3) }), h("td", { text: num(m1, 3) }), h("td", { text: "1,000" })));
      ["x", "y"].forEach(function (k, i) {
        tb.appendChild(h("tr", {}, h("td", { text: "Прискорення " + k.toUpperCase() + ", g" }), h("td", { text: num(a2[k + "_g"], 3) }), h("td", { text: num(ca[i], 3) }), h("td", { text: "0 (якщо плата лежить рівно)" })));
      });
    }
    var f = $("cal-facts"); clear(f);
    if (!c) f.appendChild(fact("Статус", "Не відкалібровано", "дашборд сам оцінює нуль гіроскопа за спокоєм (" + (snap.gyro_bias || []).map(function (x) { return num(x, 2); }).join("; ") + " °/с)", "warn"));
    else {
      f.appendChild(fact("Статус", "Відкалібровано", new Date(c.created_unix * 1000).toLocaleString("uk-UA") + " · " + c.window_s + " с · " + c.samples + " відліків", "ok"));
      f.appendChild(fact("Нуль гіроскопа", c.gyro_bias.map(function (x) { return num(x, 2); }).join("; ") + " °/с", "шум σ " + c.gyro_noise_dps.map(function (x) { return num(x, 2); }).join("; ")));
      f.appendChild(fact("Акселерометр", "масштаб " + num(c.accel_scale, 3), "зміщення " + c.accel_offset.map(function (x) { return num(x, 3); }).join("; ") + " g" + (c.level ? " (плата лежала рівно)" : "")));
      f.appendChild(fact("Температура датчика", c.temp_c != null ? num(c.temp_c, 1) + " °C" : "—", c.temp_warning ? "температура змінилась більш як на 5 °C: калібруй знову" : "нуль гіроскопа «пливе» з температурою", c.temp_warning ? "warn" : ""));
    }
  }
  function bindCalib() {
    $("cal-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      busy($("cal-run"), postJSON("/api/calibration/run", { window_s: +$("cal-window").value, level: $("cal-level").checked })).then(function (r) {
        say("cal-result", r.ok, r.ok ? "Готово: нуль гіроскопа " + r.calibration.gyro_bias.map(function (x) { return num(x, 2); }).join("; ") + " °/с, довжина вектора прискорення була " + num(r.calibration.raw_accel_magnitude_g, 3) + " g." : r.error);
        getJSON("/api/state").then(function (s) { snap = s; renderCalib(); });
      });
    });
    $("cal-reset").addEventListener("click", function () {
      postJSON("/api/calibration/reset", {}).then(function (r) { say("cal-result", r.ok, r.ok ? "Калібрування скинуто." : r.error); getJSON("/api/state").then(function (s) { snap = s; renderCalib(); }); });
    });
  }

  // ---------------------------------------------------------------------------------- майстер осей (5 положень, без кнопок під час руху)
  var wizTimer = null, wizLast = null;
  var PHASE_TITLE = { idle: "Натисни «Почати калібрування».", wait: "Перекладай плату", capture: "Тримай нерухомо", ok: "Положення прийнято", error: "Збій: повторюю положення", solve: "Рахую осі…", done: "Калібрування завершено" };
  function renderWizard(st) {
    wizLast = st;
    var banner = $("wiz-banner"), cls = st.state === "failed" ? "failed" : st.state === "cancelled" ? "cancelled" : st.state === "done" ? "done" : st.state === "running" ? st.phase : "idle";
    banner.className = "wiz-banner " + cls;
    var title = st.state === "failed" ? "Калібрування зупинено: збій" : st.state === "cancelled" ? "Калібрування скасовано" : (PHASE_TITLE[st.phase] || "…");
    if (st.mode === "spin" && st.state === "running") title = st.phase === "capture" ? "Крути плату по столу" : st.phase === "wait" ? "Постав плату" : title;
    if (st.state === "running") title = (st.phase === "wait" || st.phase === "capture" || st.phase === "error" ? "Положення " + (st.step + 1) + " з " + st.steps.length + ": " : "") + title;
    $("wiz-title").textContent = title;
    $("wiz-text").textContent = st.message || "";
    var bar = $("wiz-bar"); bar.hidden = !(st.state === "running" && st.phase === "capture");
    $("wiz-bar-fill").style.width = Math.round(100 * st.progress / (st.bar_max || st.capture_s)) + "%";
    var running = st.state === "running";
    $("wiz-start").disabled = running; $("wiz-cancel").disabled = !running; $("ori-reset").disabled = running;
    $("spin-start").disabled = running; $("lvl-set").disabled = running;
    var ol = $("wiz-steps"); clear(ol);
    st.steps.forEach(function (s, i) {
      var mark = s.status === "done" ? "✓" : s.status === "failed" ? "✗" : s.status === "current" ? "▶" : String(i + 1);
      ol.appendChild(h("li", { "class": s.status }, h("span", { "class": "mark", text: mark }), h("span", { text: s.title + "." }),
        h("span", { "class": "note", text: s.attempts ? "повторів: " + s.attempts : "" })));
    });
    var rep = $("wiz-report"); clear(rep);
    if (st.state === "done" && st.result && st.mode === "spin") {
      var g = st.result.gyro_scale, ms = st.result.gyro_scale_measured_deg; rep.hidden = false;
      rep.appendChild(fact("Масштаб гіроскопа по осях плати", "X " + num(g[0], 3) + " · Y " + num(g[1], 3) + " · Z " + num(g[2], 3), "виміряно " + ms.map(function (x) { return num(x, 0); }).join(" / ") + "° замість " + st.result.gyro_scale_turns * 360 + "°; поправка вже діє в моделі", "ok"));
    } else if (st.state === "done" && st.result) {
      var r = st.result; rep.hidden = false;
      rep.appendChild(fact("Якість калібрування", r.quality, "залишок " + num(r.residual_g, 3) + " g · осі перпендикулярні з похибкою " + num(r.orthogonality_deg, 1) + "° · ближнє й далеке ребро відхиляються від протилежних на " + num(r.opposite_deg, 1) + "° · повернення додому відрізняється від початку на " + (r.home_offset_deg == null ? "—" : num(r.home_offset_deg, 1) + "°"), r.quality === "добра" ? "ok" : r.quality === "прийнятна" ? "warn" : "bad"));
      rep.appendChild(fact("Акселерометр", "масштаб " + num(r.accel_scale, 3), "зміщення " + r.accel_bias.map(function (x) { return num(x, 3); }).join("; ") + " g"));
      if (r.gyro_bias) rep.appendChild(fact("Нуль гіроскопа", r.gyro_bias.map(function (x) { return num(x, 2); }).join("; ") + " °/с"));
    } else rep.hidden = true;
    if (st.state === "done" || st.state === "cancelled" || st.state === "failed") {
      getJSON("/api/state").then(function (s) { snap = s; renderOriSaved(); syncLive(); }).catch(function () {});
    }
  }
  function pollWizard() {
    if (tab !== "calib" || document.hidden) return;
    getJSON("/api/calibration/wizard").then(renderWizard).catch(function () {
      $("wiz-start").disabled = true;
      $("wiz-title").textContent = "Майстер недоступний";
      $("wiz-text").textContent = "Потрібен живий потік: запусти дашборд з --ssh і без --no-live.";
    });
  }
  function renderOriSaved() {
    var o = snap && snap.orientation;
    $("ori-saved").textContent = o ? "Осі збережено " + new Date(o.created_unix * 1000).toLocaleString("uk-UA") + (o.quality ? " (якість: " + o.quality + ")" : "") + ". Модель вище вже користується ними." : "Осі ще не відкалібровано: модель використовує осі датчика як є.";
  }
  function bindWizard() {
    $("wiz-start").addEventListener("click", function () {
      var side = document.querySelector("input[name=wiz-long]:checked");
      postJSON("/api/calibration/wizard/start", { long_side: side ? side.value : "across" }).then(function (r) { if (r.ok) renderWizard(r.status); else say("wiz-text", false, r.error); });
    });
    $("wiz-cancel").addEventListener("click", function () {
      $("wiz-cancel").disabled = true;
      postJSON("/api/calibration/wizard/cancel", {}).then(function (r) { if (r.status) renderWizard(r.status); });
    });
    $("spin-start").addEventListener("click", function () {
      var t = document.querySelector("input[name=spin-turns]:checked");
      postJSON("/api/calibration/wizard/start", { mode: "spin", turns: t ? +t.value : 2 }).then(function (r) { if (r.ok) renderWizard(r.status); else say("wiz-text", false, r.error); });
    });
    $("lvl-set").addEventListener("click", function () {
      postJSON("/api/calibration/orientation/level", {}).then(function (r) {
        $("wiz-text").textContent = r.ok ? "Рівень задано: плата лежала з нахилом " + num(r.level_deg, 1) + "°, тепер це 0." : r.error;
        getJSON("/api/state").then(function (s) { snap = s; renderOriSaved(); syncLive(); });
      });
    });
    ["align-live", "align-calib"].forEach(function (id) {
      $(id).addEventListener("click", function () { window.LiveView.alignHeading(); });
    });
    $("ori-reset").addEventListener("click", function () {
      postJSON("/api/calibration/orientation/reset", {}).then(function (r) {
        $("wiz-text").textContent = r.ok ? "Осі скинуто." : r.error;
        getJSON("/api/state").then(function (s) { snap = s; renderOriSaved(); syncLive(); });
      });
    });
    wizTimer = setInterval(pollWizard, 500);
  }

  // ---------------------------------------------------------------------------------- цикл опитування
  function renderState() { syncLive(); if (tab === "calib") renderCalib(); if (tab === "control" && snap && !Control.ready) Control.activate(); renderConn(); renderNow(); if (tab === "events") renderEvents(); if (tab === "raw") renderCounters(); }
  var busyPoll = false, tick = 0;
  function poll() {
    if (busyPoll || document.hidden) return;
    busyPoll = true; tick++;
    getJSON("/api/state").then(function (s) { snap = s; }).catch(function () { snap = null; }).then(function () {
      busyPoll = false; renderState();
      if (snap) {
        if (tick % 4 === 0) { pollSeries(); pollMap(); }
        if (tick % 5 === 0 && tab === "motion") window.MotionView.refresh();
        if (tab === "raw" && $("raw-live").checked) pollRaw();
      }
    });
  }

  buildNav();
  board = window.Board3D.create($("board-live"));
  window.MotionView.init();
  bindControl();
  var boardCalib = window.Board3D.create($("board-calib"));
  window.LiveView.init(board, { gauge: "vz-gauge", text: "now-live", badge: "live-badge" }, [boardCalib]);
  bindWizard();
  document.addEventListener("visibilitychange", syncLive);
  $("view-reset").addEventListener("click", function () { board.resetView(); });
  bindCalib();
  $("raw-src").addEventListener("change", pollRaw);
  window.addEventListener("hashchange", function () { show(location.hash.slice(1)); });
  show(location.hash.slice(1) || "now");
  poll(); setInterval(poll, 1000);
})();
