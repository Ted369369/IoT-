// Bootstrap: fetch the cold-start snapshot, build the twin, wire every control
// and let the store's events drive re-renders from then on.

import { api, ApiError } from './api.js';
import { LineChart } from './charts.js';
import { LiveConnection } from './live.js';
import { applySnapshot, on, replaceAlerts, selectDevice, store } from './state.js';
import {
  el,
  pushTicker,
  renderAlerts,
  renderDetail,
  renderDeviceList,
  renderFloorSwitch,
  renderFunctionHelp,
  renderRules,
  renderStats,
  setConnection,
} from './panels.js';

let scene = null;
let chart = null;
let alertFilter = 'firing';
let chartToken = 0;

// --- rendering helpers -----------------------------------------------------

function refreshAll() {
  renderStats();
  renderDeviceList(handleSelectDevice);
  renderDetail();
  renderAlerts(alertFilter, handleResolveAlert, handleSelectDevice);
  renderRules(handleToggleRule, handleDeleteRule);
  if (scene) scene.refreshStates();
}

function handleSelectDevice(deviceId) {
  selectDevice(deviceId);
  const device = store.devices.get(deviceId);
  if (scene && device && device.twin_node) {
    scene.setSelectedNode(device.twin_node);
    scene.focusNode(device.twin_node);
  }
  switchTab('detail');
}

function selectFloor(floorId) {
  store.activeFloor = floorId;
  if (scene) scene.setActiveFloor(floorId);
  renderFloorSwitch(selectFloor);
}

function handleSelectNode(nodeId) {
  const device = [...store.devices.values()].find((d) => d.twin_node === nodeId);
  if (device) handleSelectDevice(device.device_id);
  else if (scene) scene.setSelectedNode(nodeId);
}

async function handleResolveAlert(alertId) {
  try {
    await api.resolveAlert(alertId);
    const refreshed = await api.alerts('all', 200);
    replaceAlerts(refreshed.alerts);
    pushTicker(`alert ${alertId} resolved manually`, 'ok');
  } catch (error) {
    pushTicker(`resolve failed: ${error.message}`, 'critical');
  }
}

async function handleToggleRule(rule) {
  try {
    await api.patchRule(rule.rule_id, { enabled: !rule.enabled });
    store.rules = (await api.rules()).rules;
    renderRules(handleToggleRule, handleDeleteRule);
    pushTicker(`rule "${rule.name}" ${rule.enabled ? 'disabled' : 'enabled'}`);
  } catch (error) {
    pushTicker(`rule update failed: ${error.message}`, 'critical');
  }
}

async function handleDeleteRule(rule) {
  if (!window.confirm(`Delete rule "${rule.name}"?`)) return;
  try {
    await api.deleteRule(rule.rule_id);
    store.rules = (await api.rules()).rules;
    renderRules(handleToggleRule, handleDeleteRule);
    pushTicker(`rule "${rule.name}" deleted`);
  } catch (error) {
    pushTicker(`delete failed: ${error.message}`, 'critical');
  }
}

// --- chart -----------------------------------------------------------------

async function loadChart() {
  const deviceId = store.selectedDeviceId;
  const metric = store.chartMetric;
  if (!chart) return;
  if (!deviceId || !metric) {
    chart.clear();
    el('chart-caption').textContent = '--';
    return;
  }

  const token = ++chartToken;
  const minutes = store.chartMinutes;
  const rollup = minutes > 180;
  try {
    const payload = await api.series(deviceId, metric, minutes, rollup);
    if (token !== chartToken) return; // a newer request already won
    const points = rollup
      ? payload.points.map((p) => ({ ts: p.ts, value: p.avg }))
      : payload.points.map((p) => ({ ts: p.ts, value: p.value }));
    chart.setData(points, metric);
    el('chart-caption').textContent = points.length
      ? `${metric} · ${points.length} points · last ${minutes}m${rollup ? ' (1-min averages)' : ''}`
      : `${metric} · no samples in the last ${minutes}m`;
  } catch (error) {
    if (token !== chartToken) return;
    chart.clear();
    el('chart-caption').textContent = `chart failed: ${error.message}`;
  }
}

// --- tabs ------------------------------------------------------------------

