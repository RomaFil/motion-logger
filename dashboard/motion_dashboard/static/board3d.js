"use strict";
/* 3D-модель плати на canvas без зовнішніх бібліотек: нахил береться з вектора «вгору» акселерометра,
   поворот навколо вертикалі з гіроскопа. Проєкція перспективна, грані сортуються за глибиною. */
(function () {
  var COLORS = {
    stage: "#0f1724", pcb: "#1d7a6c", pcbEdge: "#0e4a41", chip: "#232d3d", metal: "#9aa7b8",
    led: ["#5ab0ff", "#ffb02e", "#3ddc97"], ledOff: "#3a4658", ring: "#33415a", ringText: "#8b9bb3",
    ax: ["#ff6b5e", "#5fd38d", "#6aa8ff"], shadow: "rgba(0,0,0,.35)", front: "#ffd23f"
  };
  // Деталі в системі координат плати: x вправо, y від глядача, z від плати вгору (мм).
  var BASE_PARTS = [
    { c: [0, 0, 0], s: [86, 58, 1.6], color: COLORS.pcb },                       // плата
    { c: [-18, 6, 2.2], s: [14, 14, 2.8], color: COLORS.chip },                  // процесор
    { c: [22, 14, 1.6], s: [7, 7, 1.4], color: COLORS.chip },                    // датчик MPU6050
    { c: [22, -12, 1.4], s: [6, 5, 1.2], color: COLORS.chip },                   // датчик ADXL345
    { c: [-36, -18, 4], s: [14, 9, 6.4], color: COLORS.metal },                  // роз'єм
    { c: [38, -22, 2], s: [9, 5, 2.4], color: COLORS.chip },                     // GPS-роз'єм
    { c: [-4, -22, 1.6], s: [34, 2.6, 2.4], color: "#2c3649" }                   // гребінка
  ];
  var BASE_LEDS = [[-8, -4, 1.4], [0, -4, 1.4], [8, -4, 1.4]];   // положення трьох світлодіодів на платі
  /* Геометрія моделі. turn = 90: довгий бік плати іде від тебе до тебе (а не ліворуч-праворуч): усі деталі повертаються на 90° навколо z.
     Осі x, y, z не змінюються: вони завжди прив'язані до ТЕБЕ (x вправо, y від тебе), тож калібрування від форми плати не залежить.
     Жовта смужка на ближньому до тебе ребрі (−y) показує, яким боком плата «дивиться на тебе». */
  function buildGeometry(turn) {
    var parts = BASE_PARTS.map(function (p) { return turn ? { c: [-p.c[1], p.c[0], p.c[2]], s: [p.s[1], p.s[0], p.s[2]], color: p.color } : p; });
    var leds = BASE_LEDS.map(function (l) { return turn ? [-l[1], l[0], l[2]] : l; });
    var pcb = parts[0], hy = pcb.s[1] / 2;
    parts.push({ c: [0, -hy + 1.4, 1.2], s: [pcb.s[0] * 0.7, 2, 0.8], color: COLORS.front });
    return { parts: parts, leds: leds };
  }
  var LIGHT = norm([-0.4, -0.6, 1]);

  function norm(v) { var n = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0] / n, v[1] / n, v[2] / n]; }
  function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
  function cross(a, b) { return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]; }
  function mul(m, v) { return [dot(m[0], v), dot(m[1], v), dot(m[2], v)]; }
  function matmul(a, b) {
    var r = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
    for (var i = 0; i < 3; i++) for (var j = 0; j < 3; j++) r[i][j] = a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j];
    return r;
  }
  function rotZ(a) { var c = Math.cos(a), s = Math.sin(a); return [[c, -s, 0], [s, c, 0], [0, 0, 1]]; }
  function rotX(a) { var c = Math.cos(a), s = Math.sin(a); return [[1, 0, 0], [0, c, -s], [0, s, c]]; }
  function rodrigues(axis, ang) {
    var k = norm(axis), c = Math.cos(ang), s = Math.sin(ang), t = 1 - c;
    return [[t * k[0] * k[0] + c, t * k[0] * k[1] - s * k[2], t * k[0] * k[2] + s * k[1]],
            [t * k[0] * k[1] + s * k[2], t * k[1] * k[1] + c, t * k[1] * k[2] - s * k[0]],
            [t * k[0] * k[2] - s * k[1], t * k[1] * k[2] + s * k[0], t * k[2] * k[2] + c]];
  }
  /* Матриця, що переводить вектор «вгору» в системі плати u у світловий +Z. */
  function tiltMatrix(u) {
    var z = [0, 0, 1], d = Math.max(-1, Math.min(1, dot(u, z)));
    if (d > 0.999999) return [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
    if (d < -0.999999) return rotX(Math.PI);
    return rodrigues(cross(u, z), Math.acos(d));
  }

  function createBoard(canvas) {
    var ctx = canvas.getContext("2d");
    var pose = { up: [0, 0, 1], yaw: 0, mat: null }, target = { up: [0, 0, 1], yaw: 0 };
    var leds = [false, false, false], w = 0, h = 0, dpr = 1, raf = 0, dirty = true;
    var viewYaw = 0, viewPitch = 1.0, dragging = null, still = false;   // камера прямо перед моделлю: «вправо» на екрані = твоє «вправо»
    var geo = buildGeometry(0), zoom = 1, centre = 0.56, fit = 1, cyAdj = 0;   // масштаб, висота центра сцени (частка висоти полотна), множник вміщення кільця і центр у пікселях

    function resize() {
      var r = canvas.getBoundingClientRect();
      dpr = window.devicePixelRatio || 1;
      w = Math.max(160, r.width); h = Math.max(160, r.height);
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      dirty = true;
    }

    // Перетягування мишею крутить камеру (не модель): корисно роздивитись плату зверху чи збоку.
    // Подвійний клік більше нічого не робить (раніше він скидав вигляд, і швидкі повторні перетягування «зависали»);
    // вигляд скидає кнопка. Виділення тексту й системне перетягування вимкнено, а кінець жесту ловимо в усіх варіантах.
    canvas.style.userSelect = "none"; canvas.style.webkitUserSelect = "none";
    canvas.addEventListener("dragstart", function (e) { e.preventDefault(); });
    canvas.addEventListener("pointerdown", function (e) {
      e.preventDefault();
      dragging = { x: e.clientX, y: e.clientY };
      try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* не критично */ }
    });
    canvas.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      viewYaw += (e.clientX - dragging.x) * 0.01;
      viewPitch = Math.max(0.15, Math.min(1.5, viewPitch + (e.clientY - dragging.y) * 0.008));
      dragging = { x: e.clientX, y: e.clientY }; dirty = true;
      schedule();   // без цього кадр малювався лише коли щось інше будило цикл (раз на секунду з опитування): «зависання» при швидкому обертанні
    });
    var endDrag = function () { dragging = null; };
    ["pointerup", "pointercancel", "lostpointercapture", "pointerleave"].forEach(function (n) { canvas.addEventListener(n, endDrag); });
    function resetView() { viewYaw = 0; viewPitch = 1.0; dirty = true; schedule(); }

    function project(p, view) {
      var v = mul(view, p), d = 520, k = d / (d + v[1] + 120);
      return [w / 2 + v[0] * k * scale(), cyAdj - v[2] * k * scale(), v[1]];
    }
    function scale() { return zoom * fit * Math.min(w / 190, h / 140); }
    /* Множник «вмістити кільце з підписами в полотно». Коли камеру нахилено майже зверху (перетягування мишею), кільце-компас
       стає майже колом на всю висоту й виходило за край полотна: підпис «від тебе» чи «до тебе» не було видно. Рахуємо, наскільки
       кільце (радіус 90 мм, там стоять підписи) виступає від центра сцени, і лише зменшуємо масштаб; збільшувати не збільшуємо. */
    function ringFit(view) {
      var cx = w / 2, cy = h * centre, up = 0, down = 0, side = 0, i, a, p;
      fit = 1; cyAdj = cy;
      for (i = 0; i < 72; i++) {
        a = i / 72 * Math.PI * 2; p = project([Math.cos(a) * 90, Math.sin(a) * 90, -26], view);
        up = Math.max(up, cy - p[1]); down = Math.max(down, p[1] - cy); side = Math.max(side, Math.abs(p[0] - cx));
      }
      var f = 1, padY = 16, padX = 34;   // запас на висоту й ширину підпису
      var fits = cy - up >= padY && cy + down <= h - padY;
      if (!fits) f = (h - 2 * padY) / (up + down);   // по висоті не вміщається: зсуваємо центр, а коли й так не вистачає, зменшуємо
      if (side > 0) f = Math.min(f, (cx - padX) / side);
      f = Math.max(0.35, Math.min(1, f));
      if (!fits || f < 1) cyAdj = Math.max(padY + up * f, Math.min(h - padY - down * f, cy));   // центр так, щоб кільце лягло між відступами
      return f;
    }

    function drawPoly(pts, fill, stroke) {
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (var i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
      ctx.closePath();
      ctx.fillStyle = fill; ctx.fill();
      if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 1; ctx.stroke(); }
    }
    function shade(hex, f) {
      var n = parseInt(hex.slice(1), 16), r = n >> 16, g = (n >> 8) & 255, b = n & 255;
      f = Math.max(0.25, Math.min(1.25, f));
      return "rgb(" + Math.min(255, Math.round(r * f)) + "," + Math.min(255, Math.round(g * f)) + "," + Math.min(255, Math.round(b * f)) + ")";
    }

    var CAM_Y = -(520 + 120);   // положення камери по осі глибини у системі виду (див. project)
    /* Видимі грані одного паралелепіпеда. Видимість рахуємо з урахуванням перспективи (від позиції камери), а не за
       напрямом погляду: інакше біля країв кадру грані «блимають». Паралелепіпед опуклий, тож усередині однієї
       деталі досить відкинути зворотні грані й намалювати решту від дальньої до ближньої. */
    function boxFaces(part, model, view) {
      var c = part.c, s = part.s, faces = [];
      var sx = s[0] / 2, sy = s[1] / 2, sz = s[2] / 2;
      var def = [  // [нормаль у системі плати, 4 кути]; перша грань — верхня (де деталі й світлодіоди)
        [[0, 0, 1], [[-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]]],
        [[0, 0, -1], [[-1, 1, -1], [1, 1, -1], [1, -1, -1], [-1, -1, -1]]],
        [[1, 0, 0], [[1, -1, -1], [1, 1, -1], [1, 1, 1], [1, -1, 1]]],
        [[-1, 0, 0], [[-1, 1, -1], [-1, -1, -1], [-1, -1, 1], [-1, 1, 1]]],
        [[0, 1, 0], [[1, 1, -1], [-1, 1, -1], [-1, 1, 1], [1, 1, 1]]],
        [[0, -1, 0], [[-1, -1, -1], [1, -1, -1], [1, -1, 1], [-1, -1, 1]]]
      ];
      def.forEach(function (f, idx) {
        var wn = mul(model, f[0]), n = mul(view, wn);
        var fc = mul(view, mul(model, [c[0] + f[0][0] * sx, c[1] + f[0][1] * sy, c[2] + f[0][2] * sz]));
        if (dot(n, [fc[0], fc[1] - CAM_Y, fc[2]]) >= 0) return;   // грань відвернута від камери
        var pts = f[1].map(function (q) {
          return project(mul(model, [c[0] + q[0] * sx, c[1] + q[1] * sy, c[2] + q[2] * sz]), view);
        });
        var depth = pts.reduce(function (acc, p) { return acc + p[2]; }, 0) / 4;
        faces.push({ pts: pts, depth: depth, light: 0.55 + 0.6 * Math.max(0, dot(wn, LIGHT)), part: part, top: idx === 0 });
      });
      faces.sort(function (m, n) { return n.depth - m.depth; });
      return faces;
    }

    function draw() {
      ctx.clearRect(0, 0, w, h);
      var view = matmul(rotX(viewPitch), rotZ(viewYaw));   // камера дивиться вздовж +y після цього повороту
      var model = pose.mat || matmul(rotZ(pose.yaw * Math.PI / 180), tiltMatrix(pose.up));
      fit = ringFit(view);

      // Кільце-компас на «землі»: показує поворот навколо вертикалі.
      var i, a, p, q;
      ctx.lineWidth = 1; ctx.strokeStyle = COLORS.ring;
      ctx.beginPath();
      for (i = 0; i <= 72; i++) {
        a = i / 72 * Math.PI * 2; p = project([Math.cos(a) * 78, Math.sin(a) * 78, -26], view);
        if (i === 0) ctx.moveTo(p[0], p[1]); else ctx.lineTo(p[0], p[1]);
      }
      ctx.stroke();
      ctx.fillStyle = COLORS.ringText; ctx.font = "11px system-ui, sans-serif"; ctx.textAlign = "center";
      [["від тебе", 90], ["до тебе", 270], ["вправо", 0], ["вліво", 180]].forEach(function (m) {
        a = m[1] * Math.PI / 180; p = project([Math.cos(a) * 90, Math.sin(a) * 90, -26], view);
        ctx.fillText(m[0], p[0], p[1] + 4);
      });
      for (i = 0; i < 36; i++) {   // риски через 10°
        a = i / 36 * Math.PI * 2; p = project([Math.cos(a) * 78, Math.sin(a) * 78, -26], view);
        q = project([Math.cos(a) * (i % 9 === 0 ? 72 : 75), Math.sin(a) * (i % 9 === 0 ? 72 : 75), -26], view);
        ctx.beginPath(); ctx.moveTo(p[0], p[1]); ctx.lineTo(q[0], q[1]); ctx.stroke();
      }
      // Тінь під платою.
      ctx.fillStyle = COLORS.shadow; ctx.beginPath();
      for (i = 0; i <= 24; i++) {
        a = i / 24 * Math.PI * 2; p = project([Math.cos(a) * 52, Math.sin(a) * 34, -26], view);
        if (i === 0) ctx.moveTo(p[0], p[1]); else ctx.lineTo(p[0], p[1]);
      }
      ctx.fill();
      // Вісь тяжіння (вниз до землі).
      p = project([0, 0, -26], view); q = project([0, 0, 0], view);
      ctx.strokeStyle = "rgba(255,255,255,.18)"; ctx.setLineDash([3, 4]);
      ctx.beginPath(); ctx.moveTo(p[0], p[1]); ctx.lineTo(q[0], q[1]); ctx.stroke(); ctx.setLineDash([]);

      // Порядок малювання: плата-основа й деталі на ній. Сортувати всі грані разом не можна: велика грань плати має
      // центр ближче/далі за маленькі деталі, і ті «зникають» під нею. Дивимось зверху (верхня грань плати видима):
      // спершу основа, потім деталі від дальньої до ближньої; знизу навпаки (деталі ховаються за основою).
      var base = boxFaces(geo.parts[0], model, view), topVisible = base.some(function (f) { return f.top; });
      var comps = geo.parts.slice(1).map(function (part) {
        var ctr = mul(view, mul(model, part.c));
        return { depth: ctr[1], faces: boxFaces(part, model, view) };
      }).sort(function (m, n) { return n.depth - m.depth; });
      var paint = function (faces) { faces.forEach(function (f) { drawPoly(f.pts, shade(f.part.color, f.light), COLORS.pcbEdge); }); };
      if (topVisible) { paint(base); comps.forEach(function (c) { paint(c.faces); }); }
      else { comps.forEach(function (c) { paint(c.faces); }); paint(base); }

      // Світлодіоди: світяться відповідно до стану (етапи руху).
      if (topVisible) geo.leds.forEach(function (l, k) {   // знизу світлодіодів не видно
        var pp = project(mul(model, l), view), on = leds[k];
        if (on) {
          var g = ctx.createRadialGradient(pp[0], pp[1], 0, pp[0], pp[1], 16);
          g.addColorStop(0, COLORS.led[k]); g.addColorStop(1, "rgba(0,0,0,0)");
          ctx.fillStyle = g; ctx.globalAlpha = .55; ctx.beginPath(); ctx.arc(pp[0], pp[1], 16, 0, 7); ctx.fill(); ctx.globalAlpha = 1;
        }
        ctx.fillStyle = on ? COLORS.led[k] : COLORS.ledOff;
        ctx.beginPath(); ctx.arc(pp[0], pp[1], 3.4, 0, 7); ctx.fill();
      });

      // Осі плати X, Y, Z.
      var o = mul(model, [0, 0, 0]);
      [[[60, 0, 0], "X"], [[0, 50, 0], "Y"], [[0, 0, 36], "Z"]].forEach(function (ax, k) {
        var e = mul(model, ax[0]), a0 = project(o, view), a1 = project(e, view);
        ctx.strokeStyle = COLORS.ax[k]; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(a0[0], a0[1]); ctx.lineTo(a1[0], a1[1]); ctx.stroke();
        ctx.fillStyle = COLORS.ax[k]; ctx.font = "600 12px system-ui, sans-serif"; ctx.textAlign = "center";
        ctx.fillText(ax[1], a1[0] + (a1[0] - a0[0]) * 0.12, a1[1] + (a1[1] - a0[1]) * 0.12 + 4);
      });
    }

    function frame() {
      raf = 0;
      var k = still ? 1 : 0.22, moved = false, i;
      for (i = 0; i < 3; i++) { var d = target.up[i] - pose.up[i]; if (Math.abs(d) > 0.0004) moved = true; pose.up[i] += d * k; }
      pose.up = norm(pose.up);
      var dy = target.yaw - pose.yaw; if (Math.abs(dy) > 0.02) moved = true; pose.yaw += dy * k;
      if (moved || dirty) {
        try { draw(); } catch (err) { if (window.console) console.error(err); }
        dirty = false; schedule();
      }
    }
    function schedule() { if (!raf) raf = requestAnimationFrame(frame); }

    var ro = (typeof ResizeObserver !== "undefined") ? new ResizeObserver(function () { resize(); schedule(); }) : null;
    if (ro) ro.observe(canvas); else window.addEventListener("resize", function () { resize(); schedule(); });
    resize(); schedule();

    return {
      /* up: вектор «вгору» у системі плати (напрям, який міряє акселерометр у спокої); yawDeg: поворот навколо вертикалі. */
      setPose: function (up, yawDeg, jump) {
        pose.mat = null;
        if (up && Math.hypot(up[0], up[1], up[2]) > 0.2) target.up = norm(up);
        if (typeof yawDeg === "number") target.yaw = yawDeg;
        still = !!jump;
        if (jump) { pose.up = target.up.slice(); pose.yaw = target.yaw; }
        dirty = true; schedule();
      },
      /* Повна орієнтація: матриця 3x3 «плата -> світ» (з фільтра живого потоку), без згладжування: фільтр сам плавний. */
      setMatrix: function (R) { pose.mat = R; dirty = true; schedule(); },
      /* turn: 0 = довгий бік плати ліворуч-праворуч, 90 = від тебе до тебе (див. buildGeometry). */
      setGeometry: function (turn) { geo = buildGeometry(turn ? 90 : 0); dirty = true; schedule(); },
      setLeds: function (arr) { leds = arr.map(Boolean); dirty = true; schedule(); },
      redraw: function () { resize(); dirty = true; schedule(); },
      visible: function () { return canvas.offsetParent !== null; },
      resetView: resetView,
      /* Кут камери: поворот навколо вертикалі й нахил (рад). Провідник калібрування дивиться трохи збоку, щоб було видно
         й плату на правому ребрі (спереду вона виглядає тонкою рискою). */
      setView: function (yaw, pitch, z, c) { viewYaw = yaw; viewPitch = pitch; zoom = z || 1; centre = c || 0.56; dirty = true; schedule(); }
    };
  }

  window.Board3D = { create: createBoard };
})();
