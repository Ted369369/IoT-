// DOM rendering for every 2D panel. Each function is a pure "read store, write
// DOM" pass, invoked from main.js when the relevant store event fires.

import { api } from './api.js';
import {
  deviceState,
  framesPerMinute,
  openAlertCount,
  store,
} from './state.js';

const UNITS = {
  temp: '°C',
  humidity: '%',
  co2: 'ppm',
  pressure: 'hPa',
  power_kw: 'kW',
  voltage: 'V',
  current_a: 'A',
  rpm: 'rpm',
  vibration: 'mm/s',
  rssi: 'dBm',
  pf: '',
  door_open: '',
};

const DOT_CLASS = {
  ok: 'dot-ok',
  info: 'dot-ok',
  warning: 'dot-warn',
  critical: 'dot-crit',
  offline: 'dot-off',
  unbound: 'dot-off',
};

export const el = (id) => document.getElementById(id);

export function formatNumber(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return '--';
  if (Math.abs(number) >= 1000) return number.toFixed(0);
  if (Math.abs(number) >= 10) return number.toFixed(1);
  return number.toFixed(2);
}

export function relativeTime(ts) {
  if (!ts) return 'never';
  const seconds = Math.max(0, Math.round((Date.now() - ts) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}h ago`;
  return `${Math.round(seconds / 86400)}d ago`;
}

export function unitFor(metric) {
  return UNITS[metric] ?? '';
}

// --- top bar ---------------------------------------------------------------

export function renderStats() {
  const devices = [...store.devices.values()];
  const online = devices.filter((d) => d.online).length;
  el('stat-devices').textContent = `${online}/${devices.length}`;
  el('stat-alerts').textContent = String(openAlertCount());
  el('stat-rate').textContent = String(framesPerMinute());
  el('stat-rows').textContent = store.health?.telemetry_rows?.toLocaleString?.() ?? '--';
  if (store.twin) el('site-name').textContent = store.twin.site.name;
}

export function setConnection(state) {
  const badge = el('conn-badge');
  badge.dataset.state = state;
  badge.textContent = { live: 'live', connecting: 'connecting', down: 'reconnecting' }[state] || state;
}

export function renderFloorSwitch(onSelect) {
  const host = el('floor-switch');
  host.innerHTML = '';
  if (!store.twin) return;

  const makeButton = (id, label) => {
    const button = document.createElement('button');
    button.className = 'btn btn-chip';
    button.textContent = label;
    button.dataset.floor = id ?? '';
    if ((store.activeFloor ?? null) === id) button.classList.add('is-active');
    button.addEventListener('click', () => onSelect(id));
    host.appendChild(button);
  };

  makeButton(null, 'All');
  for (const floor of store.twin.floors) makeButton(floor.id, floor.id);
}

// --- device list -----------------------------------------------------------

export function renderDeviceList(onSelect) {
  const list = el('device-list');
  const filter = (el('device-filter').value || '').trim().toLowerCase();
  list.innerHTML = '';

  const devices = [...store.devices.values()]
    .filter((d) => !filter || d.device_id.toLowerCase().includes(filter) || (d.name || '').toLowerCase().includes(filter))
    .sort((a, b) => {
      const rank = { critical: 0, warning: 1, info: 2, ok: 3, offline: 4 };
      const diff = rank[deviceState(a.device_id)] - rank[deviceState(b.device_id)];
      return diff !== 0 ? diff : a.device_id.localeCompare(b.device_id);
    });

  if (devices.length === 0) {
    const empty = document.createElement('li');
    empty.className = 'empty';
    empty.textContent = filter ? 'no devices match' : 'waiting for the first frame…';
    list.appendChild(empty);
    return;
  }

  for (const device of devices) {
    const state = deviceState(device.device_id);
    const item = document.createElement('li');
    item.className = 'device-item';
    item.dataset.deviceId = device.device_id;
    // The row behaves like a button, so it needs to be reachable and operable
    // from the keyboard as well as the mouse.
    item.setAttribute('role', 'button');
    item.tabIndex = 0;
    item.setAttribute('aria-pressed', String(device.device_id === store.selectedDeviceId));
    if (device.device_id === store.selectedDeviceId) item.classList.add('is-selected');

    const dot = document.createElement('i');
    dot.className = `dot ${DOT_CLASS[state] || 'dot-off'}`;

    const text = document.createElement('div');
    const name = document.createElement('div');
    name.className = 'name';
    name.textContent = device.name || device.device_id;
    const sub = document.createElement('div');
    sub.className = 'sub';
    sub.textContent = `${device.kind} · ${relativeTime(device.last_seen)}`;
    text.append(name, sub);

    const reading = document.createElement('div');
    reading.className = 'reading';
    const metrics = store.latest.get(device.device_id) || {};
    const headline = metrics.temp || metrics.power_kw || metrics.co2 || Object.values(metrics)[0];
    reading.textContent = headline ? `${formatNumber(headline.value)}${unitFor(headline.metric)}` : '--';

    item.append(dot, text, reading);
    item.addEventListener('click', () => onSelect(device.device_id));
    item.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        onSelect(device.device_id);
      }
    });
    list.appendChild(item);
  }
}

// --- detail ----------------------------------------------------------------

export function renderDetail() {
  const deviceId = store.selectedDeviceId;
  const empty = el('detail-empty');
  const body = el('detail-body');

  if (!deviceId || !store.devices.has(deviceId)) {
    empty.hidden = false;
    body.hidden = true;
    return;
  }
  empty.hidden = true;
  body.hidden = false;

  const device = store.devices.get(deviceId);
  const state = deviceState(deviceId);
  el('detail-name').textContent = device.name || device.device_id;
  el('detail-sub').textContent =
    `${device.device_id} · ${device.kind} · ${state} · node ${device.twin_node || '—'} · ${relativeTime(device.last_seen)}`;

  const grid = el('metric-grid');
  grid.innerHTML = '';
  const metrics = store.latest.get(deviceId) || {};
  const names = Object.keys(metrics).sort();

  if (names.length === 0) {
    const note = document.createElement('p');
    note.className = 'hint';
    note.textContent = 'no telemetry yet';
    grid.appendChild(note);
  }

  for (const metric of names) {
    const reading = metrics[metric];
    const card = document.createElement('div');
    card.className = 'metric-card';
    if (Date.now() - reading.ts > 120_000) card.classList.add('is-stale');
    card.innerHTML =
      `<div class="k">${metric}</div>` +
      `<div class="v">${formatNumber(reading.value)}<span style="font-size:11px;color:var(--text-faint)"> ${unitFor(metric)}</span></div>` +
      `<div class="t">${relativeTime(reading.ts)}</div>`;
    grid.appendChild(card);
  }

  const select = el('chart-metric');
  const previous = store.chartMetric || select.value;
  select.innerHTML = '';
  for (const metric of names) {
    const option = document.createElement('option');
    option.value = metric;
    option.textContent = metric;
    select.appendChild(option);
  }
  if (names.includes(previous)) select.value = previous;
  store.chartMetric = select.value || null;
}

// --- alerts ----------------------------------------------------------------

export function renderAlerts(stateFilter, onResolve, onSelectDevice) {
  const list = el('alert-list');
  list.innerHTML = '';

  const alerts = [...store.alerts.values()]
    .filter((alert) => (stateFilter === 'firing' ? alert.state === 'firing' : true))
    .sort((a, b) => b.started_at - a.started_at);

  if (alerts.length === 0) {
    const empty = document.createElement('li');
    empty.className = 'empty';
    empty.textContent = stateFilter === 'firing' ? 'nothing is firing' : 'no alerts recorded';
    list.appendChild(empty);
    return;
  }

  for (const alert of alerts) {
    const item = document.createElement('li');
    item.className = 'alert-item';
    item.dataset.severity = alert.severity;
    if (alert.state === 'resolved') item.classList.add('is-resolved');

    const row = document.createElement('div');
    row.className = 'row';
    const msg = document.createElement('div');
    msg.className = 'msg';
    msg.textContent = alert.message;
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = alert.severity;
    row.append(msg, meta);

    const sub = document.createElement('div');
    sub.className = 'meta';
    sub.textContent = `${alert.device_id} · ${relativeTime(alert.started_at)}${alert.state === 'resolved' ? ' · resolved' : ''}`;

    const actions = document.createElement('div');
    actions.className = 'actions';
    const focus = document.createElement('button');
    focus.className = 'btn btn-chip';
    focus.textContent = 'Show device';
    focus.addEventListener('click', () => onSelectDevice(alert.device_id));
    actions.appendChild(focus);

    if (alert.state === 'firing') {
      const resolve = document.createElement('button');
      resolve.className = 'btn btn-chip';
      resolve.textContent = 'Resolve';
      resolve.addEventListener('click', () => onResolve(alert.alert_id));
      actions.appendChild(resolve);
    }

    item.append(row, sub, actions);
    list.appendChild(item);
  }
}

// --- rules -----------------------------------------------------------------

export function renderRules(onToggle, onDelete) {
  const list = el('rule-list');
  list.innerHTML = '';

  if (store.rules.length === 0) {
    const empty = document.createElement('li');
    empty.className = 'empty';
    empty.textContent = 'no rules yet — run `python -m aether.cli seed`';
    list.appendChild(empty);
    return;
  }

  for (const rule of store.rules) {
    const item = document.createElement('li');
    item.className = 'rule-item';
    if (!rule.enabled) item.classList.add('is-disabled');

    const row = document.createElement('div');
    row.className = 'row';
    const name = document.createElement('div');
    name.className = 'name';
    name.textContent = rule.name;
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = `${rule.severity} · ${rule.target}`;
    row.append(name, meta);

    const code = document.createElement('code');
    code.textContent = rule.expression;

    const footer = document.createElement('div');
    footer.className = 'actions';
    footer.style.cssText = 'display:flex;gap:6px;margin-top:8px';

    const toggle = document.createElement('button');
    toggle.className = 'btn btn-chip';
    toggle.textContent = rule.enabled ? 'Disable' : 'Enable';
    toggle.addEventListener('click', () => onToggle(rule));

    const remove = document.createElement('button');
    remove.className = 'btn btn-chip';
    remove.textContent = 'Delete';
    remove.addEventListener('click', () => onDelete(rule));

    const timing = document.createElement('span');
    timing.className = 'meta';
    timing.style.marginLeft = 'auto';
    timing.textContent = `for ${rule.for_seconds}s · cd ${rule.cooldown_seconds}s`;

    footer.append(toggle, remove, timing);
    item.append(row, code, footer);
    list.appendChild(item);
  }
}

export async function renderFunctionHelp() {
  try {
    const payload = await api.ruleFunctions();
    const lines = [
      ...payload.functions.window,
      ...payload.functions.metric,
      ...payload.functions.scalar,
    ];
    el('fn-help').innerHTML =
      '<strong>expression reference</strong><br>' +
      lines.map((line) => line.replace(/</g, '&lt;')).join('<br>') +
      '<br>bare names are metrics; <code>online</code> is device liveness';
  } catch {
    el('fn-help').textContent = '';
  }
}

// --- ticker ----------------------------------------------------------------

const TICKER_MAX = 6;

export function pushTicker(text, tone = '') {
  const ticker = el('ticker');
  const entry = document.createElement('span');
  entry.className = tone ? `evt-${tone}` : '';
  const now = new Date();
  entry.textContent = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}:${String(now.getSeconds()).padStart(2, '0')} ${text}`;
  ticker.prepend(entry);
  while (ticker.children.length > TICKER_MAX) ticker.lastChild.remove();
}
