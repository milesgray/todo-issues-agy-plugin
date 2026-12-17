import React, { useEffect, useRef } from 'react';

export function drawLineChart(canvas, options = {}) {
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  const width = (canvas.width = canvas.parentElement?.clientWidth || 400);
  const height = (canvas.height = canvas.parentElement?.clientHeight || 200);
  const data = options.data || [];
  const color = options.color || '#6366f1';

  ctx.clearRect(0, 0, width, height);

  if (data.length === 0) {
    ctx.fillStyle = '#64748b';
    ctx.font = '12px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('No time-series data points available', width / 2, height / 2);
    return;
  }

  const values = data.map((d) => (typeof d === 'number' ? d : d.value));
  const maxVal = Math.max(...values, 10);
  const padLeft = 40;
  const padBottom = 25;
  const padTop = 15;
  const padRight = 15;

  const chartW = width - padLeft - padRight;
  const chartH = height - padTop - padBottom;

  ctx.strokeStyle = 'rgba(255, 255, 255, 0.05)';
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = padTop + (chartH / 4) * i;
    ctx.beginPath();
    ctx.moveTo(padLeft, y);
    ctx.lineTo(width - padRight, y);
    ctx.stroke();

    ctx.fillStyle = '#64748b';
    ctx.font = '10px monospace';
    ctx.textAlign = 'right';
    const valText = Math.round(maxVal - (maxVal / 4) * i);
    ctx.fillText(String(valText), padLeft - 6, y + 3);
  }

  const pts = values.map((v, i) => ({
    x: padLeft + (chartW / Math.max(values.length - 1, 1)) * i,
    y: padTop + chartH - (v / maxVal) * chartH,
  }));

  const grad = ctx.createLinearGradient(0, padTop, 0, height - padBottom);
  grad.addColorStop(0, `${color}44`);
  grad.addColorStop(1, `${color}00`);

  ctx.beginPath();
  ctx.moveTo(pts[0].x, height - padBottom);
  pts.forEach((p) => ctx.lineTo(p.x, p.y));
  ctx.lineTo(pts[pts.length - 1].x, height - padBottom);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  ctx.beginPath();
  ctx.moveTo(pts[0].x, pts[0].y);
  pts.forEach((p) => ctx.lineTo(p.x, p.y));
  ctx.strokeStyle = color;
  ctx.lineWidth = 2.5;
  ctx.stroke();

  pts.forEach((p) => {
    ctx.beginPath();
    ctx.arc(p.x, p.y, 3, 0, Math.PI * 2);
    ctx.fillStyle = '#fff';
    ctx.fill();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.stroke();
  });
}

export function drawBarChart(canvas, options = {}) {
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  const width = (canvas.width = canvas.parentElement?.clientWidth || 400);
  const height = (canvas.height = canvas.parentElement?.clientHeight || 200);
  const items = options.items || [];

  ctx.clearRect(0, 0, width, height);
  if (items.length === 0) return;

  const maxVal = Math.max(...items.map((it) => it.value), 1);
  const padLeft = 45;
  const padBottom = 30;
  const padTop = 15;
  const chartW = width - padLeft - 20;
  const chartH = height - padTop - padBottom;
  const barWidth = Math.min(36, (chartW / items.length) * 0.65);

  items.forEach((it, i) => {
    const x = padLeft + (chartW / items.length) * i + (chartW / items.length - barWidth) / 2;
    const bH = (it.value / maxVal) * chartH;
    const y = padTop + chartH - bH;
    const barColor = it.color || '#8b5cf6';

    ctx.fillStyle = barColor;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(x, y, barWidth, bH, [4, 4, 0, 0]);
    else ctx.rect(x, y, barWidth, bH);
    ctx.fill();

    ctx.fillStyle = '#94a3b8';
    ctx.font = '10px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText(String(it.label || '').slice(0, 8), x + barWidth / 2, height - 10);
  });
}

export function LineChart({ data = [], color = '#6366f1', label = 'Metric', className = '' }) {
  const canvasRef = useRef(null);
  useEffect(() => {
    drawLineChart(canvasRef.current, { data, color, label });
  }, [data, color, label]);
  return <canvas ref={canvasRef} className={className} />;
}

export function BarChart({ items = [], className = '' }) {
  const canvasRef = useRef(null);
  useEffect(() => {
    drawBarChart(canvasRef.current, { items });
  }, [items]);
  return <canvas ref={canvasRef} className={className} />;
}
