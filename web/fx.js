/* JobHunt · эффекты интерфейса: заставка, тема, индикатор вкладок, появление списков, скелетоны,
   счётчики, конфетти и горячие клавиши. Автор — gonov. */
(function () {
  'use strict';
  var REPO = 'https://github.com/Root010qwe/jobhunt';
  var reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  var calm = function () { return reduce.matches; };
  var $ = function (s, r) { return (r || document).querySelector(s); };

  /* ---------- тема: авто → светлая → тёмная ---------- */
  var THEMES = ['auto', 'light', 'dark'];
  var THEME_T = { auto: 'Тема: как в системе', light: 'Тема: светлая', dark: 'Тема: тёмная' };
  function applyTheme(t) {
    if (t === 'auto') document.documentElement.removeAttribute('data-theme');
    else document.documentElement.setAttribute('data-theme', t);
    var b = $('#theme'); if (b) { b.dataset.t = t; b.title = THEME_T[t]; b.setAttribute('aria-label', THEME_T[t]); }
  }
  var theme = 'auto'; try { theme = localStorage.getItem('jh.theme') || 'auto'; } catch (e) {}
  applyTheme(theme);
  function cycleTheme() {
    theme = THEMES[(THEMES.indexOf(theme) + 1) % 3];
    try { localStorage.setItem('jh.theme', theme); } catch (e) {}
    if (document.startViewTransition && !calm()) document.startViewTransition(function () { applyTheme(theme); });
    else applyTheme(theme);
  }

  /* ---------- заставка: один раз за сессию ---------- */
  var splashAt = Date.now();
  function hideSplash() {
    var s = $('#splash'); if (!s) return;
    var wait = Math.max(0, 900 - (Date.now() - splashAt));
    setTimeout(function () { s.classList.add('out'); setTimeout(function () { s.remove(); }, 450); }, calm() ? 0 : wait);
  }
  function initSplash() {
    var s = $('#splash'); if (!s) return;
    var seen = false; try { seen = sessionStorage.getItem('jh.splash'); sessionStorage.setItem('jh.splash', '1'); } catch (e) {}
    if (seen || calm()) { s.remove(); return; }
    setTimeout(hideSplash, 2500);  // страховка, если сервер долго молчит
  }

  /* ---------- индикатор активной вкладки ---------- */
  function moveTabInd() {
    var ind = $('#tab-ind'), sel = $('.tabs [aria-selected="true"]');
    if (!ind || !sel) return;
    ind.style.width = sel.offsetWidth + 'px';
    ind.style.height = sel.offsetHeight + 'px';
    ind.style.transform = 'translate(' + sel.offsetLeft + 'px,' + sel.offsetTop + 'px)';
    ind.classList.add('on');
  }

  /* ---------- появление списков лесенкой ---------- */
  function stagger(el) {
    if (!el || calm()) return;
    Array.prototype.forEach.call(el.children, function (c, i) { c.style.setProperty('--i', Math.min(i, 14)); });
    el.classList.remove('stagger'); void el.offsetWidth; el.classList.add('stagger');
    clearTimeout(el._st); el._st = setTimeout(function () { el.classList.remove('stagger'); }, 1200);
  }

  /* ---------- скелетоны на время загрузки ---------- */
  function skel(el, n, kind) {
    if (!el) return;
    var h = '';
    for (var i = 0; i < (n || 4); i++) {
      h += '<div class="sk sk-' + (kind || 'row') + '" aria-hidden="true"><span class="sk-l" style="width:' + [62, 78, 54, 70, 66][i % 5] + '%"></span>' +
        '<span class="sk-l thin" style="width:' + [34, 46, 28, 40, 52][i % 5] + '%"></span></div>';
    }
    el.innerHTML = '<div class="sk-wrap" role="status" aria-label="Загрузка">' + h + '</div>';
  }

  /* ---------- счётчики ---------- */
  function countUp(el, to) {
    if (!el) return;
    var from = +el.dataset.v || 0; el.dataset.v = to;
    if (calm() || from === to) { el.textContent = to; return; }
    var t0 = performance.now(), dur = 650;
    (function step(t) {
      var k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3);
      el.textContent = Math.round(from + (to - from) * e);
      if (k < 1) requestAnimationFrame(step);
    })(t0);
  }

  /* ---------- конфетти для оффера ---------- */
  function confetti(x, y) {
    if (calm()) return;
    var c = document.createElement('canvas'), dpr = window.devicePixelRatio || 1;
    c.className = 'confetti'; c.width = innerWidth * dpr; c.height = innerHeight * dpr;
    document.body.appendChild(c);
    var g = c.getContext('2d'); g.scale(dpr, dpr);
    var cs = getComputedStyle(document.documentElement);
    var colors = ['--accent', '--s-offer-dot', '--s-interview-dot', '--s-test-dot', '--s-screening-dot', '--s-rejected-dot']
      .map(function (v) { return cs.getPropertyValue(v).trim() || '#3F63E0'; });
    x = x == null ? innerWidth / 2 : x; y = y == null ? innerHeight / 3 : y;
    var ps = [];
    for (var i = 0; i < 140; i++) {
      var a = Math.random() * Math.PI * 2, v = 4 + Math.random() * 9;
      ps.push({ x: x, y: y, vx: Math.cos(a) * v, vy: Math.sin(a) * v - 6, w: 5 + Math.random() * 6, h: 3 + Math.random() * 4,
        r: Math.random() * 6, vr: (Math.random() - 0.5) * 0.4, c: colors[i % colors.length], life: 0 });
    }
    var t0 = performance.now();
    (function frame(t) {
      var el = t - t0; g.clearRect(0, 0, innerWidth, innerHeight);
      ps.forEach(function (p) {
        p.vy += 0.28; p.vx *= 0.985; p.vy *= 0.985; p.x += p.vx; p.y += p.vy; p.r += p.vr;
        g.save(); g.translate(p.x, p.y); g.rotate(p.r); g.globalAlpha = Math.max(0, 1 - el / 2600);
        g.fillStyle = p.c; g.fillRect(-p.w / 2, -p.h / 2, p.w, p.h); g.restore();
      });
      if (el < 2600) requestAnimationFrame(frame); else c.remove();
    })(t0);
  }

  /* ---------- горячие клавиши ---------- */
  var TABS = ['today', 'apps', 'vac', 'kb', 'res', 'prof'];
  function typing(e) { var t = e.target; return t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)); }
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && $('#keys') && !$('#keys').hidden) { $('#keys').hidden = true; return; }
    if (e.metaKey || e.ctrlKey || e.altKey || typing(e)) return;
    var n = +e.key;
    if (n >= 1 && n <= 6) { var b = $('.tabs [data-tab="' + TABS[n - 1] + '"]'); if (b) { b.click(); e.preventDefault(); } return; }
    if (e.key === '/') {
      var v = $('.view:not([hidden])'), s = v && v.querySelector('input[type="search"], #kq-text, #m-req');
      if (s) { e.preventDefault(); s.focus(); s.select && s.select(); }
      return;
    }
    if ((e.key === 'n' || e.key === 'т') && !$('#v-apps').hidden) { e.preventDefault(); $('#add').click(); return; }
    if (e.key === 't' || e.key === 'е') { cycleTheme(); return; }
    if (e.key === '?') { var k = $('#keys'); if (k) k.hidden = !k.hidden; }
  });

  /* ---------- подпись в консоли ---------- */
  try {
    console.log('%c JobHunt %c by gonov · ' + REPO,
      'background:linear-gradient(90deg,#2F45C5,#1E9AA5);color:#fff;font-weight:700;padding:4px 8px;border-radius:6px',
      'color:#5B675F;padding:4px');
  } catch (e) {}

  window.addEventListener('resize', moveTabInd);
  document.addEventListener('DOMContentLoaded', function () {
    initSplash();
    var tb = $('#theme'); if (tb) { tb.addEventListener('click', cycleTheme); applyTheme(theme); }
    var kc = $('#keys-close'); if (kc) kc.addEventListener('click', function () { $('#keys').hidden = true; });
    var kd = $('#keys'); if (kd) kd.addEventListener('click', function (e) { if (e.target === kd) kd.hidden = true; });
    var kb = $('#keys-open'); if (kb) kb.addEventListener('click', function () { $('#keys').hidden = false; });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(moveTabInd);
  });

  window.JH = { stagger: stagger, skel: skel, countUp: countUp, confetti: confetti, moveTabInd: moveTabInd, hideSplash: hideSplash, calm: calm };
})();
