/* JobHunt · онбординг: чек-лист первого запуска. Шаги отмечаются сами по состоянию на сервере. */
(function () {
  'use strict';
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var state = null, openExt = false;

  var STEPS = [
    { k: 'profile', t: 'Заполните профиль', d: 'ФИО, почта и телефон — расширение подставит их в формы откликов.',
      btn: 'Открыть профиль', go: function () { tab('prof', '#pform'); } },
    { k: 'resume', t: 'Загрузите резюме', d: 'PDF или DOCX. Затем «Собрать из основного резюме» — получится мастер-резюме, из него собираются версии под вакансии.',
      btn: 'К резюме', go: function () { tab('res'); } },
    { k: 'search', t: 'Опишите, кого ищете', d: 'Опыт, целевые роли, грейд и домены. По этому тексту ИИ оценивает каждую вакансию от 0 до 100.',
      btn: 'Настроить', go: function () { tab('prof', '#sp-form'); } },
    { k: 'extension', t: 'Установите расширение', d: 'Оно заполняет формы откликов на сайтах компаний и hh.ru в один клик.', ext: true },
    { k: 'crawl', t: 'Запустите бота вакансий', d: 'Обойдёт hh.ru и карьерные сайты ~90 компаний за 2–3 минуты. Дальше — сам каждые 6 часов.',
      btn: 'Запустить', go: function () { fetch('/api/crawl', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); tab('vac'); } },
    { k: 'ai', t: 'Подключите ИИ', opt: true, d: 'Для резюме и писем под вакансию нужен Claude Code: установите его и один раз войдите командой claude в терминале. Без ИИ работают трекер, бот и расширение.',
      btn: 'Как установить ↗', href: 'https://docs.claude.com/en/docs/claude-code' }
  ];

  function tab(name, scrollTo) {
    close();
    var b = $('.tabs [data-tab="' + name + '"]'); if (b) b.click();
    if (scrollTo) setTimeout(function () { var el = $(scrollTo); if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 450);
  }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function required() { return STEPS.filter(function (s) { return !s.opt; }); }
  function doneReq() { return required().filter(function (s) { return state.steps[s.k]; }).length; }

  function load() {
    return fetch('/api/onboarding').then(function (r) { return r.json(); }).then(function (d) {
      state = d;
      document.querySelectorAll('.ext-path').forEach(function (el) { el.textContent = d.extension_path; });
      renderPill(); if (!$('#onb').hidden) render();
      return d;
    });
  }

  function renderPill() {
    var p = $('#onb-pill'), n = doneReq(), all = required().length;
    p.hidden = n >= all;
    $('#onb-pill-n').textContent = n + '/' + all;
    p.style.setProperty('--p', Math.round(n / all * 100));
  }

  function render() {
    var n = doneReq(), all = required().length, next = STEPS.find(function (s) { return !s.opt && !state.steps[s.k]; });
    $('#onb-bar').style.width = Math.round(n / all * 100) + '%';
    $('#onb-count').textContent = n >= all ? 'Всё готово — можно откликаться' : 'Готово ' + n + ' из ' + all + ' · около 10 минут';
    $('#onb-list').innerHTML = STEPS.map(function (s, i) {
      var ok = state.steps[s.k], cur = next && next.k === s.k;
      var act = s.ext ? '<button type="button" class="mini" data-o="ext">' + (openExt ? 'Свернуть' : 'Как установить') + '</button>'
        : s.href ? '<a class="mini" href="' + s.href + '" target="_blank" rel="noopener">' + s.btn + '</a>'
        : '<button type="button" class="' + (cur ? 'btn primary' : 'mini') + '" data-o="' + s.k + '">' + s.btn + '</button>';
      var ext = s.ext && (openExt || cur && !ok) ? extHtml() : '';
      return '<li class="onb-step' + (ok ? ' ok' : '') + (cur ? ' cur' : '') + '" style="--i:' + i + '">' +
        '<span class="onb-mark" aria-hidden="true">' + (ok ? '✓' : i + 1) + '</span>' +
        '<div class="onb-body"><div class="onb-t">' + s.t + (s.opt ? ' <span class="onb-opt">по желанию</span>' : '') + '</div>' +
        '<div class="onb-d">' + s.d + '</div>' + ext + '</div>' +
        '<div class="onb-a">' + (ok ? '<span class="onb-done">Готово</span>' : act) + '</div></li>';
    }).join('');
    var l = $('#onb-list'); if (l._r) l.classList.add('static'); l._r = true;
  }

  function extHtml() {
    var path = state.extension_path;
    return '<ol class="onb-ext">' +
      '<li>Откройте в Chrome (Arc, Яндекс Браузер, Edge — тоже подойдут) адрес <code>chrome://extensions</code> ' +
      '<button type="button" class="lnk ghost" data-copy="chrome://extensions">скопировать</button></li>' +
      '<li>Справа вверху включите <b>«Режим разработчика»</b>.</li>' +
      '<li>Нажмите <b>«Загрузить распакованное расширение»</b> и выберите папку<br><code class="onb-path">' + esc(path) + '</code> ' +
      '<button type="button" class="lnk ghost" data-copy="' + esc(path) + '">скопировать путь</button></li>' +
      '<li>Закрепите значок JobHunt на панели браузера и нажмите <b>«Проверить»</b>.</li></ol>' +
      '<div class="onb-ext-a"><button type="button" class="btn primary" data-o="check">Проверить</button><span class="hint" id="onb-ext-st"></span></div>';
  }

  function open() { $('#onb').hidden = false; load().then(render); try { localStorage.setItem('jh.onb', '1'); } catch (e) {} }
  function close() { $('#onb').hidden = true; $('#onb-list').classList.remove('static'); $('#onb-list')._r = false; }

  document.addEventListener('DOMContentLoaded', function () {
    $('#onb-pill').addEventListener('click', open);
    $('#onb-close').addEventListener('click', close);
    $('#onb-later').addEventListener('click', close);
    $('#onb').addEventListener('click', function (e) {
      if (e.target.id === 'onb') { close(); return; }
      var c = e.target.closest('[data-copy]');
      if (c) { navigator.clipboard.writeText(c.dataset.copy).then(function () { c.textContent = 'скопировано ✓'; }); return; }
      var b = e.target.closest('[data-o]'); if (!b) return;
      var k = b.dataset.o;
      if (k === 'ext') { openExt = !openExt; render(); return; }
      if (k === 'check') {
        $('#onb-ext-st').textContent = 'Проверяю…';
        load().then(function (d) {
          if (d.steps.extension) { render(); if (window.JH) JH.confetti(); }
          else $('#onb-ext-st').textContent = 'Пока не вижу расширение. Если только что установили — нажмите на его значок, затем «Проверить» ещё раз.';
        });
        return;
      }
      var s = STEPS.find(function (x) { return x.k === k; }); if (s && s.go) s.go();
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !$('#onb').hidden) close(); });
    window.addEventListener('focus', function () { if (state) load(); });
    load().then(function () {
      var seen = false; try { seen = localStorage.getItem('jh.onb'); } catch (e) {}
      if (!seen && doneReq() < required().length) setTimeout(open, sessionStorage.getItem('jh.splash') ? 1100 : 300);
    });
  });
  window.JHOnboard = { open: open, refresh: load };
})();
