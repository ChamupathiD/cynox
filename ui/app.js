// CYNOX main window: wires the voice socket and audio (audio.js) to the scene and the words.
import { FridayAudio, FridaySocket } from './audio.js';
import { initToday, refreshToday } from './today.js';

const $ = (id) => document.getElementById(id);
const body = document.body;
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
  // New key first; the pre-rename friday.* key is read once as a fallback.
  getCompat(k) { const v = this.get('cynox.' + k); return v !== null ? v : this.get('friday.' + k); },
};

// ---------- Scene (copied from Cyno Brain) ----------
let stage = null, brain = null;
const light = () => !body.classList.contains('theme-night');
try { stage = window.CynoParticles ? CynoParticles.create($('stage'), { idle: 'mist', blend: light() ? 'normal' : 'add' }) : null; } catch { stage = null; }
try { brain = window.CynoBrain ? CynoBrain.create($('brain')) : null; } catch { brain = null; }

// The scene lives only on the Talk screen, filling the space above the words.
function placeScene() {
  if (view !== 'talk') return;
  const r = $('space').getBoundingClientRect();
  const top = r.top, h = Math.max(120, r.height);
  brain?.setFrame(top + h / 2, h);
  stage?.setFrame((top + h / 2) / innerHeight, h / innerHeight);
}
addEventListener('resize', placeScene);

// ---------- Views ----------
// Idle shows Today. Asking anything (voice, typing, a chip, the briefing) opens Talk, where Cynox
// answers. After she has been quiet for a while, the window settles back to Today.
let view = null;
let backTimer = null;
let IDLE_BACK_MS = 15000;  // from CYNOX Control (idle_back_secs)
function setView(v) {
  clearTimeout(backTimer);
  if (v === view) return;
  view = v;
  body.classList.toggle('view-today', v === 'today');
  body.classList.toggle('view-world', v === 'world');
  $('btnWorld').setAttribute('aria-pressed', String(v === 'world'));
  if (v === 'world') openWorld();
  setScene(state);
  if (v === 'talk') requestAnimationFrame(placeScene);
  else refreshToday();
}
function scheduleBackToToday() {
  clearTimeout(backTimer);
  if (view !== 'talk') return;
  backTimer = setTimeout(() => {
    if (state === 'idle' && !micOn && $('confirm').hidden && $('alert').hidden && !$('askInput').value) setView('today');
    else scheduleBackToToday();
  }, IDLE_BACK_MS);
}

function setScene(state) {
  const scene = { idle: 'idle', listening: 'listen', thinking: 'think', speaking: 'answer' }[state] || 'idle';
  if (view === 'today' || view === 'world') { brain?.show(false); stage?.setState('idle'); return; }
  const brainOn = scene === 'idle' || scene === 'think';
  body.classList.toggle('brain-idle', brainOn);
  brain?.show(brainOn);
  brain?.setMode(scene === 'idle' ? 'idle' : 'think');
  stage?.setState(scene);
}

// ---------- Theme and compact mode ----------
function applyTheme(night) {
  body.classList.toggle('theme-night', night);
  stage?.setBlend(night ? 'add' : 'normal');
  const b = $('btnTheme');
  b.setAttribute('aria-label', night ? 'Switch to blush theme' : 'Switch to night theme');
  b.title = night ? 'Blush theme' : 'Night theme';
  b.innerHTML = night
    ? '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>'
    : '<svg viewBox="0 0 24 24"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/></svg>';
  store.set('cynox.theme', night ? 'night' : 'blush');
}
$('btnTheme').onclick = () => applyTheme(!body.classList.contains('theme-night'));
applyTheme(store.getCompat('theme') !== 'blush');  // Night is the default until settings load

// Settings from CYNOX Control: theme, how long before Today returns.
function themeIsNight(t) { return t === 'night' || (t === 'auto' && matchMedia('(prefers-color-scheme: dark)').matches); }
let serverSettings = null;
async function loadSettings() {
  try {
    const r = await fetch('/api/settings', { cache: 'no-store' });
    if (!r.ok) return;
    serverSettings = await r.json();
    if (serverSettings.theme) applyTheme(themeIsNight(serverSettings.theme));
    if (serverSettings.idle_back_secs) IDLE_BACK_MS = serverSettings.idle_back_secs * 1000;
  } catch {}
}
loadSettings();
setInterval(loadSettings, 30000);

function applyCompact(on) {
  body.classList.toggle('compact', on);
  $('btnCompact').setAttribute('aria-label', on ? 'Expand Cynox' : 'Compact mode');
  $('btnCompact').title = on ? 'Expand' : 'Compact mode';
  store.set('cynox.compact', on ? '1' : '0');
  requestAnimationFrame(placeScene);
}
$('btnCompact').onclick = () => applyCompact(!body.classList.contains('compact'));
applyCompact(new URLSearchParams(location.search).has('compact') || store.getCompat('compact') === '1');