function switchTab(name) {
  for (const tab of document.querySelectorAll('.tab')) {
    tab.classList.toggle('is-active', tab.dataset.tab === name);
  }
  for (const body of document.querySelectorAll('.tab-body')) {
    body.classList.toggle('is-active', body.id === `tab-${name}`);
  }
}

// --- wiring ----------------------------------------------------------------

function wireControls() {
  document.querySelectorAll('.tab').forEach((tab) => {
    tab.addEventListener('click', () => switchTab(tab.dataset.tab));
  });

  el('device-filter').addEventListener('input', () => renderDeviceList(handleSelectDevice));

  el('btn-refresh').addEventListener('click', () => bootstrap(true));

  el('btn-evaluate').addEventListener('click', async () => {
    try {
      const result = await api.evaluateNow();
      pushTicker(`rule pass: ${result.outcomes.length} transition(s)`);
      const refreshed = await api.alerts('all', 200);
      replaceAlerts(refreshed.alerts);
    } catch (error) {
      pushTicker(`evaluate failed: ${error.message}`, 'critical');
    }
  });

  el('btn-reset-view').addEventListener('click', () => scene && scene.resetView());

  el('btn-labels').addEventListener('click', (event) => {
    store.labelsVisible = !store.labelsVisible;
    event.currentTarget.setAttribute('aria-pressed', String(store.labelsVisible));
    if (scene) scene.setLabelsVisible(store.labelsVisible);
  });

  el('btn-autorotate').addEventListener('click', (event) => {
    const enabled = event.currentTarget.getAttribute('aria-pressed') !== 'true';
    event.currentTarget.setAttribute('aria-pressed', String(enabled));
    if (scene) scene.setAutoRotate(enabled);
  });

  el('chart-metric').addEventListener('change', (event) => {
    store.chartMetric = event.target.value;
    loadChart();
  });

  el('range-switch').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-minutes]');
    if (!button) return;
    store.chartMinutes = Number(button.dataset.minutes);
    el('range-switch').querySelectorAll('button').forEach((b) => b.classList.toggle('is-active', b === button));
    loadChart();
  });

  document.querySelector('.filter-row').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-alert-state]');
    if (!button) return;
    alertFilter = button.dataset.alertState;
    document
      .querySelectorAll('[data-alert-state]')
      .forEach((b) => b.classList.toggle('is-active', b === button));
    if (alertFilter === 'all') {
      api.alerts('all', 200).then((payload) => replaceAlerts(payload.alerts)).catch(() => {});
    }
    renderAlerts(alertFilter, handleResolveAlert, handleSelectDevice);
  });

  el('btn-command').addEventListener('click', async () => {
    const result = el('command-result');
    result.className = 'hint';
    if (!store.selectedDeviceId) {
      result.textContent = 'select a device first';
      return;
    }
    let command;
    try {
      command = JSON.parse(el('command-json').value);
    } catch {
      result.className = 'hint is-error';
      result.textContent = 'command must be valid JSON';
      return;
    }
    try {
      const response = await api.command(store.selectedDeviceId, command);
      result.className = `hint ${response.delivered ? 'is-ok' : 'is-error'}`;
      result.textContent = response.delivered ? 'published to broker' : response.detail;
    } catch (error) {
      result.className = 'hint is-error';
      result.textContent = error.message;
    }
  });

  el('btn-preview').addEventListener('click', async () => {
    const feedback = el('rule-feedback');
    const form = el('rule-form');
    const expression = form.elements.expression.value;
    const deviceId = store.selectedDeviceId;
    if (!deviceId) {
      feedback.className = 'hint is-error';
      feedback.textContent = 'select a device to preview against';
      return;
    }
    try {
      const preview = await api.previewRule(expression, deviceId);
      feedback.className = `hint ${preview.matches ? 'is-ok' : ''}`;
      feedback.textContent = `${deviceId}: ${preview.matches ? 'MATCHES' : 'no match'} · ${JSON.stringify(preview.snapshot)}`;
    } catch (error) {
      feedback.className = 'hint is-error';
      feedback.textContent = error.message;
    }
  });

  el('rule-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const feedback = el('rule-feedback');
    const payload = {
      name: form.elements.name.value.trim(),
      target: form.elements.target.value.trim() || '*',
      expression: form.elements.expression.value.trim(),
      severity: form.elements.severity.value,
      for_seconds: Number(form.elements.for_seconds.value || 0),
      cooldown_seconds: Number(form.elements.cooldown_seconds.value || 0),
      message: form.elements.message.value.trim(),
      actions: [{ type: 'log', level: 'warning' }],
    };
    try {
      await api.createRule(payload);
      store.rules = (await api.rules()).rules;
      renderRules(handleToggleRule, handleDeleteRule);
      form.reset();
      form.elements.target.value = '*';
      feedback.className = 'hint is-ok';
      feedback.textContent = `rule "${payload.name}" created`;
      pushTicker(`rule "${payload.name}" created`, 'ok');
    } catch (error) {
      feedback.className = 'hint is-error';
      feedback.textContent = error instanceof ApiError ? error.message : String(error);
    }
  });
}

