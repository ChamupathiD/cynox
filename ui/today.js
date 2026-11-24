// Today view: renders GET /api/today into the dashboard tiles.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const time = (iso) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });

const WEATHER_ICON = {
  clear: '<circle cx="12" cy="12" r="4.5"/><path d="M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4L6 18M18 6l1.4-1.4"/>',
  partly: '<path d="M8 18h9a4 4 0 0 0 0-8 6 6 0 0 0-11.5 1.5A3.3 3.3 0 0 0 8 18z"/><path d="M15 4.5a3 3 0 0 1 3.5 3"/>',
  cloud: '<path d="M7 18h10a4.5 4.5 0 0 0 .5-9A6.5 6.5 0 0 0 5 10.5 3.8 3.8 0 0 0 7 18z"/>',
  fog: '<path d="M4 9h16M3 13h18M5 17h14"/>',
  drizzle: '<path d="M7 14h10a4 4 0 0 0 .4-8A6 6 0 0 0 5.5 8 3 3 0 0 0 7 14z"/><path d="M9 17v1M13 17v1M17 17v1"/>',
  rain: '<path d="M7 13h10a4 4 0 0 0 .4-8A6 6 0 0 0 5.5 7 3 3 0 0 0 7 13z"/><path d="M8 16l-1 3M12 16l-1 3M16 16l-1 3"/>',
  storm: '<path d="M7 13h10a4 4 0 0 0 .4-8A6 6 0 0 0 5.5 7 3 3 0 0 0 7 13z"/><path d="M12 14l-2 4h3l-2 4"/>',
  snow: '<path d="M7 13h10a4 4 0 0 0 .4-8A6 6 0 0 0 5.5 7 3 3 0 0 0 7 13z"/><path d="M9 17h.01M13 18h.01M16 16h.01M11 20h.01"/>',
};

function untilText(ms) {
  const m = Math.round(ms / 60000);
  if (m < 1) return 'now';
  if (m < 60) return `in ${m} min`;
  const h = Math.floor(m / 60), r = m % 60;
  return r ? `in ${h} h ${r} min` : `in ${h} h`;
}
const joinNice = (parts) => parts.length < 2 ? parts.join('') : parts.slice(0, -1).join(', ') + ' and ' + parts.at(-1);
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

function permissionBlock(status, kind, label) {
  if (status === 'needs_permission') {
    return `<p class="empty">I can show your ${label} here once you let me see them.<br><button data-allow="${kind}">Allow ${label} access</button></p>`;
  }
  if (status === 'denied') {
    return `<p class="empty">${cap(label)} access is off. Turn it on in System Settings › Privacy &amp; Security › ${kind === 'events' ? 'Calendars' : 'Reminders'}, then come back.</p>`;
  }
  return `<p class="empty">I couldn't read your ${label} just now. I'll try again in a minute.</p>`;
}

let data = null;

// A tile switched off in CYNOX Control comes back as {status: "hidden"}.
function hide(el, section) { const off = !section || section.status === 'hidden'; el.hidden = off; return off; }

function renderEvents() {
  const ev = data.events, el = $('tEvents');
  if (hide(el, ev)) return;
  let html = '<h3>Today <span class="num muted"></span></h3>';
  if (ev.status !== 'ok') { el.innerHTML = html + permissionBlock(ev.status, 'events', 'calendar'); return; }
  const now = Date.now();
  const items = ev.items.filter((e) => e.all_day || new Date(e.end).getTime() > now);
  if (!items.length) { el.innerHTML = html + `<p class="empty">${ev.items.length ? "That's everything on the calendar today. You survived it." : 'Nothing on the calendar today. Suspiciously peaceful.'}</p>`; return; }
  const nextIdx = items.findIndex((e) => !e.all_day);
  html += '<ul class="events">' + items.slice(0, 7).map((e, i) => {
    const start = new Date(e.start).getTime();
    const live = !e.all_day && start <= now;
    const leave = i === nextIdx && !live && e.leave_by ? ` <span class="soon leave">Leave by ${time(e.leave_by)}${e.travel_min ? ` · ${e.travel_min} min` : ''}</span>` : '';
    const soon = i === nextIdx ? `<br><span class="soon">${live ? 'happening now' : untilText(start - now)}</span>${leave}` : '';
    const sub = [e.location, e.calendar].filter(Boolean).map(esc).join(' · ');
    return `<li class="${i === nextIdx ? 'now' : ''}"><time>${e.all_day ? 'All day' : time(e.start)}</time><div><b>${esc(e.title)}</b><small>${sub}</small>${soon}</div></li>`;
  }).join('') + '</ul>';
  el.innerHTML = html;
}