// ---------- Words ----------
const ICON = {
  app: '<path d="M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  volume: '<path d="M4 9h4l5-4v14l-5-4H4z"/><path d="M16.5 8.5a5 5 0 0 1 0 7"/>',
  note: '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h5"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17.5v.01"/>',
  spin: '<path d="M12 3a9 9 0 1 0 9 9"/>',
};
const svg = (name) => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICON[name]}</svg>`;

const SUGGESTIONS = [
  { icon: 'app', label: 'Open Spotify', say: 'Open Spotify' },
  { icon: 'clock', label: "What's the time?", say: "What's the time?" },
  { icon: 'volume', label: 'Volume to 30', say: 'Set the volume to 30' },
  { icon: 'note', label: 'Make a note', say: 'Make a note called Ideas: try the pink theme at night' },
];
$('chips').innerHTML = SUGGESTIONS.map((s, i) => `<button class="glass chip" data-i="${i}">${svg(s.icon)}${s.label}</button>`).join('');
$('chips').onclick = (e) => { const b = e.target.closest('.chip'); if (b) say(SUGGESTIONS[+b.dataset.i].say); };

const cap = (s) => String(s).charAt(0).toUpperCase() + String(s).slice(1);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
function showTalk() { $('home').hidden = true; $('talk').hidden = false; }

let fridayTurnOpen = false;
function setCaption(text, final) {
  setView('talk');
  showTalk();
  const el = $('caption');
  if (!fridayTurnOpen) { el.classList.remove('fresh'); void el.offsetWidth; el.classList.add('fresh'); fridayTurnOpen = true; }
  el.textContent = text;
  el.classList.toggle('long', text.length > 120);
  if (final) fridayTurnOpen = false;
}
function setYou(text) {
  showTalk();
  $('you').innerHTML = text ? `<span>${esc(text)}</span>` : '';
}

// What Cynox did, in plain words
const ACT = {
  open_app: (a, s) => (s === 'running' ? `Opening <b>${esc(a.name)}</b>` : `Opened <b>${esc(a.name)}</b>`),
  quit_app: (a, s) => (s === 'running' ? `Quitting <b>${esc(a.name)}</b>` : `Quit <b>${esc(a.name)}</b>`),
  set_volume: (a) => `Volume <b>${esc(a.level)}%</b>`,
  get_volume: () => 'Checked the volume',
  get_datetime: () => 'Checked the time',
  create_note: (a) => `Note <b>${esc(a.title)}</b>`,
  remember: () => 'Saved to <b>memory</b>',
  recall: () => 'Checked <b>memory</b>',
  forget: () => 'Forgot <b>something</b>',
  set_timer: (a, s) => `Timer <b>${esc(a.minutes)} min</b>`,
  remind_me: (a) => `Reminder <b>${esc(a.text)}</b>`,
  create_routine: (a) => `Routine <b>${esc(a.name)}</b>`,
  media_control: (a) => `<b>${esc(cap(a.action || 'media'))}</b>`,
  play_music: (a) => `Playing <b>${esc(a.query)}</b>`,
  play_youtube: (a) => `YouTube <b>${esc(a.query)}</b>`,
  play_radio: (a) => `Radio <b>${esc(a.query)}</b>`,
  now_playing: () => 'Checked <b>what’s playing</b>',
  get_today_overview: () => 'Read <b>your day</b>',
  what_is_flying_over: () => 'Checked <b>planes overhead</b>',
  next_passes: (a) => `<b>${esc(a.name || 'ISS')}</b> passes`,
  launches_today: () => 'Checked <b>launches</b>',
  safety_check: () => 'Ran a <b>safety check</b>',
  travel_time: (a) => `Travel time to <b>${esc(a.destination)}</b>`,
  get_weather: () => 'Checked <b>weather</b>',
  get_events: () => 'Read <b>calendar</b>',
  get_reminders: () => 'Read <b>reminders</b>',
  add_reminder: (a) => `Reminder <b>${esc(a.title)}</b>`,
};
const acts = new Map();
function onTool(ev) {
  if (ev.name === 'confirm_action') return;
  if (ev.name.startsWith('world__') && world.globe) setView('world');  // she's driving the globe: show it
  const confirmReq = parseConfirm(ev.result);
  if (confirmReq) { askConfirm(confirmReq.summary); }
  const plugin = ev.name.includes('__') ? ev.name.split('__') : null;
  const label = (ACT[ev.name] || (() => plugin ? `${esc(cap(plugin[0]))}: <b>${esc(plugin[1].replace(/_/g, ' '))}</b>` : esc(ev.name.replace(/_/g, ' '))))(ev.args || {}, ev.status);
  const icon = ev.status === 'running' ? 'spin' : ev.status === 'error' ? 'alert' : 'check';
  let li = acts.get(ev.id);
  if (!li) {
    li = document.createElement('li');
    acts.set(ev.id, li);
    $('acts').append(li);
    while ($('acts').children.length > 5) { const first = $('acts').firstElementChild; acts.forEach((v, k) => v === first && acts.delete(k)); first.remove(); }
  }
  li.className = `act ${confirmReq ? 'running' : ev.status}`;
  li.innerHTML = `${svg(confirmReq ? 'spin' : icon)}<span>${confirmReq ? 'Waiting for your OK' : label}</span>`;
  if (ev.status === 'error' && ev.result) li.title = ev.result;
}

// ---------- Confirmation ----------
function parseConfirm(result) {
  if (!result || typeof result !== 'string' || !result.includes('needs_confirmation')) return null;
  try { const r = JSON.parse(result); return r.status === 'needs_confirmation' ? r : null; } catch { return null; }
}
function askConfirm(summary) {
  $('confirmText').textContent = summary;
  $('confirm').hidden = false;
  $('btnYes').focus();
}
function closeConfirm() { $('confirm').hidden = true; }
$('btnYes').onclick = () => { closeConfirm(); say('Yes, go ahead.'); };
$('btnNo').onclick = () => { closeConfirm(); say('No, cancel that.'); };
addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('confirm').hidden) $('btnNo').click(); });

// ---------- Status ----------
let toastTimer;
function toast(text) {
  const t = $('toast'); t.textContent = text; t.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('show'), 4200);
}
const STATUS = { idle: 'Ready', listening: 'Listening', thinking: 'Thinking', speaking: 'Speaking' };
let state = 'idle', online = false;
function setState(s) {
  state = s;
  body.classList.toggle('thinking', s === 'thinking');
  setScene(s);
  if (s === 'idle') scheduleBackToToday(); else clearTimeout(backTimer);
  const st = $('status');
  st.className = 'pill ' + (!online ? 'off' : s === 'idle' ? 'live' : 'busy');
  $('statusLabel').textContent = online ? STATUS[s] || 'Ready' : 'Reconnecting';
}

// ---------- Voice ----------
const sock = new FridaySocket();
const audio = new FridayAudio({ onChunk: (buf) => sock.sendAudio(buf) });
let micOn = false;

sock.onAudio((buf) => audio.play(buf));
sock.on('open', () => { online = true; setState(state); });
sock.on('close', () => { online = false; setState('idle'); if (micOn) setMic(false); });
sock.on('ready', (m) => {
  const e = $('engine');
  e.hidden = false;
  e.textContent = m.provider === 'mock' ? 'Demo mode' : `Gemini Live · ${m.voice}`;
  e.title = m.provider === 'mock' ? 'No API key found, so Cynox is rehearsing with pretend answers.' : '';
});
sock.on('state', (m) => setState(m.state));
// Text the server slips in for reminders and routines ("[Reminder due] …") isn't something you said.
const isSystemText = (t) => /^\s*\[[A-Za-z ]+\]/.test(t || '');
sock.on('transcript', (m) => { if (m.role === 'friday') setCaption(m.text, m.final); else if (!isSystemText(m.text)) { setView('talk'); setYou(m.text); } });
sock.on('tool', onTool);
sock.on('interrupted', () => { audio.stop(); fridayTurnOpen = false; });
sock.on('error', (m) => toast(m.message || 'Something went wrong.'));

// Timers, reminders and routines firing. The server also tells Cynox, so she says it out loud.
const ALERT_TITLE = { timer: "Time's up", reminder: 'Reminder', routine: 'Routine', safety: 'Safety alert' };
sock.on('alert', (m) => {
  setView('talk');
  $('alertTitle').textContent = ALERT_TITLE[m.kind] || 'Heads up';
  $('alertText').textContent = m.text || m.prompt || '';
  $('alert').hidden = false;
  clearTimeout(alertTimer);
  if (m.kind === 'timer' || m.kind === 'routine') alertTimer = setTimeout(() => { $('alert').hidden = true; }, 20000);
});
let alertTimer;
$('btnAlertOk').onclick = () => { $('alert').hidden = true; };
sock.connect();

async function setMic(on) {
  if (on) {
    try { await audio.startMic(); }
    catch { toast("I can't hear you yet. Allow the microphone for this page, then tap again."); return; }
    if (audio.playing) { audio.stop(); sock.interrupt(); }
  } else {
    audio.stopMic();
  }
  micOn = on;
  sock.setMic(on);
  $('btnTalk').setAttribute('aria-pressed', String(on));
  $('talkLabel').textContent = on ? 'Listening · tap to stop' : 'Tap to talk';
  if (on && state === 'idle') setState('listening');
  if (!on && state === 'listening') setState('idle');
}
$('btnTalk').onclick = () => { if (!micOn) setView('talk'); setMic(!micOn); };
addEventListener('keydown', (e) => { if (e.altKey && e.code === 'Space') { e.preventDefault(); setMic(!micOn); } });

function say(text) {
  if (!text.trim()) return;
  if (!sock.connected) { toast("I'm not connected right now. Give me a second to reconnect."); return; }
  setView('talk');
  if (audio.playing) { audio.stop(); sock.interrupt(); }
  setYou(text);
  sock.sendText(text);
}
$('askForm').onsubmit = (e) => { e.preventDefault(); say($('askInput').value); $('askInput').value = ''; };

function briefing() {
  const h = new Date().getHours();
  const ask = h < 12 ? 'Give me my morning briefing.' : h < 17 ? 'Catch me up on the rest of my day.' : 'Recap my day and tell me what is on tomorrow.';
  say(ask);
  fetch('/api/briefing/played', { method: 'POST' }).catch(() => {});  // once played (any time of day), don't auto-play again today
}
initToday({ onBrief: briefing });

// Morning briefing: asked for by CYNOX Control (?brief=1) or due today (first open after the set time).
// Browsers only play sound after a tap, so if audio is still locked, invite a tap instead of talking to no one.
let briefChecked = false;
let pendingRoutine = null;
async function maybeBrief() {
  if (briefChecked) return;
  briefChecked = true;
  const params = new URLSearchParams(location.search);
  let due = params.has('brief');
  let routinePrompt = null;
  if (params.has('routine')) {
    // A routine opened this window (nobody had CYNOX open when it was due).
    try {
      const r = await fetch(`/api/routines/${encodeURIComponent(params.get('routine'))}/run`, { cache: 'no-store' });
      if (r.ok) routinePrompt = (await r.json()).prompt || null;
    } catch {}
    due = !!routinePrompt;
  }
  if (params.has('brief') || params.has('routine')) history.replaceState(null, '', location.pathname);
  if (!due) {
    try { due = (await (await fetch('/api/briefing', { cache: 'no-store' })).json()).should_play === true; } catch { due = false; }
  }
  if (!due) return;
  let unlocked = false;
  try { await audio._ensureContext(); unlocked = audio.ctx && audio.ctx.state === 'running'; } catch {}
  if (unlocked) { routinePrompt ? say(routinePrompt) : briefing(); return; }
  if (routinePrompt) {
    pendingRoutine = routinePrompt;
    toast('A routine is ready. Tap anywhere and Cynox will start.');
    addEventListener('pointerdown', () => { if (pendingRoutine) { const p = pendingRoutine; pendingRoutine = null; say(p); } }, { once: true });
    return;
  }
  $('btnBrief').classList.add('ready');
  toast('Your morning briefing is ready. Tap Play my morning.');
}
sock.on('ready', () => setTimeout(maybeBrief, 600));

// Levels drive the scene: your voice while listening, hers while speaking.
(function levels() {
  stage?.setLevel(state === 'speaking' ? audio.outputLevel : audio.inputLevel);
  requestAnimationFrame(levels);
})();

// ---------- World (God's Eye View globe, turned on in CYNOX Control → World) ----------
let world = { enabled: false, globe: false, url: 'http://localhost:4173' };
async function loadWorld() {
  try {
    const r = await fetch('/api/world', { cache: 'no-store' });
    if (r.ok) {
      const d = await r.json();
      world = { ...world, ...d, globe: !!(d.enabled && (d.globe ?? (d.features && d.features.globe))) };
    }
  } catch {}
  $('btnWorld').hidden = !(world.enabled && world.globe);
  if (view === 'world' && !(world.enabled && world.globe)) setView('today');
}
async function globeUp() {
  try { await fetch(world.url, { mode: 'no-cors', cache: 'no-store' }); return true; } catch { return false; }
}
async function openWorld() {
  const frame = $('worldFrame');
  const up = await globeUp();
  $('worldOff').hidden = up;
  let iframe = frame.querySelector('iframe');
  if (up && !iframe) {
    iframe = document.createElement('iframe');
    iframe.title = 'World globe';
    iframe.allow = 'fullscreen';
    iframe.src = world.url;
    frame.prepend(iframe);
  }
  if (!up && iframe) iframe.remove();
}
$('btnWorld').onclick = () => setView(view === 'world' ? 'today' : 'world');
addEventListener('keydown', (e) => { if (e.key === 'Escape' && view === 'world' && $('confirm').hidden) setView('today'); });
loadWorld();
setInterval(loadWorld, 30000);

setState('idle');
setView('today');
