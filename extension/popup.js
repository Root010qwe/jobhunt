document.getElementById('ver').textContent = 'v' + chrome.runtime.getManifest().version;
const $ = (s) => document.querySelector(s);
const msg = (m) => new Promise((r) => chrome.runtime.sendMessage(m, (x) => r(x || {})));

async function tab() { return (await chrome.tabs.query({ active: true, currentWindow: true }))[0]; }

async function toTab(m) {
  const t = await tab();
  // в форме в iframe тоже: шлём во все фреймы, берём лучший ответ
  return new Promise((res) => chrome.tabs.sendMessage(t.id, m, (r) => res(r || null)));
}

(async () => {
  const ping = await msg({ type: 'ping' });
  if (!ping.ok) { $('#st').innerHTML = 'JobHunt не запущен. В папке проекта выполните <b>./run.sh</b>.'; return; }
  const t = await tab();
  const r = await msg({ type: 'autofill', url: t.url });
  if (r.ok && r.data.app) {
    const a = r.data.app;
    $('#app').hidden = false;
    $('#app').textContent = `${a.company} — ${a.role}`;
    $('#st').textContent = 'Эта вакансия есть в трекере.';
    $('#add').hidden = true;
  } else {
    $('#st').textContent = 'Вакансии нет в трекере — заполню профилем и письмом по шаблону, а при отправке заведу отклик.';
  }
})();

$('#fill').onclick = async () => {
  const r = await toTab({ type: 'fill-now' });
  $('#st').textContent = r ? `Заполнено полей: ${r.n}. Проверьте и отправьте.` : 'На этой странице расширение не работает (обновите страницу).';
};
$('#force').onclick = async () => {
  const r = await toTab({ type: 'fill-now', force: true });
  $('#st').textContent = r ? `Перезаписано полей: ${r.n}.` : 'Не получилось — обновите страницу.';
};
$('#mark').onclick = async () => {
  const r = await toTab({ type: 'mark-applied' });
  $('#st').textContent = r ? 'Отмечено «Подано».' : 'Не получилось — обновите страницу.';
};

$('#answer').onclick = async () => {
  $('#st').textContent = 'Отвечаю на вопросы — обычно до минуты. Окно можно закрыть.';
  const r = await toTab({ type: 'answer-now' });
  $('#st').textContent = r ? `Ответов вписано: ${r.n}. Проверьте подсвеченные поля.` : 'Не получилось — обновите страницу.';
};

// вакансия со страницы → в JobHunt; если она уже есть (например, с hh), ссылка привяжется к ней
$('#add').onclick = async () => {
  $('#st').textContent = 'Добавляю и оцениваю — до 30 секунд…';
  const t = await tab();
  const info = (await toTab({ type: 'page-info' })) || { url: t.url, title: t.title };
  const r = await msg({ type: 'add-vacancy', payload: info });
  if (!r.ok) { $('#st').textContent = 'Не получилось: ' + (r.error || 'JobHunt не ответил'); return; }
  const v = r.data.vacancy, a = r.data.app;
  $('#app').hidden = false;
  $('#app').textContent = `${v.brand || v.company} — ${v.title}` + (v.fit != null ? ` · оценка ${v.fit}` : '');
  $('#st').textContent = a ? `Уже в трекере (${a.status === 'ready' ? 'готово к подаче' : 'отклик есть'}). Дубля не будет.`
    : (v.n_links > 1 ? 'Привязал к уже известной вакансии.' : 'Добавил в ленту.') + ' Откройте её в дашборде, чтобы собрать резюме.';
};