function renderWeather() {
  const w = data.weather, el = $('tWeather');
  if (hide(el, w)) return;
  if (w.status !== 'ok') { el.innerHTML = `<h3>Weather · ${esc(w.city)}</h3><p class="empty">I couldn't reach the weather. Looking out of the window still works.</p>`; return; }
  el.innerHTML = `<h3>Weather · ${esc(w.city)} <span class="num">${w.high}° / ${w.low}°</span></h3>
    <div class="weather"><svg class="ico" viewBox="0 0 24 24">${WEATHER_ICON[w.icon] || WEATHER_ICON.cloud}</svg>
    <div><div class="big num">${w.temp}°</div><div class="muted mid">${esc(w.summary)} · feels ${w.feels}°</div></div></div>
    <p class="rain">${w.rain_note ? esc(w.rain_note) + '. Umbrella time.' : 'No rain expected today.'}</p>`;
}

function renderReminders() {
  const r = data.reminders, el = $('tReminders');
  if (hide(el, r)) return;
  if (r.status !== 'ok') { el.innerHTML = '<h3>Reminders</h3>' + permissionBlock(r.status, 'reminders', 'reminders'); return; }
  const total = r.open.length + r.done_today.length;
  if (!total) { el.innerHTML = '<h3>Reminders</h3><p class="empty">Nothing due today. Want me to add something?</p>'; return; }
  el.innerHTML = `<h3>Reminders <span class="num">${r.done_today.length} of ${total} done</span></h3><ul class="checks">` +
    r.done_today.map((x) => `<li class="done">${esc(x.title)}</li>`).join('') +
    r.open.map((x) => `<li>${esc(x.title)}${x.overdue ? ' <span class="tag">overdue</span>' : ''}</li>`).join('') + '</ul>';
}

function renderInbox() {
  if (hide($('tInbox'), data.inbox)) return;
  $('tInbox').innerHTML = '<h3>Inbox <span class="tag">Coming next</span></h3><p class="empty">Gmail connects in the next phase. Until then, your inbox stays blissfully your problem.</p>';
}

function renderMac() {
  const m = data.mac, el = $('tMac');
  if (hide(el, m)) return;
  if (m.status !== 'ok') { el.innerHTML = '<h3>Your Mac</h3><p class="empty">Couldn\'t read the Mac\'s stats.</p>'; return; }
  const b = m.battery;
  const vital = (val, label, pct) => `<div class="vital"><b>${val}</b><span>${label}</span><div class="bar"><i style="width:${Math.max(2, Math.min(100, pct))}%"></i></div></div>`;
  el.innerHTML = '<h3>Your Mac</h3><div class="vitals two">' +
    (b ? vital(`${b.percent}%`, b.charging ? 'Battery · charging' : 'Battery', b.percent) : '') +
    vital(`${m.memory_percent}%`, 'Memory', m.memory_percent) +
    vital(`${Math.round(m.disk_free_gb)} GB`, 'Free space', 100 - m.disk_percent_used) +
    vital(String(data.activity?.actions_today ?? 0), 'Done today', Math.min(100, (data.activity?.actions_today ?? 0) * 7)) +
    '</div>';
}

function renderHero() {
  const now = new Date();
  $('dateline').textContent = now.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' }) + ' · ' + now.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  const parts = [];
  const ev = data.events;
  if (ev.status === 'ok') {
    const next = ev.items.find((e) => !e.all_day && new Date(e.start).getTime() > Date.now());
    if (next) parts.push(`${next.title} ${untilText(new Date(next.start).getTime() - Date.now())}`);
    else if (!ev.items.length) parts.push('a clear calendar');
  }
  if (data.weather.status === 'ok') parts.push(data.weather.rain_note ? data.weather.rain_note.replace('Rain likely', 'rain') : `${data.weather.temp}° and dry`);
  if (data.reminders.status === 'ok' && data.reminders.open.length) parts.push(`${data.reminders.open.length} reminder${data.reminders.open.length > 1 ? 's' : ''} left`);
  const greet = data.greeting.split(',')[0];
  $('headline').textContent = parts.length ? `${greet}! ${cap(joinNice(parts))}.` : `${data.greeting}.`;
  const hour = now.getHours();
  $('briefLabel').textContent = hour < 12 ? 'Play my morning' : hour < 17 ? 'Catch me up' : 'Recap my day';
}