function wireStore() {
  on('snapshot', () => {
    renderFloorSwitch(selectFloor);
    refreshAll();
  });

  on('telemetry', (frame) => {
    renderStats();
    if (scene) scene.refreshStates();
    if (frame.device_id === store.selectedDeviceId) renderDetail();
  });

  on('alert', (outcome) => {
    const alert = outcome.alert;
    if (!alert) return;
    const tone = alert.severity === 'critical' ? 'critical' : alert.severity === 'warning' ? 'warning' : 'ok';
    pushTicker(`${outcome.event.toUpperCase()} ${alert.device_id}: ${alert.message}`, outcome.event === 'resolved' ? 'ok' : tone);
    renderStats();
    renderAlerts(alertFilter, handleResolveAlert, handleSelectDevice);
    renderDeviceList(handleSelectDevice);
    if (scene) scene.refreshStates();
  });

  on('alerts-replaced', () => {
    renderStats();
    renderAlerts(alertFilter, handleResolveAlert, handleSelectDevice);
    if (scene) scene.refreshStates();
  });

  on('selection', () => {
    renderDeviceList(handleSelectDevice);
    renderDetail();
    loadChart();
  });

  on('connection', (state) => setConnection(state));

  on('decode-error', (payload) => pushTicker(`decode error on ${payload.topic}`, 'warning'));
}

// --- 3D --------------------------------------------------------------------

async function buildScene() {
  const viewport = el('viewport');
  const hint = el('viewport-hint');
  try {
    const module = await import('./scene3d.js');
    scene = new module.TwinScene(viewport, { onSelectNode: handleSelectNode });
    if (store.twin) {
      scene.build(store.twin);
      scene.setActiveFloor(store.activeFloor);
      scene.setLabelsVisible(store.labelsVisible);
      scene.refreshStates();
    }
    hint.hidden = true;
  } catch (error) {
    console.error('3D scene unavailable', error);
    hint.hidden = false;
    hint.innerHTML =
      '3D view unavailable — three.js could not be loaded.<br>' +
      'The dashboard still works: device list, charts, alerts and rules are live.';
  }
}

// --- bootstrap -------------------------------------------------------------

async function bootstrap(isRefresh = false) {
  try {
    const snapshot = await api.twinState();
    applySnapshot(snapshot);
    if (scene && !isRefresh) {
      scene.build(store.twin);
      scene.setActiveFloor(store.activeFloor);
    }
    if (isRefresh) pushTicker('snapshot refreshed');
  } catch (error) {
    pushTicker(`snapshot failed: ${error.message}`, 'critical');
    el('viewport-hint').hidden = false;
    el('viewport-hint').textContent = `backend unreachable: ${error.message}`;
  }
}

async function main() {
  chart = new LineChart(el('chart-canvas'));
  wireControls();
  wireStore();
  setConnection('connecting');

  await bootstrap();
  await buildScene();
  await renderFunctionHelp();

  const live = new LiveConnection('/ws');
  live.connect();
  window.addEventListener('beforeunload', () => live.close());

  // Health and relative timestamps drift without a periodic nudge.
  setInterval(async () => {
    try {
      store.health = await api.health();
    } catch {
      /* the connection badge already reports this */
    }
    renderStats();
    renderDeviceList(handleSelectDevice);
  }, 10_000);

  // Keep the open chart following live data.
  setInterval(() => {
    if (store.selectedDeviceId && store.chartMetric) loadChart();
  }, 15_000);
}

main();
