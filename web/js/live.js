// WebSocket client with exponential backoff and a heartbeat, so the dashboard
// survives a backend restart without a page reload.

import { applyAlertEvent, applySnapshot, applyTelemetry, emit } from './state.js';

const HEARTBEAT_MS = 20_000;
const MAX_BACKOFF_MS = 15_000;

export class LiveConnection {
  constructor(path = '/ws') {
    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
    this.url = `${scheme}://${window.location.host}${path}`;
    this.socket = null;
    this.attempt = 0;
    this.heartbeat = null;
    this.closed = false;
  }

  connect() {
    this.closed = false;
    emit('connection', 'connecting');

    let socket;
    try {
      socket = new WebSocket(this.url);
    } catch (error) {
      this.scheduleReconnect();
      return;
    }
    this.socket = socket;

    socket.addEventListener('open', () => {
      this.attempt = 0;
      emit('connection', 'live');
      this.heartbeat = setInterval(() => {
        if (socket.readyState === WebSocket.OPEN) socket.send('ping');
      }, HEARTBEAT_MS);
    });

    socket.addEventListener('message', (event) => {
      let message;
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      this.dispatch(message);
    });

    socket.addEventListener('close', () => {
      this.teardown();
      if (!this.closed) this.scheduleReconnect();
    });

    socket.addEventListener('error', () => {
      // 'close' always follows; reconnect is handled there.
    });
  }

  dispatch(message) {
    switch (message.event) {
      case 'snapshot':
        applySnapshot(message.data);
        break;
      case 'telemetry':
        applyTelemetry(message.data);
        break;
      case 'alert':
        applyAlertEvent(message.data);
        break;
      case 'device_status':
        emit('device-status', message.data);
        break;
      case 'decode_error':
        emit('decode-error', message.data);
        break;
      default:
        break;
    }
  }

  teardown() {
    if (this.heartbeat) {
      clearInterval(this.heartbeat);
      this.heartbeat = null;
    }
    this.socket = null;
  }

  scheduleReconnect() {
    emit('connection', 'down');
    this.attempt += 1;
    const delay = Math.min(MAX_BACKOFF_MS, 500 * 2 ** Math.min(this.attempt, 5));
    setTimeout(() => {
      if (!this.closed) this.connect();
    }, delay);
  }

  close() {
    this.closed = true;
    this.teardown();
    if (this.socket) this.socket.close();
  }
}
