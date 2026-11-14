"use strict";
/* Живий режим: потік ≈ 30 Гц з MPU6050 (SSE) -> фільтр орієнтації -> 3D-модель, обертання навколо вертикалі, рух вгору/вниз.
   Акселерометр і гіроскоп з одного чипа, тому мають одну систему осей. Фільтр Махоні (гіроскоп + напрямок «вгору» з акселерометра)
   дає плавний нахил без шуму одиничних відліків. Фільтр працює в ОСЯХ ПЛАТИ (калібрування: матриця, зміщення й масштаб акселерометра,
   масштаб гіроскопа по осях), тож його кватерніон і є справжньою орієнтацією плати, яку модель малює повністю (не «нахил + окремий поворот»:
   така пара розходиться з реальністю, коли плату нахиляють у різні боки по колу, і поворот міг сам «перескакувати» на десятки градусів).
   Напрям (поворот навколо вертикалі) береться лише з гіроскопа і ні до чого не прив'язаний, його вирівнює «Вирівняти напрям».
   Вертикальна швидкість = інтеграл (a·«вгору» − 1 g) з витоком і обнуленням у спокої: надійно лише для коротких рухів (1–2 с), далі дрейфує. */
(function () {
  var G = 9.80665, RAD = Math.PI / 180;
  var KP = 1.2;                 // посилення корекції нахилу акселерометром
  var STILL_DPS = 1.5;          // «стоїть»: кутова швидкість з поправкою менша за це
  var STILL_G = 0.03;           // і довжина вектора прискорення близька до довжини в спокої
  var V_LEAK = 0.3, Z_LEAK = 0.15, Z_LEAK_STILL = 3.0;   // витік вертикальної швидкості й зміщення, 1/с (у спокої зміщення швидко повертається в нуль)
  var TRACE_S = 6;

  function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

  function Fusion() { this.cal = null; this.reset(); }
  Fusion.prototype.reset = function () {
    this.q = [1, 0, 0, 0]; this.bias = [0, 0, 0]; this.rest = null; this.t = null; this.n = 0;
    this.up = [0, 0, 1]; this.v = 0; this.z = 0; this.still = false; this.stillFor = 0; this.trace = [];
    this.rate = [0, 0, 0]; this.tilt = 0; this.wmag = 0;
  };
  Fusion.prototype.push = function (s) {
    var dt = this.t == null ? 0.03 : Math.max(0.005, Math.min(0.2, s.t - this.t));
    this.t = s.t; this.n++;
    var a = [s.ax, s.ay, s.az], w = [s.gx, s.gy, s.gz], cal = this.cal, M = cal && cal.matrix;
    if (cal && cal.accel_bias) { var k = 1 / (cal.accel_scale || 1); a = [(a[0] - cal.accel_bias[0]) * k, (a[1] - cal.accel_bias[1]) * k, (a[2] - cal.accel_bias[2]) * k]; }
    if (M) a = [dot(M[0], a), dot(M[1], a), dot(M[2], a)];       // у осі плати
    var an = Math.sqrt(dot(a, a)) || 1;
    if (this.rest == null) { this.rest = an; this.bias = (cal && cal.gyro_bias) ? cal.gyro_bias.slice() : w.slice(); }
    var wc = [w[0] - this.bias[0], w[1] - this.bias[1], w[2] - this.bias[2]];
    if (M) wc = [dot(M[0], wc), dot(M[1], wc), dot(M[2], wc)];
    var gs = cal && cal.gyro_scale;                              // масштаб гіроскопа по осях плати (майстер повороту)
    if (gs) wc = [wc[0] * gs[0], wc[1] * gs[1], wc[2] * gs[2]];
    var wm = Math.sqrt(dot(wc, wc));
    var steady = wm < STILL_DPS && Math.abs(an / this.rest - 1) < STILL_G;
    this.stillFor = steady ? this.stillFor + dt : 0;
    this.still = this.stillFor > 0.4;
    if (this.still) {   // у спокої підтягуємо нуль гіроскопа й довжину вектора «1 g»
      for (var i = 0; i < 3; i++) this.bias[i] += 0.02 * (w[i] - this.bias[i]);
      this.rest += 0.02 * (an - this.rest);
    }
    // Фільтр Махоні: кутова швидкість в рад/с у системі датчика
    var gx = wc[0] * RAD, gy = wc[1] * RAD, gz = wc[2] * RAD;
    var q = this.q, ax = a[0] / an, ay = a[1] / an, az = a[2] / an;
    var vx = 2 * (q[1] * q[3] - q[0] * q[2]), vy = 2 * (q[0] * q[1] + q[2] * q[3]), vz = q[0] * q[0] - q[1] * q[1] - q[2] * q[2] + q[3] * q[3];
    var useAcc = Math.abs(an / this.rest - 1) < 0.15;
    var kp = this.n < 30 ? 6 : KP;
    if (useAcc) {
      gx += kp * (ay * vz - az * vy); gy += kp * (az * vx - ax * vz); gz += kp * (ax * vy - ay * vx);
    }
    var h = 0.5 * dt, qa = q[0], qb = q[1], qc = q[2], qd = q[3];
    q[0] += (-qb * gx - qc * gy - qd * gz) * h; q[1] += (qa * gx + qc * gz - qd * gy) * h;
    q[2] += (qa * gy - qb * gz + qd * gx) * h; q[3] += (qa * gz + qb * gy - qc * gx) * h;
    var qn = Math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]) || 1;
    q[0] /= qn; q[1] /= qn; q[2] /= qn; q[3] /= qn;
    this.up = [2 * (q[1] * q[3] - q[0] * q[2]), 2 * (q[0] * q[1] + q[2] * q[3]), q[0] * q[0] - q[1] * q[1] - q[2] * q[2] + q[3] * q[3]];
    this.tilt = Math.acos(Math.max(-1, Math.min(1, this.up[2]))) * 180 / Math.PI;   // для плоскої плати; загальний нахил дає модель
    this.wmag = wm; this.rate = wc;
    // Рух вгору/вниз
    var aUp = (dot(a, this.up) / this.rest - 1) * G;
    if (this.still) { this.v = 0; }
    else { this.v += aUp * dt; this.v *= Math.exp(-V_LEAK * dt); }
    this.z += this.v * dt; this.z *= Math.exp(-(this.still ? Z_LEAK_STILL : Z_LEAK) * dt);
    this.z = Math.max(-0.6, Math.min(0.6, this.z));
    this.trace.push([s.t, this.v]);
    while (this.trace.length && this.trace[0][0] < s.t - TRACE_S) this.trace.shift();
  };

  /* Матриця повороту «плата -> світ» із кватерніона (рядки): третій рядок = «вгору» в осях плати. */
  Fusion.prototype.matrix = function () {
    var q = this.q, a = q[0], b = q[1], c = q[2], d = q[3];
    return [[1 - 2 * (c * c + d * d), 2 * (b * c - a * d), 2 * (b * d + a * c)],
            [2 * (b * c + a * d), 1 - 2 * (b * b + d * d), 2 * (c * d - a * b)],
            [2 * (b * d - a * c), 2 * (c * d + a * b), 1 - 2 * (b * b + c * c)]];
  };
  /* Напрям: кут між віссю плати й «від тебе» навколо вертикалі; береться вісь x або y, яка краще лежить у горизонтальній площині. */
  Fusion.prototype.heading = function () {
    var R = this.matrix();
    return Math.hypot(R[0][0], R[1][0]) >= Math.hypot(R[0][1], R[1][1]) ? Math.atan2(R[1][0], R[0][0]) : Math.atan2(-R[0][1], R[1][1]);
  };
  /* Вирівнює напрям: повертає орієнтацію навколо світової вертикалі так, щоб поточний напрям плати став «від тебе». */
  Fusion.prototype.alignHeading = function () {
    var h = -this.heading() / 2, c = Math.cos(h), sn = Math.sin(h), q = this.q;   // q' = qz(−ψ) ⊗ q
    this.q = [c * q[0] - sn * q[3], c * q[1] - sn * q[2], c * q[2] + sn * q[1], c * q[3] + sn * q[0]];
  };

  // ---------------------------------------------------------------------------------------- керування потоком і показ
  var LiveView = {
    fusion: new Fusion(), es: null, status: "off", rate: 0, board: null, boards: [], matrix: null, el: {}, lastPaint: 0, info: null, count: 0, tmark: 0,
    init: function (board, ids, extraBoards) {
      this.board = board; this.boards = [board].concat(extraBoards || []); this.el = ids;
      this.canvas = document.getElementById(ids.gauge);
      this.paintGauge();
    },
    // Запис калібрування осей (майстер): matrix 3x3 з осей датчика в осі плати, accel_bias, accel_scale, gyro_bias. null = осі датчика як є.
    setCalibration: function (e) {
      var same = (this.calEntry && e && this.calEntry.created_unix === e.created_unix && this.calEntry.updated_unix === e.updated_unix) || (!this.calEntry && !e);
      this.calEntry = e || null; this.matrix = e ? e.matrix : null;
      var turn = !!(e && e.long_side === "away");     // довгий бік плати від тебе до тебе: лише форма моделі, осі від неї не залежать
      this.boards.forEach(function (b) { if (b.setGeometry && b.turn !== turn) { b.turn = turn; b.setGeometry(turn); } });
      if (!same) { this.fusion.cal = this.calEntry; this.fusion.reset(); }   // новий запис: напрям (yaw) знову 0 = «від тебе»
    },
    /* Напрям моделі (обертання навколо вертикалі) береться з інтеграла гіроскопа і ні до чого не прив'язаний: він «пливе» і
       залежить від того, як плату крутили. Ця дія каже: «плата зараз стоїть у домашньому положенні, обернена до мене як треба». */
    alignHeading: function () { this.fusion.alignHeading(); this.paint(); },
    active: function () { return this.es !== null && this.status === "streaming"; },
    start: function () {
      if (this.es || typeof EventSource === "undefined") return;
      var me = this;
      this.status = "connecting"; this.show();
      var es = this.es = new EventSource("/api/live/stream");
      es.addEventListener("samples", function (ev) {
        var arr; try { arr = JSON.parse(ev.data); } catch (e) { return; }
        if (me.status !== "streaming") { me.status = "streaming"; }
        for (var i = 0; i < arr.length; i++) me.fusion.push(arr[i]);
        me.count += arr.length;
        me.paint();
      });
      es.addEventListener("info", function (ev) {
        try { me.info = JSON.parse(ev.data); } catch (e) { return; }
        if (me.info.status === "error") me.status = "error";
        else if (me.info.status !== "streaming" && me.status === "streaming") me.status = "connecting";
        me.show();
      });
      es.onerror = function () { me.status = "connecting"; me.show(); };
    },
    stop: function () {
      if (this.es) { this.es.close(); this.es = null; }
      this.status = "off"; this.fusion.reset(); this.show();
    },
    paint: function () {
      var now = performance.now();
      var f = this.fusion;
      var R = f.matrix();
      this.boards.forEach(function (b) { if (b.visible()) b.setMatrix(R); });
      if (now - this.lastPaint < 120) return;     // текст і графік ≈ 8 разів на секунду
      this.lastPaint = now;
      if (now - this.tmark > 1000) { this.rate = this.count * 1000 / (now - this.tmark); this.count = 0; this.tmark = now; this.show(); }
      this.paintGauge();
      var live = document.getElementById(this.el.text);
      if (live) {
        var v = f.v, dir = Math.abs(v) < 0.04 ? "по вертикалі стоїть" : (v > 0 ? "↑ вгору " : "↓ вниз ") + Math.abs(v).toFixed(2).replace(".", ",") + " м/с";
        live.textContent = "Живо: нахил " + f.tilt.toFixed(1).replace(".", ",") + "° · обертання " + f.wmag.toFixed(0) + " °/с · " + dir;
      }
    },
    show: function () {
      var b = document.getElementById(this.el.badge), b2 = document.getElementById("live-badge-calib");
      if (!b) return;
      var t = { off: "Живий потік вимкнений (модель оновлюється раз на секунду)", connecting: "Живий потік: підключаюсь…", error: "Живий потік: помилка" + (this.info && this.info.error ? " (" + this.info.error + ")" : ""),
        streaming: "Живий потік: " + Math.round(this.rate || (this.info && this.info.rate_hz) || 0) + " Гц" }[this.status];
      b.textContent = t; b.className = "live-badge " + this.status;
      if (b2) { b2.textContent = t; b2.className = "live-badge " + this.status; }
    },
    paintGauge: function () {
      var cv = this.canvas; if (!cv) return;
      var dpr = window.devicePixelRatio || 1, W = cv.clientWidth || 240, H = cv.clientHeight || 150;
      if (cv.width !== Math.round(W * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
      var c = cv.getContext("2d"); c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, W, H);
      var f = this.fusion, mid = H / 2, barX = 28, span = H / 2 - 14;
      c.strokeStyle = "rgba(255,255,255,.25)"; c.lineWidth = 1;
      c.beginPath(); c.moveTo(barX, 8); c.lineTo(barX, H - 8); c.stroke();
      [-0.3, 0, 0.3].forEach(function (m) { var y = mid - m / 0.3 * span; c.beginPath(); c.moveTo(barX - 6, y); c.lineTo(barX + 6, y); c.stroke(); });
      c.fillStyle = "rgba(255,255,255,.55)"; c.font = "10px system-ui, sans-serif"; c.textAlign = "left";
      c.fillText("+30 см", barX + 10, mid - span + 4); c.fillText("0", barX + 10, mid + 4); c.fillText("−30 см", barX + 10, mid + span + 4);
      var y = mid - Math.max(-0.3, Math.min(0.3, f.z)) / 0.3 * span;
      c.fillStyle = Math.abs(f.v) < 0.04 ? "#9cc7ff" : (f.v > 0 ? "#3ddc97" : "#ffb02e");
      c.beginPath(); c.arc(barX, y, 7, 0, 7); c.fill();
      // стрілка швидкості
      var ar = Math.max(-1, Math.min(1, f.v / 1.0)) * span * 0.9;
      if (Math.abs(ar) > 4) { c.strokeStyle = c.fillStyle; c.lineWidth = 3; c.beginPath(); c.moveTo(barX, y); c.lineTo(barX, y - ar); c.stroke(); }
      // графік швидкості за останні секунди
      var gx0 = 100, gw = W - gx0 - 8;
      c.strokeStyle = "rgba(255,255,255,.2)"; c.beginPath(); c.moveTo(gx0, mid); c.lineTo(gx0 + gw, mid); c.stroke();
      c.fillStyle = "rgba(255,255,255,.55)"; c.fillText("швидкість, м/с (шкала ±1)", gx0, 12);
      var tr = f.trace; if (tr.length > 1) {
        var t1 = tr[tr.length - 1][0]; c.strokeStyle = "#9cc7ff"; c.lineWidth = 1.6; c.beginPath();
        tr.forEach(function (p, i) { var x = gx0 + (1 - (t1 - p[0]) / TRACE_S) * gw, yy = mid - Math.max(-1, Math.min(1, p[1])) * span; if (i) c.lineTo(x, yy); else c.moveTo(x, yy); });
        c.stroke();
      }
    }
  };

  window.LiveView = LiveView;
  window.LiveFusion = Fusion;   // для перевірок у консолі
})();
