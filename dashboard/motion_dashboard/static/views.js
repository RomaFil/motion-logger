"use strict";
/* Спільні дрібниці (UI), графіки SVG і вкладка «Рух» (сеанси, 3D-повтор, шлях за датчиками).
   Усі дані з API вставляються лише через textContent: ніякого innerHTML із даними. */
(function () {
  var SVGNS = "http://www.w3.org/2000/svg";
  var EVENT_NAMES = { MOVE_START: "Початок руху", MOVE_STOP: "Кінець руху", FREE_FALL: "Вільне падіння", IMPACT: "Удар", MARK: "Позначка", SHUTDOWN: "Вимкнення кнопкою" };
  var EVENT_COLORS = { MOVE_START: "#1f8f63", MOVE_STOP: "#8a95a5", FREE_FALL: "#d98a00", IMPACT: "#c8433a", MARK: "#2f6db5", SHUTDOWN: "#5a6677" };

  function h(tag, props) {
    var el = document.createElement(tag), kids = Array.prototype.slice.call(arguments, 2);
    Object.keys(props || {}).forEach(function (k) {
      if (k === "class") el.className = props[k]; else if (k === "text") el.textContent = props[k];
      else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), props[k]); else if (props[k] !== false && props[k] != null) el.setAttribute(k, props[k]);
    });
    kids.forEach(function (c) { if (c != null) el.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return el;
  }
  function svg(tag, attrs) {
    var el = document.createElementNS(SVGNS, tag);
    Object.keys(attrs || {}).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    return el;
  }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
  function num(v, d) {
    if (v == null || isNaN(v)) return "—";
    return Number(v).toLocaleString("uk-UA", { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 });
  }
  function dur(sec) {
    if (sec == null) return "—";
    if (sec < 90) return num(sec, 0) + " с";
    if (sec < 5400) return num(sec / 60, 1) + " хв";
    return num(sec / 3600, 1) + " год";
  }
  /* Час від запуску плати: 1:05:24. */
  function clock(ms) {
    var s = Math.max(0, Math.floor(ms / 1000)), hh = Math.floor(s / 3600), mm = Math.floor(s % 3600 / 60), ss = s % 60;
    return hh + ":" + (mm < 10 ? "0" : "") + mm + ":" + (ss < 10 ? "0" : "") + ss;
  }
  function getJSON(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) {
      return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.statusText); return j; });
    });
  }

  /* Лінійний графік: series = [{points:[[x,y],...], color, fill}], opts {yMin, yMax, yFmt, xFmt, onHover}. */
  function lineChart(el, series, opts) {
    opts = opts || {};
    var vb = el.viewBox.baseVal, W = vb.width, H = vb.height, L = 46, R = 10, T = 8, B = 22;
    clear(el);
    var xs = [], ys = [];
    series.forEach(function (s) { s.points.forEach(function (p) { xs.push(p[0]); ys.push(p[1]); }); });
    if (!xs.length) {
      var t = svg("text", { x: W / 2, y: H / 2, "text-anchor": "middle" }); t.textContent = "Даних ще нема"; el.appendChild(t);
      return { setCursor: function () {} };
    }
    var x0 = Math.min.apply(null, xs), x1 = Math.max.apply(null, xs);
    var y0 = opts.yMin != null ? opts.yMin : Math.min.apply(null, ys), y1 = opts.yMax != null ? opts.yMax : Math.max.apply(null, ys);
    if (x1 === x0) x1 = x0 + 1;
    if (opts.yAtLeast != null && y1 < opts.yAtLeast) y1 = opts.yAtLeast;   // не розтягуємо шум на весь графік
    if (y1 === y0) { y1 = y0 + 1; y0 = y0 - 1; }
    var pad = (y1 - y0) * 0.06; if (opts.yMin == null) y0 -= pad; if (opts.yMax == null) y1 += pad;
    var sx = function (x) { return L + (x - x0) / (x1 - x0) * (W - L - R); };
    var sy = function (y) { return T + (1 - (y - y0) / (y1 - y0)) * (H - T - B); };
    var yFmt = opts.yFmt || function (v) { return num(v, (y1 - y0) < 0.2 ? 3 : 2); }, xFmt = opts.xFmt || function (v) { return num(v, 0) + " с"; };
    for (var i = 0; i <= 4; i++) {
      var yv = y0 + (y1 - y0) * i / 4, yy = sy(yv);
      el.appendChild(svg("line", { x1: L, x2: W - R, y1: yy, y2: yy, "class": "grid" }));
      var lab = svg("text", { x: L - 6, y: yy + 4, "text-anchor": "end" }); lab.textContent = yFmt(yv); el.appendChild(lab);
    }
    [0, 0.5, 1].forEach(function (f) {
      var xv = x0 + (x1 - x0) * f, lab = svg("text", { x: sx(xv), y: H - 6, "text-anchor": f === 0 ? "start" : f === 1 ? "end" : "middle" });
      lab.textContent = xFmt(xv); el.appendChild(lab);
    });
    (opts.hlines || []).forEach(function (hl) {
      if (hl.y < y0 || hl.y > y1) return;
      el.appendChild(svg("line", { x1: L, x2: W - R, y1: sy(hl.y), y2: sy(hl.y), stroke: hl.color, "stroke-width": 1, "stroke-dasharray": "5 4" }));
      var t = svg("text", { x: W - R - 2, y: sy(hl.y) - 3, "text-anchor": "end", fill: hl.color }); t.textContent = hl.label; el.appendChild(t);
    });
    if (y0 < 0 && y1 > 0) el.appendChild(svg("line", { x1: L, x2: W - R, y1: sy(0), y2: sy(0), "class": "axis" }));
    series.forEach(function (s) {
      if (!s.points.length) return;
      var d = s.points.map(function (p, k) { return (k ? "L" : "M") + sx(p[0]).toFixed(1) + " " + sy(p[1]).toFixed(1); }).join("");
      if (s.fill) el.appendChild(svg("path", { d: d + "L" + sx(s.points[s.points.length - 1][0]).toFixed(1) + " " + sy(Math.max(y0, 0)).toFixed(1) + "L" + sx(s.points[0][0]).toFixed(1) + " " + sy(Math.max(y0, 0)).toFixed(1) + "Z", fill: s.color, opacity: ".18" }));
      el.appendChild(svg("path", { d: d, "class": "line", stroke: s.color }));
    });
    (opts.vmarks || []).forEach(function (m) {   // події на часовій осі: трикутник угорі й пунктир униз, підказка з назвою
      if (m.x < x0 || m.x > x1) return;
      var px = sx(m.x), tip = svg("title", {});
      el.appendChild(svg("line", { x1: px, x2: px, y1: T, y2: H - B, stroke: m.color, "stroke-width": 1.5, "stroke-dasharray": "2 3", opacity: ".85" }));
      var tri = svg("path", { d: "M" + (px - 5).toFixed(1) + " " + T + "L" + (px + 5).toFixed(1) + " " + T + "L" + px.toFixed(1) + " " + (T + 9), fill: m.color });
      tip.textContent = m.label; tri.appendChild(tip); el.appendChild(tri);
    });
    var cur = svg("line", { "class": "cursor", y1: T, y2: H - B, x1: -10, x2: -10 }); el.appendChild(cur);
    function setCursor(x) { var px = sx(Math.max(x0, Math.min(x1, x))); cur.setAttribute("x1", px); cur.setAttribute("x2", px); }
    if (opts.onHover) {
      var move = function (e) {
        var r = el.getBoundingClientRect(), px = (e.clientX - r.left) / r.width * W;
        opts.onHover(x0 + (Math.max(L, Math.min(W - R, px)) - L) / (W - L - R) * (x1 - x0));
      };
      el.addEventListener("pointerdown", move); el.addEventListener("pointermove", function (e) { if (e.buttons) move(e); });
    }
    return { setCursor: setCursor };
  }

  // ------------------------------------------------------------------------------------------- «Рух»
  var Motion = (function () {
    var el = {}, board = null, sessions = [], current = null, detail = null, idx = 0, timer = null, charts = [], loadTimer = null;

    function init() {
      ["sessions", "sessions-empty", "session-detail", "summary", "play", "play-speed", "scrub", "scrub-out", "c-dev", "c-rate", "c-yaw", "path", "path-note", "speed-in", "board-replay"]
        .forEach(function (id) { el[id] = document.getElementById(id); });
      board = window.Board3D.create(el["board-replay"]);
      el.scrub.addEventListener("input", function () { setIndex(+el.scrub.value, true); });
      el.play.addEventListener("click", togglePlay);
      document.getElementById("replay-reset").addEventListener("click", function () { board.resetView(); });
      el["play-speed"].addEventListener("change", function () { if (timer) { stopPlay(); togglePlay(); } });
      el["speed-in"].addEventListener("input", function () {
        clearTimeout(loadTimer); loadTimer = setTimeout(function () { if (current) load(current, true); }, 350);
      });
    }

    function refresh() {
      return getJSON("/api/sessions").then(function (r) {
        sessions = r.sessions; render();
        if (!current && sessions.length) select(sessions[0]);
        else if (current) {   // сеанс міг подовжитися або зникнути
          var same = sessions.filter(function (s) { return s.boot === current.boot && s.start_ms === current.start_ms; })[0];
          if (!same) { current = null; el["session-detail"].hidden = true; }
          else if (same.end_ms !== current.end_ms) select(same);
        }
      }).catch(function () {});
    }

    function render() {
      clear(el.sessions);
      el["sessions-empty"].hidden = sessions.length > 0;
      sessions.forEach(function (s) {
        var b = h("button", { type: "button", "aria-pressed": current && current.start_ms === s.start_ms && current.boot === s.boot ? "true" : "false", onclick: function () { select(s); } },
          h("b", { text: "Запуск " + s.boot + ", " + clock(s.start_ms) }),
          h("span", { text: dur(s.duration_s) + " · " + num(Math.abs(s.turns), 1) + " об. · " + num(s.dev_mean_g, 2) + " g" }));
        el.sessions.appendChild(h("li", {}, b));
      });
    }

    function select(s) { current = s; render(); load(s, false); }

    function load(s, keepIdx) {
      var speed = parseFloat(el["speed-in"].value);
      var url = "/api/session?boot=" + s.boot + "&start=" + s.start_ms + (speed > 0 ? "&speed=" + speed : "");
      getJSON(url).then(function (d) {
        stopPlay(); detail = d;
        // Для 3D кут рівняємо ковзним середнім (відліки раз на секунду, а плата ходить рівніше): лише показ, не аналіз.
        d.samples.forEach(function (s, i) {
          var a = Math.max(0, i - 2), b = Math.min(d.samples.length - 1, i + 2), sum = 0;
          for (var k = a; k <= b; k++) sum += d.samples[k].yaw;
          s.yawS = sum / (b - a + 1);
        });
        if (!keepIdx) { idx = 0; el["speed-in"].value = d.speed_ms; }
        el["session-detail"].hidden = false;
        renderSummary(d); renderCharts(d); renderPath(d);
        el.scrub.max = d.samples.length - 1; setIndex(Math.min(idx, d.samples.length - 1), true);
        board.redraw();
      }).catch(function () {});
    }

    function stat(big, lbl) { return h("div", {}, h("span", { "class": "big", text: big }), h("span", { "class": "lbl", text: lbl })); }

    function renderSummary(d) {
      clear(el.summary);
      el.summary.appendChild(stat(dur(d.duration_s), "тривалість руху"));
      el.summary.appendChild(stat(num(Math.abs(d.turns), 1) + " об.", "повернулась " + d.direction));
      el.summary.appendChild(stat(num(d.dev_mean_g, 2) + " g", "середня інтенсивність (піки до " + num(d.dev_max_g, 2) + " g)"));
      el.summary.appendChild(stat(num(d.rate_rms_dps, 0) + " °/с", "типова швидкість обертання"));
      var v;
      if (d.gps_turning_deg != null) {
        var gt = Math.abs(d.gps_turning_deg) / 360;
        v = "За гіроскопом плата зробила " + num(Math.abs(d.turns), 1) + " об. (" + d.direction + "). GPS незалежно показує " + num(gt, 1) + " об.";
        if (d.gps_agreement_pct != null) v += ": збіг " + num(d.gps_agreement_pct, 0) + " %" + (d.gps_same_direction ? ", напрям той самий." : ", але напрям протилежний: перевір осі.");
      } else v = "За гіроскопом плата зробила " + num(Math.abs(d.turns), 1) + " об. (" + d.direction + "). У цей час GPS не мав надійних позицій, тож порівняти нема з чим.";
      v += " Зміщення нуля гіроскопа вже віднято (" + d.gyro_bias.map(function (x) { return num(x, 1); }).join("; ") + " °/с, за " + d.bias_samples + " відліків у спокої).";
      el.summary.appendChild(h("p", { "class": "verdict", text: v }));
    }

    function renderCharts(d) {
      var t = function (k) { return d.samples.map(function (s) { return [s.t, s[k]]; }); };
      var hover = function (x) { var best = 0; d.samples.forEach(function (s, i) { if (Math.abs(s.t - x) < Math.abs(d.samples[best].t - x)) best = i; }); setIndex(best, true); };
      charts = [
        lineChart(el["c-dev"], [{ points: d.samples.filter(function (s) { return s.dev != null; }).map(function (s) { return [s.t, s.dev]; }), color: "#d98a00", fill: true }], { yMin: 0, onHover: hover }),
        lineChart(el["c-rate"], [{ points: t("rate"), color: "#2f6db5" }], { yFmt: function (v) { return num(v, 0); }, onHover: hover }),
        lineChart(el["c-yaw"], [{ points: d.samples.map(function (s) { return [s.t, s.yaw / 360]; }), color: "#1f8f63" }], { yFmt: function (v) { return num(v, 1); }, onHover: hover })
      ];
    }

    function renderPath(d) {
      var cv = el.path, dpr = window.devicePixelRatio || 1, W = cv.clientWidth || 320;
      cv.width = Math.round(W * dpr); cv.height = Math.round(W * dpr);
      var ctx = cv.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, W);
      var dr = d.path, gps = (d.gps || []).filter(function (p) { return !p.suspicious; }), gp = [];
      if (gps.length > 2) {
        var kx = 111320 * Math.cos(gps[0].lat * Math.PI / 180), ky = 110574;
        gp = gps.map(function (p) { return [(p.lon - gps[0].lon) * kx, (p.lat - gps[0].lat) * ky]; });
      }
      function bbox(pts) { var a = pts.map(function (p) { return p[0]; }), b = pts.map(function (p) { return p[1]; });
        return [Math.min.apply(null, a), Math.max.apply(null, a), Math.min.apply(null, b), Math.max.apply(null, b)]; }
      var bd = bbox(dr), bg = gp.length ? bbox(gp) : null;
      var span = Math.max(bd[1] - bd[0], bd[3] - bd[2], bg ? bg[1] - bg[0] : 0, bg ? bg[3] - bg[2] : 0, 4) * 1.15;
      var k = W / span;
      function draw(pts, bb, color, dash) {
        var cx = (bb[0] + bb[1]) / 2, cy = (bb[2] + bb[3]) / 2;
        ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.setLineDash(dash || []); ctx.beginPath();
        pts.forEach(function (p, i) { var x = W / 2 + (p[0] - cx) * k, y = W / 2 - (p[1] - cy) * k; if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y); });
        ctx.stroke(); ctx.setLineDash([]);
        var s = pts[0]; ctx.fillStyle = color; ctx.beginPath(); ctx.arc(W / 2 + (s[0] - cx) * k, W / 2 - (s[1] - cy) * k, 4, 0, 7); ctx.fill();
      }
      if (bg) draw(gp, bg, "#2f6db5", [5, 4]);
      draw(dr, bd, "#d98a00");
      // Масштабна лінійка 5 м.
      var m = span > 40 ? 10 : 5; ctx.strokeStyle = "#7a8697"; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(12, W - 14); ctx.lineTo(12 + m * k, W - 14); ctx.stroke();
      ctx.fillStyle = "#7a8697"; ctx.font = "11px system-ui, sans-serif"; ctx.fillText(m + " м", 14, W - 20);
      el["path-note"].textContent = "Помаранчева лінія: шлях, відновлений лише з гіроскопа (напрям) за припущення, що швидкість стала й дорівнює " +
        num(d.speed_ms, 1) + " м/с (" + d.speed_source + "). " + (bg ? "Синя пунктирна: трек GPS для порівняння форми (положення вирівняно по центру, а початковий напрям у датчиків умовний). " : "") +
        "Це форма маршруту, а не вимір відстані: без GPS похибка напряму росте з часом, а гіроскоп видає лише один відлік на секунду.";
    }

    function setIndex(i, fromUser) {
      if (!detail) return; idx = Math.max(0, Math.min(detail.samples.length - 1, i));
      var s = detail.samples[idx];
      el.scrub.value = idx; el["scrub-out"].textContent = num(s.t, 0) + " с з " + num(detail.duration_s, 0);
      board.setPose(s.up, s.yawS, !!fromUser && !timer);
      board.setLeds(s.moving ? [false, true, false] : [false, false, true]);
      charts.forEach(function (c) { c.setCursor(s.t); });
    }
    function stopPlay() { if (timer) { clearInterval(timer); timer = null; } el.play.textContent = "Грати"; }
    function togglePlay() {
      if (!detail) return;
      if (timer) return stopPlay();
      if (idx >= detail.samples.length - 1) idx = 0;
      el.play.textContent = "Пауза";
      var speed = +el["play-speed"].value || 4;
      timer = setInterval(function () { if (idx >= detail.samples.length - 1) return stopPlay(); setIndex(idx + 1, false); }, 1000 / speed);
    }

    return { init: init, refresh: refresh, activate: function () { board.redraw(); refresh(); if (detail) renderPath(detail); }, deactivate: stopPlay };
  })();

  window.UI = { h: h, svg: svg, clear: clear, num: num, dur: dur, clock: clock, getJSON: getJSON, lineChart: lineChart,
                EVENT_NAMES: EVENT_NAMES, EVENT_COLORS: EVENT_COLORS };
  window.MotionView = Motion;
})();
