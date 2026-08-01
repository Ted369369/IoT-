// Canvas line chart. Hand-rolled rather than pulled from a CDN so the
// dashboard has exactly one external dependency (three.js) and no build step.

const PADDING = { top: 12, right: 12, bottom: 22, left: 46 };

function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

function niceStep(range, targetTicks) {
  if (range <= 0) return 1;
  const rough = range / targetTicks;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const normalised = rough / magnitude;
  const step = normalised >= 5 ? 10 : normalised >= 2 ? 5 : normalised >= 1 ? 2 : 1;
  return step * magnitude;
}

function formatValue(value) {
  const abs = Math.abs(value);
  if (abs >= 1000) return value.toFixed(0);
  if (abs >= 100) return value.toFixed(1);
  if (abs >= 1) return value.toFixed(2);
  return value.toFixed(3);
}

function formatClock(ts) {
  const date = new Date(ts);
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
}

export class LineChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.points = [];
    this.label = '';
    this.hover = null;

    canvas.addEventListener('mousemove', (event) => {
      const rect = canvas.getBoundingClientRect();
      this.hover = { x: event.clientX - rect.left, y: event.clientY - rect.top };
      this.draw();
    });
    canvas.addEventListener('mouseleave', () => {
      this.hover = null;
      this.draw();
    });

    this.resizeObserver = new ResizeObserver(() => this.draw());
    this.resizeObserver.observe(canvas);
  }

  setData(points, label) {
    this.points = Array.isArray(points) ? points : [];
    this.label = label || '';
    this.draw();
  }

  clear() {
    this.points = [];
    this.draw();
  }

  draw() {
    const { canvas, ctx } = this;
    const ratio = window.devicePixelRatio || 1;
    const width = canvas.clientWidth || 320;
    const height = canvas.clientHeight || 200;

    if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const text = cssVar('--text-faint', '#63748a');
    const line = cssVar('--line-soft', '#1c2735');
    const accent = cssVar('--accent', '#45b8e0');

    if (this.points.length === 0) {
      ctx.fillStyle = text;
      ctx.font = '12px ui-monospace, monospace';
      ctx.textAlign = 'center';
      ctx.fillText('no samples in range', width / 2, height / 2);
      return;
    }

    const plotW = width - PADDING.left - PADDING.right;
    const plotH = height - PADDING.top - PADDING.bottom;

    const xs = this.points.map((p) => p.ts);
    const ys = this.points.map((p) => p.value);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    let minY = Math.min(...ys);
    let maxY = Math.max(...ys);
    if (minY === maxY) {
      minY -= 1;
      maxY += 1;
    } else {
      const pad = (maxY - minY) * 0.12;
      minY -= pad;
      maxY += pad;
    }

    const sx = (ts) => PADDING.left + (maxX === minX ? plotW / 2 : ((ts - minX) / (maxX - minX)) * plotW);
    const sy = (value) => PADDING.top + plotH - ((value - minY) / (maxY - minY)) * plotH;

    // horizontal grid + y labels
    ctx.strokeStyle = line;
    ctx.fillStyle = text;
    ctx.lineWidth = 1;
    ctx.font = '10px ui-monospace, monospace';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';

    const step = niceStep(maxY - minY, 4);
    const first = Math.ceil(minY / step) * step;
    for (let value = first; value <= maxY; value += step) {
      const y = sy(value);
      ctx.beginPath();
      ctx.moveTo(PADDING.left, y);
      ctx.lineTo(width - PADDING.right, y);
      ctx.stroke();
      ctx.fillText(formatValue(value), PADDING.left - 6, y);
    }

    // x labels
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    const ticks = Math.min(5, this.points.length);
    for (let i = 0; i < ticks; i += 1) {
      const ts = minX + ((maxX - minX) * i) / Math.max(1, ticks - 1);
      ctx.fillText(formatClock(ts), sx(ts), height - PADDING.bottom + 6);
    }

    // area + line
    ctx.beginPath();
    this.points.forEach((point, index) => {
      const x = sx(point.ts);
      const y = sy(point.value);
      if (index === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });

    const gradient = ctx.createLinearGradient(0, PADDING.top, 0, PADDING.top + plotH);
    gradient.addColorStop(0, 'rgba(69, 184, 224, 0.28)');
    gradient.addColorStop(1, 'rgba(69, 184, 224, 0.02)');

    ctx.save();
    ctx.lineTo(sx(maxX), PADDING.top + plotH);
    ctx.lineTo(sx(minX), PADDING.top + plotH);
    ctx.closePath();
    ctx.fillStyle = gradient;
    ctx.fill();
    ctx.restore();

    ctx.beginPath();
    this.points.forEach((point, index) => {
      const x = sx(point.ts);
      const y = sy(point.value);
      if (index === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = accent;
    ctx.lineWidth = 1.6;
    ctx.stroke();

    // hover crosshair
    if (this.hover && this.hover.x >= PADDING.left && this.hover.x <= width - PADDING.right) {
      let nearest = this.points[0];
      let bestDistance = Infinity;
      for (const point of this.points) {
        const distance = Math.abs(sx(point.ts) - this.hover.x);
        if (distance < bestDistance) {
          bestDistance = distance;
          nearest = point;
        }
      }
      const x = sx(nearest.ts);
      const y = sy(nearest.value);

      ctx.strokeStyle = 'rgba(230, 237, 245, 0.25)';
      ctx.beginPath();
      ctx.moveTo(x, PADDING.top);
      ctx.lineTo(x, PADDING.top + plotH);
      ctx.stroke();

      ctx.fillStyle = accent;
      ctx.beginPath();
      ctx.arc(x, y, 3, 0, Math.PI * 2);
      ctx.fill();

      const label = `${formatValue(nearest.value)} @ ${formatClock(nearest.ts)}`;
      ctx.font = '11px ui-monospace, monospace';
      const boxWidth = ctx.measureText(label).width + 12;
      const boxX = Math.min(width - PADDING.right - boxWidth, Math.max(PADDING.left, x - boxWidth / 2));
      ctx.fillStyle = 'rgba(13, 19, 27, 0.92)';
      ctx.strokeStyle = cssVar('--line', '#253244');
      ctx.beginPath();
      ctx.rect(boxX, PADDING.top + 2, boxWidth, 20);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = cssVar('--text', '#e6edf5');
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(label, boxX + 6, PADDING.top + 12);
    }
  }
}
