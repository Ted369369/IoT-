// Thin REST client. Every call returns parsed JSON or throws an ApiError whose
// message is the backend's `detail` field, which the UI shows verbatim.

const BASE = '';

export class ApiError extends Error {
  constructor(message, status, body) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.body = body;
  }
}

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(BASE + path, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
  } catch (cause) {
    throw new ApiError('network unreachable', 0, null);
  }

  if (response.status === 204) return null;

  const text = await response.text();
  let body = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = { detail: text };
    }
  }

  if (!response.ok) {
    const detail = body && body.detail ? body.detail : response.statusText;
    throw new ApiError(typeof detail === 'string' ? detail : JSON.stringify(detail), response.status, body);
  }
  return body;
}

export const api = {
  health: () => request('/api/health'),

  twinState: () => request('/api/twin/state'),
  reloadTwin: () => request('/api/twin/reload', { method: 'POST' }),

  devices: () => request('/api/devices'),
  device: (id) => request(`/api/devices/${encodeURIComponent(id)}`),
  patchDevice: (id, patch) =>
    request(`/api/devices/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(patch) }),
  command: (id, command) =>
    request(`/api/devices/${encodeURIComponent(id)}/command`, {
      method: 'POST',
      body: JSON.stringify({ command }),
    }),

  series: (id, metric, minutes, rollup = false) =>
    request(
      `/api/telemetry/${encodeURIComponent(id)}/series?metric=${encodeURIComponent(metric)}` +
        `&minutes=${minutes}&rollup=${rollup ? 'true' : 'false'}`,
    ),
  metrics: (id) => request(`/api/telemetry/${encodeURIComponent(id)}/metrics`),

  alerts: (state = 'firing', limit = 200) => request(`/api/alerts?state=${state}&limit=${limit}`),
  resolveAlert: (id) => request(`/api/alerts/${encodeURIComponent(id)}/resolve`, { method: 'POST' }),

  rules: () => request('/api/rules'),
  ruleFunctions: () => request('/api/rules/functions'),
  createRule: (rule) => request('/api/rules', { method: 'POST', body: JSON.stringify(rule) }),
  patchRule: (id, patch) =>
    request(`/api/rules/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(patch) }),
  deleteRule: (id) => request(`/api/rules/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  previewRule: (expression, deviceId) =>
    request('/api/rules/preview', {
      method: 'POST',
      body: JSON.stringify({ expression, device_id: deviceId }),
    }),
  evaluateNow: () => request('/api/rules/evaluate', { method: 'POST' }),
};