export async function refreshToday() {
  try {
    const r = await fetch('/api/today', { cache: 'no-store' });
    if (!r.ok) throw new Error(r.status);
    data = await r.json();
  } catch {
    $('headline').textContent = "I can't reach my own brain right now. Is the CYNOX server running?";
    return;
  }
  renderHero(); renderEvents(); renderWeather(); renderReminders(); renderInbox(); renderMac();
  loadRadar();
}

export function initToday({ onBrief }) {
  $('btnBrief').onclick = onBrief;
  $('today').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-allow]');
    if (!b) return;
    b.disabled = true; b.textContent = 'Check the macOS dialog…';
    try { await fetch(`/api/permissions/${b.dataset.allow}`, { method: 'POST' }); } catch {}
    refreshToday();
  });
  refreshToday();
  setInterval(refreshToday, 60000);
  setInterval(() => data && (renderHero(), renderEvents()), 20000);
}

// ---------- Rain radar (RainViewer frames over a CARTO basemap; CYNOX Control → World → Rain radar) ----------
let radarTimer = null, radarKey = '';
const tileXY = (lat, lon, z) => {
  const n = 2 ** z, r = (lat * Math.PI) / 180;
  return [((lon + 180) / 360) * n * 256, ((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * n * 256];
};
async function loadRadar() {
  const el = $('tRadar');
  let r;
  try { r = await (await fetch('/api/radar', { cache: 'no-store' })).json(); } catch { r = null; }
  if (!r || r.status !== 'ok' || !r.frames || !r.frames.length) { el.hidden = true; clearInterval(radarTimer); return; }
  el.hidden = false;
  const key = r.frames.map((f) => f.time).join() + r.zoom;
  if (key === radarKey) return;  // same frames already showing
  radarKey = key;
  const box = $('radar'), W = box.clientWidth || 300, H = box.clientHeight || 170, z = r.zoom || 7;
  const [px, py] = tileXY(r.lat, r.lon, z);
  const x0 = Math.floor((px - W / 2) / 256), x1 = Math.floor((px + W / 2) / 256);
  const y0 = Math.floor((py - H / 2) / 256), y1 = Math.floor((py + H / 2) / 256);
  const night = document.body.classList.contains('theme-night');
  const layer = (urlFor, cls) => {
    let h = `<div class="radar-layer ${cls}">`;
    for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++)
      h += `<img alt="" draggable="false" src="${urlFor(x, y)}" style="left:${Math.round(x * 256 - (px - W / 2))}px;top:${Math.round(y * 256 - (py - H / 2))}px">`;
    return h + '</div>';
  };
  const base = layer((x, y) => `https://basemaps.cartocdn.com/${night ? 'dark_all' : 'light_all'}/${z}/${x}/${y}.png`, 'base');
  const tpl = r.tile_template || `${r.host}{path}/256/{z}/{x}/{y}/2/1_1.png`;
  const frames = r.frames.map((f, i) => layer((x, y) => tpl.replace('{path}', f.path).replace('{z}', z).replace('{x}', x).replace('{y}', y), `frame f${i}`)).join('');
  box.innerHTML = base + frames + '<span class="radar-you" title="You"></span>';
  $('radarAttrib').textContent = `${r.attribution || 'Radar: RainViewer'} · Map © OpenStreetMap, © CARTO`;
  const layers = [...box.querySelectorAll('.frame')];
  let i = layers.length - 1;
  const show = () => {
    layers.forEach((l, k) => l.classList.toggle('on', k === i));
    $('radarTime').textContent = new Date(r.frames[i].time * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  };
  show();
  clearInterval(radarTimer);
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
    let hold = 0;
    radarTimer = setInterval(() => { if (i === layers.length - 1 && hold++ < 2) return; hold = 0; i = (i + 1) % layers.length; show(); }, 700);
  }
}
