// Single mutable store with a tiny subscribe/emit bus. Views read `store.*`
// and re-render on the events they care about -- no framework, no diffing.

const listeners = new Map();

export const store = {
  twin: null,
  devices: new Map(),      // device_id -> device record
  latest: new Map(),       // device_id -> { metric: {value, ts, quality} }
  alerts: new Map(),       // alert_id -> alert record
  rules: [],
  health: null,

  selectedDeviceId: null,
  activeFloor: null,
  chartMetric: null,
  chartMinutes: 15,
  labelsVisible: true,

  frameTimestamps: [],     // rolling window used for the frames/min stat
};

export function on(event, handler) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(handler);
  return () => listeners.get(event).delete(handler);
}

export function emit(event, payload) {
  const handlers = listeners.get(event);
  if (!handlers) return;
  for (const handler of handlers) {
    try {
      handler(payload);
    } catch (error) {
      console.error(`listener for "${event}" failed`, error);
    }
  }
}

// --- derived state ---------------------------------------------------------

export function deviceState(deviceId) {
  const device = store.devices.get(deviceId);
  if (!device) return 'offline';
  if (!device.online) return 'offline';
  let worst = 'ok';
  for (const alert of store.alerts.values()) {
    if (alert.device_id !== deviceId || alert.state !== 'firing') continue;
    if (alert.severity === 'critical') return 'critical';
    if (alert.severity === 'warning') worst = 'warning';
    else if (worst === 'ok') worst = 'info';
  }
  return worst;
}

export function nodeState(nodeId) {
  const bound = [...store.devices.values()].filter((d) => d.twin_node === nodeId);
  if (bound.length === 0) return 'unbound';
  const states = bound.map((d) => deviceState(d.device_id));
  for (const rank of ['critical', 'warning', 'info', 'ok']) {
    if (states.includes(rank)) return rank;
  }
  return 'offline';
}

export function devicesForNode(nodeId) {
  return [...store.devices.values()].filter((d) => d.twin_node === nodeId);
}

export function openAlertCount() {
  let count = 0;
  for (const alert of store.alerts.values()) if (alert.state === 'firing') count += 1;
  return count;
}

export function framesPerMinute() {
  const cutoff = Date.now() - 60_000;
  store.frameTimestamps = store.frameTimestamps.filter((ts) => ts >= cutoff);
  return store.frameTimestamps.length;
}

// --- mutations -------------------------------------------------------------

export function applySnapshot(snapshot) {
  if (snapshot.twin) store.twin = snapshot.twin;
  if (snapshot.devices) {
    store.devices = new Map(snapshot.devices.map((d) => [d.device_id, d]));
  }
  if (snapshot.latest) {
    store.latest = new Map(
      Object.entries(snapshot.latest).map(([id, metrics]) => [
        id,
        Object.fromEntries(Object.entries(metrics).map(([m, r]) => [m, r])),
      ]),
    );
  }
  if (snapshot.alerts) {
    store.alerts = new Map(snapshot.alerts.map((a) => [a.alert_id, a]));
  }
  if (snapshot.rules) store.rules = snapshot.rules;
  if (snapshot.health) store.health = snapshot.health;
  emit('snapshot');
}

export function applyTelemetry(frame) {
  const device = store.devices.get(frame.device_id);
  if (device) {
    device.last_seen = frame.ts;
    device.online = true;
  } else {
    store.devices.set(frame.device_id, {
      device_id: frame.device_id,
      name: frame.device_name || frame.device_id,
      kind: 'sensor',
      twin_node: '',
      online: true,
      last_seen: frame.ts,
      meta: {},
    });
  }

  const bucket = store.latest.get(frame.device_id) || {};
  for (const [metric, value] of Object.entries(frame.metrics || {})) {
    bucket[metric] = { metric, value, ts: frame.ts, quality: frame.quality ?? 100 };
  }
  store.latest.set(frame.device_id, bucket);
  store.frameTimestamps.push(Date.now());

  emit('telemetry', frame);
}

export function applyAlertEvent(outcome) {
  if (!outcome.alert) return;
  store.alerts.set(outcome.alert.alert_id, outcome.alert);
  emit('alert', outcome);
}

export function replaceAlerts(alerts) {
  store.alerts = new Map(alerts.map((a) => [a.alert_id, a]));
  emit('alerts-replaced');
}

export function selectDevice(deviceId) {
  if (store.selectedDeviceId === deviceId) return;
  store.selectedDeviceId = deviceId;
  store.chartMetric = null;
  emit('selection', deviceId);
}
