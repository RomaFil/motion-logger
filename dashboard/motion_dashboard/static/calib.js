"use strict";
/* Покроковий провідник калібрування (розділ «Калібр.»): один крок на екрані, дві моделі поруч («постав ось так» і «твоя плата
   зараз»), одна головна дія. Розрахунки й записи робить сервер (wizard.py, orientation.py); тут лише показ і кнопки.
   Тексти розраховані на людину, яка калібрує вперше. Дані з сервера вставляються лише через textContent. */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var STEPS = [
    { id: "axes", name: "Положення", title: "Крок 1 із 4. Покажи датчику, де верх і де боки" },
    { id: "spin", name: "Оберти", title: "Крок 2 із 4. Навчи датчик рахувати повороти" },
    { id: "level", name: "Рівень", title: "Крок 3 із 4. Скажи, що вважати рівним" },
    { id: "heading", name: "Напрям", title: "Крок 4 із 4. Покажи, де «від тебе»" },
    { id: "done", name: "Готово", title: "Перевір, що вийшло" }
  ];
  // Орієнтація моделі-зразка: матриця «плата -> світ» (світ: x вправо, y від тебе, z вгору).
  var FLAT = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
  var POSE = {
    top: FLAT, home: FLAT,
    front: [[1, 0, 0], [0, 0, -1], [0, 1, 0]],     // стоїть на ближньому ребрі, кришка дивиться на тебе
    back: [[1, 0, 0], [0, 0, 1], [0, -1, 0]],      // на далекому, кришка дивиться від тебе
    right: [[0, 0, 1], [0, 1, 0], [-1, 0, 0]]      // на правому, кришка дивиться праворуч
  };
  var AXES_TEXT = {
    top: { name: "Рівно, кришкою вгору", how: "Поклади плату на стіл перед собою кришкою (деталями) вгору. Це «домашнє» положення: запам'ятай, як вона лежить." },
    front: { name: "На ближнє ребро", how: "Постав плату вертикально на край, що ближче до тебе. Кришка дивиться на тебе. Притримуй рукою." },
    back: { name: "На дальнє ребро", how: "Тепер на край, що далі від тебе. Кришка дивиться від тебе. Притримуй рукою." },
    right: { name: "На праве ребро", how: "Постав на правий край. Кришка дивиться праворуч. Притримуй рукою." },
    home: { name: "Знову додому", how: "Поклади плату так само, як на самому початку, і не чіпай." }
  };
  var SPIN_TEXT = {
    front: { name: "На ближньому ребрі", how: "Постав на ближнє ребро (кришка дивиться на тебе) і тримай нерухомо." },
    right: { name: "На правому ребрі", how: "Постав на праве ребро (кришка дивиться праворуч) і тримай нерухомо." },
    top: { name: "Рівно, кришкою вгору", how: "Поклади в домашнє положення й не чіпай." }
  };
  var ORDER = { axes: ["top", "front", "back", "right", "home"], spin: ["front", "right", "top"] };

  var api = null, goal = null, live = null, screen = "start", wiz = null, watched = null, headingDone = false, available = true, savedKey = null;

  function orientation() { var s = api.snapshot(); return s && s.orientation ? s.orientation : null; }
  function doneMap() {
    var o = orientation();
    return { axes: !!o, spin: !!(o && o.gyro_scale), level: !!(o && o.level_deg != null), heading: headingDone };
  }
  function running() { return !!wiz && wiz.state === "running"; }
  function turns() { var t = document.querySelector("input[name=spin-turns]:checked"); return t ? +t.value : 2; }
  function when(unix) { return new Date(unix * 1000).toLocaleString("uk-UA", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" }); }
  function note(id, ok, text) { var e = $(id); e.textContent = text || ""; e.className = "result " + (ok ? "ok" : "bad"); }

  function go(id) {
    if (running() && id !== wiz.mode) return;      // поки майстер працює, з його кроку не йдемо
    screen = id; render();
    if (live) live.redraw();
    if (goal) goal.redraw();
  }

  function showGoal(key) {
    var turn = !!(orientation() && orientation().long_side === "away");
    var chosen = document.querySelector("input[name=wiz-long]:checked");
    if (screen === "axes" && chosen) turn = chosen.value === "away";
    goal.setGeometry(turn);
    goal.setMatrix(POSE[key] || FLAT);
  }

  // ------------------------------------------------------------------------------------------ верхня смужка кроків
  function renderStepper() {
    var d = doneMap();
    Array.prototype.forEach.call($("cg-stepper").querySelectorAll("button"), function (b) {
      var id = b.getAttribute("data-step"), isDone = !!d[id];
      b.classList.toggle("done", isDone);
      if (id === screen) b.setAttribute("aria-current", "step"); else b.removeAttribute("aria-current");
      b.querySelector(".num").textContent = isDone ? "✓" : id === "done" ? "★" : String(STEPS.map(function (s) { return s.id; }).indexOf(id) + 1);
      b.disabled = running() && id !== wiz.mode;
    });
  }

  function renderStart() {
    var o = orientation(), d = doneMap();
    var first = !d.axes ? "axes" : !d.spin ? "spin" : !d.level ? "level" : "done";
    $("cg-have").textContent = o
      ? "Калібрування вже збережене (" + when(o.updated_unix || o.created_unix) + "). Якщо модель повторює рухи плати правильно, нічого проходити не треба."
      : "Калібрування ще нема. Почни з кроку 1.";
    $("cg-begin").textContent = !o ? "Почати з кроку 1" : first === "done" ? "Перевірити модель" : "Продовжити з кроку " + (STEPS.map(function (s) { return s.id; }).indexOf(first) + 1);
    $("cg-begin").setAttribute("data-go", first);
    $("cg-redo").hidden = !o;
    ["axes", "spin", "level"].forEach(function (id) {
      var e = $("cg-sum-" + id); e.textContent = d[id] ? "✓ зроблено" : "ще ні"; e.className = "tag" + (d[id] ? " cur" : "");
    });
  }

  // ------------------------------------------------------------------------------------------ кроки з майстром (1 і 2)
  function ledText(st) {
    if (!st.led) return "Світлодіоди плати зараз не показують хід: дивись на екран.";
    if (st.phase === "wait") return "Світлодіоди: усі три блимають. Це означає «перекладай».";
    if (st.phase === "capture") return st.mode === "spin" ? "Світлодіоди: біжать 1 → 2 → 3. Це означає «крути»." : "Світлодіоди: біжать 1 → 2 → 3. Це означає «не рухай».";
    if (st.phase === "ok") return "Світлодіоди: усі три горять. Положення прийнято.";
    if (st.phase === "error") return "Світлодіоди: 1 і 3 швидко по черзі. Не вийшло, зараз буде повтор.";
    return "";
  }

  /* Те, що показати у великому віконці «що робити зараз» і яке положення намалювати зразком. */
  function nowBox(mode) {
    var st = wiz && wiz.mode === mode && (wiz.state === "running" || wiz.started === watched) ? wiz : null;
    var texts = mode === "spin" ? SPIN_TEXT : AXES_TEXT, n = turns();
    var out = { cls: "idle", title: "", text: "", hint: "", led: "", progress: null, progressText: "", key: ORDER[mode][0], statuses: null };
    if (!st) {
      if (mode === "spin" && !orientation()) { out.title = "Спершу крок 1"; out.text = "Без нього дашборд не знає, де в датчика боки."; }
      else if (doneMap()[mode]) { out.cls = "done"; out.title = "Цей крок уже зроблений"; out.text = "Можна йти далі. Кнопка «Пройти заново» замінить збережений результат."; }
      else { out.title = "Натисни «Почати»"; out.text = mode === "spin" ? "Дашборд сам підкаже, як поставити плату і коли крутити." : "Далі лише перекладай плату: кнопки натискати не треба."; }
      return out;
    }
    out.statuses = st.steps;
    var cur = st.steps[st.step] || st.steps[0], t = texts[cur.id] || { name: cur.short, how: cur.title };
    out.key = cur.id;
    if (st.state === "done") {
      out.cls = "done"; out.key = ORDER[mode][ORDER[mode].length - 1]; out.title = "Готово!";
      if (mode === "axes") out.text = "Дашборд тепер знає боки плати. Якість: " + (st.result && st.result.quality || "—") + "." +
        (st.result && st.result.quality !== "добра" && st.result.quality !== "прийнятна" ? " Краще пройти крок ще раз, тримаючи плату рівніше." : "");
      else out.text = "Повороти відкалібровані. Поправки по X, Y, Z: " + st.result.gyro_scale.map(function (k) { return api.num(k, 3); }).join(" · ") + " (що ближче до 1, то точніший був датчик).";
      return out;
    }
    if (st.state === "failed") { out.cls = "failed"; out.title = "Не вийшло"; out.text = st.error || st.message; out.hint = "Нічого не зламано. Натисни «Почати» ще раз."; return out; }
    if (st.state === "cancelled") { out.cls = "cancelled"; out.title = "Скасовано"; out.text = "Запис на платі повернувся. Можна почати знову."; return out; }
    var count = "Положення " + (st.step + 1) + " з " + st.steps.length + ": " + t.name;
    out.cls = st.phase; out.led = ledText(st);
    if (st.phase === "wait") {
      out.title = count; out.text = t.how;
      var m = st.message || "";
      if (/рухається/.test(m)) out.hint = "Плата ще рухається. Притримай і не ворушись.";
      else if (/Тримай нерухомо/.test(m)) out.hint = "Так, правильно! Ще секунду не рухай.";
      else if (/Плата стоїть, але/.test(m)) out.hint = "Це поки не те положення. Порівняй свою модель зі зразком.";
    } else if (st.phase === "capture" && mode === "spin") {
      out.title = "Крути плату по столу: " + (st.turns === 1 ? "1 повний оберт" : "2 повні оберти");
      out.text = "Крути, як дзиґу: не відривай від столу й не нахиляй. Повернись у точку старту, не рухай і натисни «Оберт закінчено» (або пробіл). Лічильник нижче лише підказує, дашборд сам кінець не вгадує.";
      out.progress = st.progress / (st.bar_max || 1);
      out.progressText = "Накручено " + api.num(st.progress, 0) + "° із " + api.num(st.bar_max, 0) + "°";
      out.finish = !!st.can_finish;
      out.hint = st.notice || (st.progress > 1.25 * st.bar_max ? "Це вже більше, ніж треба. Зупинись у точці старту й натисни «Оберт закінчено»." : "");
    } else if (st.phase === "capture") {
      out.title = "Не рухай, записую…"; out.text = count;
      out.progress = st.progress / (st.capture_s || 1);
      out.progressText = api.num(st.progress, 0) + " с із " + api.num(st.capture_s, 0) + " с";
    } else if (st.phase === "ok") { out.title = "Є! Положення прийнято"; out.text = "Зараз покажу наступне."; }
    else if (st.phase === "error") { out.title = "Ой, плата ворухнулась"; out.text = "Повторимо це саме положення: " + t.name.toLowerCase() + "."; out.hint = st.message; }
    else { out.title = "Рахую…"; out.text = "Кілька секунд."; }
    return out;
  }

  function renderWizardStep(mode) {
    var b = nowBox(mode), box = $("wiz-banner");
    box.className = "wiz-banner " + b.cls;
    $("wiz-title").textContent = b.title; $("wiz-text").textContent = b.text;
    $("wiz-hint").textContent = b.hint; $("wiz-led").textContent = b.led;
    $("wiz-bar").hidden = b.progress == null;
    $("wiz-bar-fill").style.width = Math.round(100 * Math.min(1, b.progress || 0)) + "%";
    $("wiz-progress").textContent = b.progressText;
    var texts = mode === "spin" ? SPIN_TEXT : AXES_TEXT, ol = $("wiz-steps");
    api.clear(ol);
    ORDER[mode].forEach(function (id, i) {
      var s = b.statuses ? b.statuses[i].status : "pending";
      ol.appendChild(api.h("li", { "class": s }, api.h("span", { "class": "mark", text: s === "done" ? "✓" : s === "failed" ? "✗" : String(i + 1) }), api.h("span", { text: texts[id].name })));
    });
    showGoal(b.key);
    var run = running(), blocked = !available || (mode === "spin" && !orientation());
    var main = $("cg-main");
    main.hidden = run;
    main.disabled = blocked;
    main.textContent = doneMap()[mode] ? "Пройти заново" : "Почати";
    main.className = "btn " + (doneMap()[mode] ? "" : "primary big");
    $("wiz-cancel").hidden = !run;
    $("cg-finish").hidden = !(b.finish && mode === "spin");
    if (!available) { $("wiz-title").textContent = "Калібрування зараз недоступне"; $("wiz-text").textContent = "Потрібна ввімкнена плата й дашборд, запущений з --ssh (без --no-live)."; }
  }

  // ------------------------------------------------------------------------------------------ усе разом
  function render() {
    if (!api) return;
    var cur = orientation(), key = cur ? cur.created_unix + ":" + (cur.updated_unix || 0) : "";
    if (savedKey !== null && key !== savedKey) headingDone = false;   // зміна кроків 1–3 перезапускає фільтр: напрям треба задати знову
    savedKey = key;
    var wizardStep = screen === "axes" || screen === "spin";
    Array.prototype.forEach.call(document.querySelectorAll("#cg-panel [data-screen]"), function (e) {
      e.hidden = e.getAttribute("data-screen").split(" ").indexOf(screen) < 0;
    });
    // поки майстер працює, лишаються тільки підказка й моделі: пояснення та вибір уже прочитані
    if (running()) Array.prototype.forEach.call(document.querySelectorAll("#cg-panel .cg-why, #cg-panel .cg-choice"), function (e) { e.hidden = true; });
    renderStepper();
    var meta = STEPS.filter(function (s) { return s.id === screen; })[0];
    $("cg-title").textContent = meta ? meta.title : "Що таке калібрування й навіщо воно";
    $("cg-stages").hidden = screen === "start";
    $("cg-precal").hidden = !!orientation();
    $("cg-goal-fig").hidden = screen === "done";
    $("cg-goal-cap").textContent = screen === "heading" ? "Поклади ось так: жовта смужка до тебе" : screen === "level" ? "Поклади так, як вона лежить зазвичай" : "Постав ось так";
    if (screen === "start") renderStart();
    if (wizardStep) renderWizardStep(screen);
    else if (screen !== "start" && screen !== "done") showGoal("top");
    var o = orientation();
    if (screen === "level") {
      $("lvl-set").disabled = !o || running();
      $("cg-level-state").textContent = !o ? "Спершу пройди крок 1." : o.level_deg != null ? "✓ Рівень уже заданий (виправлено нахил " + api.num(o.level_deg, 1) + "°)." : "";
    }
    if (screen === "heading") $("align-calib").disabled = !window.LiveView.active();
    // нижні кнопки «Назад» і «Далі»
    var i = STEPS.map(function (s) { return s.id; }).indexOf(screen);
    document.querySelector("#cg-panel .cg-foot").hidden = screen === "start";
    var next = $("cg-next");
    next.hidden = screen === "start" || screen === "done";
    if (!next.hidden) {
      var finished = !!doneMap()[screen];
      next.textContent = finished ? "Далі →" : screen === "axes" ? "Далі" : "Пропустити";
      next.disabled = running() || (screen === "axes" && !finished);
      next.className = "btn" + (finished ? " primary" : " ghost");
    }
    $("cg-back").disabled = running();
    $("cg-back").setAttribute("data-go", i <= 0 ? "start" : STEPS[i - 1].id);
    next.setAttribute("data-go", i < 0 || i >= STEPS.length - 1 ? "done" : STEPS[i + 1].id);
    $("ori-reset").disabled = !o || running();
    $("cg-summary-saved").textContent = o ? "Збережено " + when(o.updated_unix || o.created_unix) + "." : "Осі ще не збережені: пройди крок 1.";
  }

  function onWizard(st) {
    var before = wiz && wiz.state;
    wiz = st; available = true;
    if (st.state === "running") { watched = st.started; if (screen !== st.mode) screen = st.mode; }
    render();
    if (before === "running" && st.state !== "running") api.refresh();
  }
  function poll() {
    if (!api.visible()) return;
    api.getJSON("/api/calibration/wizard").then(onWizard).catch(function () { wiz = null; available = false; render(); });
  }

  function startWizard(mode) {
    var o = orientation();
    var launch = function () {
      var body = mode === "spin" ? { mode: "spin", turns: turns() } : { long_side: (document.querySelector("input[name=wiz-long]:checked") || {}).value || "away" };
      api.postJSON("/api/calibration/wizard/start", body).then(function (r) {
        if (r.ok) { watched = r.status.started; headingDone = mode === "axes" ? false : headingDone; onWizard(r.status); } else { $("wiz-hint").textContent = r.error; }
      });
    };
    if (mode === "axes" && o) {
      api.confirm("Пройти крок 1 заново?", "Нове калібрування замінить збережене. Кроки 2 і 3 після цього треба буде повторити. Поки триває крок, запис на платі стоїть на паузі.", "Пройти заново").then(function (ok) { if (ok) launch(); });
    } else launch();
  }

  function init(options) {
    api = options;
    goal = window.Board3D.create($("board-goal"));
    live = options.liveBoard;
    // однаковий вигляд обох сцен, інакше їх важко порівнювати; масштаб менший, щоб усі чотири напрями вміщались
    goal.setView(-0.5, 0.95, 0.8, 0.5); live.setView(-0.5, 0.95, 0.8, 0.5);
    var stepper = $("cg-stepper");
    STEPS.forEach(function (s) {
      var b = api.h("button", { type: "button", "data-step": s.id, onclick: function () { go(s.id); } }, api.h("span", { "class": "num" }), api.h("span", { "class": "lbl", text: s.name }));
      stepper.appendChild(api.h("li", {}, b));
    });
    ["cg-begin", "cg-back", "cg-next"].forEach(function (id) { $(id).addEventListener("click", function () { go($(id).getAttribute("data-go")); }); });
    $("cg-redo").addEventListener("click", function () { go("axes"); });
    $("cg-about").addEventListener("click", function () { go("start"); });
    $("cg-main").addEventListener("click", function () { startWizard(screen); });
    // «Оберт закінчено»: кінець оберту каже людина (за паузою його не вгадати: плату перехоплюють посеред оберту).
    // Кнопка на екрані, а не на платі: натискання на платі зрушило б її.
    var finishSpin = function () {
      api.postJSON("/api/calibration/wizard/finish", {}).then(function (r) { if (r.status) onWizard(r.status); });
    };
    $("cg-finish").addEventListener("click", finishSpin);
    document.addEventListener("keydown", function (e) {
      if (e.key !== " " || e.repeat || !api.visible() || !running() || wiz.mode !== "spin" || !wiz.can_finish) return;
      var t = e.target && e.target.tagName;
      if (t === "INPUT" || t === "SELECT" || t === "TEXTAREA" || t === "BUTTON" || t === "SUMMARY" || t === "A") return;   // там пробіл має своє значення
      e.preventDefault(); finishSpin();
    });
    $("wiz-cancel").addEventListener("click", function () {
      $("wiz-cancel").disabled = true;
      api.postJSON("/api/calibration/wizard/cancel", {}).then(function (r) { $("wiz-cancel").disabled = false; if (r.status) onWizard(r.status); });
    });
    Array.prototype.forEach.call(document.querySelectorAll("input[name=wiz-long], input[name=spin-turns]"), function (r) { r.addEventListener("change", render); });
    var saved = orientation(), radio = saved && document.querySelector("input[name=wiz-long][value='" + saved.long_side + "']");
    if (radio) radio.checked = true;
    $("lvl-set").addEventListener("click", function () {
      api.postJSON("/api/calibration/orientation/level", {}).then(function (r) {
        note("cg-level-result", r.ok, r.ok ? "Готово: нахил " + api.num(r.level_deg, 1) + "° тепер вважається нулем." : r.error);
        api.refresh();
      });
    });
    $("align-calib").addEventListener("click", function () {
      window.LiveView.alignHeading(); headingDone = true;
      note("cg-heading-result", true, "Готово: модель тепер дивиться «від тебе».");
      render();
    });
    $("align-live").addEventListener("click", function () { window.LiveView.alignHeading(); headingDone = true; render(); });   // та сама дія на «Зараз»
    // Напрям зберігається в браузері: після перезавантаження сторінки чи перемикання розділів він відновлюється сам
    window.LiveView.onHeadingRestored = function (what) {
      headingDone = true;
      note("cg-heading-result", true, what.charAt(0).toUpperCase() + what.slice(1) + ". Якщо плату після цього крутили, натисни «Вирівняти» ще раз.");
      render();
    };
    $("ori-reset").addEventListener("click", function () {
      api.confirm("Стерти калібрування осей?", "Зітруться кроки 1, 2 і 3. Щоб повернути, їх треба пройти заново.", "Стерти").then(function (ok) {
        if (ok) api.postJSON("/api/calibration/orientation/reset", {}).then(function () { headingDone = false; watched = null; api.refresh(); });
      });
    });
    render();
    setInterval(poll, 500);
  }

  window.CalibGuide = { init: init, render: render, poses: POSE };
})();
