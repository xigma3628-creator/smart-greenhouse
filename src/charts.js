// 轻量 canvas 图表（无第三方依赖）
function prep(canvas) {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = canvas.clientWidth || 300;
  const h = canvas.clientHeight || 120;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}

export function sparkline(canvas, data, color = '#3ddc97') {
  const { ctx, w, h } = prep(canvas);
  if (!data || data.length < 2) return;
  const min = Math.min(...data), max = Math.max(...data);
  const span = max - min || 1;
  ctx.beginPath();
  data.forEach((v, i) => {
    const x = (i / (data.length - 1)) * (w - 4) + 2;
    const y = h - 4 - ((v - min) / span) * (h - 8);
    i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.strokeStyle = color;
  ctx.lineWidth = 1.4;
  ctx.stroke();
  const g = ctx.createLinearGradient(0, 0, 0, h);
  g.addColorStop(0, color + '55');
  g.addColorStop(1, color + '00');
  ctx.lineTo(w - 2, h); ctx.lineTo(2, h); ctx.closePath();
  ctx.fillStyle = g;
  ctx.fill();
}

export function lineChart(canvas, series, opts = {}) {
  const { ctx, w, h } = prep(canvas);
  const pad = { l: 34, r: 8, t: 10, b: 18 };
  const iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  const all = series.flatMap((s) => s.data).filter((v) => v !== null && Number.isFinite(Number(v))).map(Number);
  if (!all.length) return;
  let min = opts.yMin ?? Math.min(...all);
  let max = opts.yMax ?? Math.max(...all);
  if (max - min < 1e-6) max = min + 1;

  ctx.strokeStyle = 'rgba(31,51,80,.75)';
  ctx.fillStyle = '#54708f';
  ctx.font = '10px Segoe UI, Microsoft YaHei';
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + (ih * i) / 4;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
    const v = max - ((max - min) * i) / 4;
    ctx.fillText(opts.fmtY ? opts.fmtY(v) : v.toFixed(0), 4, y + 3);
  }
  const n = Math.max(...series.map((s) => s.data.length));
  if (opts.xLabels) {
    const step = Math.max(1, Math.floor(n / opts.xLabels.length));
    opts.xLabels.forEach((lb, i) => {
      const x = pad.l + (iw * (i * step)) / Math.max(1, n - 1);
      ctx.fillText(lb, Math.min(x, w - 26), h - 5);
    });
  } else {
    const hours = 6;
    for (let i = 0; i <= hours; i++) {
      const x = pad.l + (iw * i) / hours;
      ctx.fillText(`${String(Math.round(24 / hours * i)).padStart(2, '0')}:00`, Math.min(x, w - 30), h - 5);
    }
  }
  for (const s of series) {
    const d = s.data;
    if (d.length < 2) continue;
    let started = false;
    let hasGap = false;
    ctx.beginPath();
    d.forEach((raw, i) => {
      if (raw === null || !Number.isFinite(Number(raw))) {
        started = false;
        hasGap = true;
        return;
      }
      const v = Number(raw);
      const x = pad.l + (iw * i) / Math.max(1, n - 1);
      const y = pad.t + ih - ((v - min) / (max - min)) * ih;
      if (started) ctx.lineTo(x, y);
      else ctx.moveTo(x, y);
      started = true;
    });
    ctx.strokeStyle = s.color;
    ctx.lineWidth = 1.6;
    ctx.stroke();
    if (s.fill && !hasGap) {
      ctx.lineTo(pad.l + (iw * (d.length - 1)) / Math.max(1, n - 1), pad.t + ih);
      ctx.lineTo(pad.l, pad.t + ih);
      ctx.closePath();
      const g = ctx.createLinearGradient(0, pad.t, 0, pad.t + ih);
      g.addColorStop(0, s.color + '44');
      g.addColorStop(1, s.color + '00');
      ctx.fillStyle = g;
      ctx.fill();
    }
  }
}

export function barChart(canvas, labels, series, opts = {}) {
  const { ctx, w, h } = prep(canvas);
  const pad = { l: 34, r: 8, t: 12, b: 20 };
  const iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  const all = series.flatMap((s) => s.data);
  const max = opts.yMax ?? Math.max(1, ...all) * 1.15;
  ctx.strokeStyle = 'rgba(31,51,80,.75)';
  ctx.fillStyle = '#54708f';
  ctx.font = '10px Segoe UI, Microsoft YaHei';
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + (ih * i) / 4;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
    ctx.fillText((max - (max * i) / 4).toFixed(0), 4, y + 3);
  }
  const n = labels.length;
  const gw = iw / n;
  const bw = Math.min(18, (gw * 0.62) / series.length);
  labels.forEach((lb, i) => {
    ctx.fillStyle = '#54708f';
    ctx.fillText(lb, pad.l + gw * i + gw / 2 - 14, h - 6);
    series.forEach((s, k) => {
      const v = s.data[i] || 0;
      const bh = (v / max) * ih;
      const x = pad.l + gw * i + gw / 2 - (bw * series.length) / 2 + k * bw;
      ctx.fillStyle = s.color;
      ctx.globalAlpha = 0.9;
      rounded(ctx, x, pad.t + ih - bh, bw - 2, bh, 3);
      ctx.globalAlpha = 1;
    });
  });
}

function rounded(ctx, x, y, w, h, r) {
  r = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.fill();
}