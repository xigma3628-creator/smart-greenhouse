import { DEVICES } from './engine.js';

const POINTS = ['temp', 'hum', 'lux', 'co2', 'moist'];
const finite = (v) => (v === null || v === undefined || v === '') ? null : Number.isFinite(Number(v)) ? Number(v) : null;
const localDate = (d = new Date()) => {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
};

export class LiveEngine {
  constructor() {
    this.isLive = true;
    this.speed = 1;
    this.mode = 'auto';
    this.env = { temp: null, hum: null, lux: null, co2: null, moist: null };
    this.out = { temp: null, hum: null, wind: null, rad: null };
    this.act = Object.fromEntries(DEVICES.map((d) => [d.id, false]));
    this.deviceInfo = {};
    this.alarmList = [];
    this.events = [];
    this.series = { temp: [], hum: [], lux: [], co2: [], moist: [] };
    this.historySeries = { temp: [], hum: [], lux: [], co2: [], moist: [] };
    this.historyX = [];
    this.rules = [];
    this.ruleHit = {};
    this.reportRows = [];
    this.today = { spore: 0, pest: 0, trap: 0 };
    this.ppHistory = [];
    this.tickFns = new Set();
    this.pending = new Set();
    this.stale = [];
    this.safeMode = false;
    this.envTs = null;
    this.status = '连接中';
    this.connected = false;
    this.edgeOnline = null;
    this.token = new URLSearchParams(location.search).get('token') || localStorage.getItem('gh_live_token') || '';
    this.authHandler = null;
    this.authNotified = false;
    this.started = false;
    this.ws = null;
    this.retry = 0;
    this.stopped = false;
    this.apiBase = location.protocol.startsWith('http') ? '' : 'http://127.0.0.1:8080';
  }

  onTick(fn) { this.tickFns.add(fn); }

  emit() { this.tickFns.forEach((fn) => fn(this)); }

  async request(path, options = {}) {
    const res = await fetch(this.apiBase + path, {
      cache: 'no-store',
      headers: { Accept: 'application/json', ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}), ...(options.body ? { 'Content-Type': 'application/json' } : {}) },
      ...options,
    });
    if (!res.ok) {
      if (res.status === 401 && !this.authNotified && this.authHandler) {
        this.authNotified = true;
        this.authHandler();
      }
      let detail = '';
      try { detail = (await res.json()).detail || ''; } catch (_) {}
      throw new Error(detail || `HTTP ${res.status}`);
    }
    return res.status === 204 ? null : res.json();
  }

  async start() {
    this.started = true;
    await this.refreshAll();
    if (this.stopped) return;
    this.connect();
    this.syncTimer = setInterval(() => this.refreshAll(), 15000);
  }

  async refreshAll() {
    await Promise.allSettled([
      this.refresh(),
      this.refreshHistory(),
      this.refreshReport(),
      this.refreshRules(),
      this.refreshAlarms(),
    ]);
    this.emit();
  }

  async refresh() {
    try {
      const overview = await this.request('/api/overview');
      if (overview.env) this.applyEnv(overview.env, false);
      for (const [device, info] of Object.entries(overview.devices || {})) {
        if (!(device in this.act)) continue;
        this.act[device] = Boolean(info.on);
        this.deviceInfo[device] = info;
      }
      this.alarmList = (overview.alarms || []).map((a) => this.normalizeAlarm(a));
      this.stale = Array.isArray(overview.stale) ? overview.stale : [];
      this.safeMode = Boolean(overview.safeMode);
      this.edgeOnline = overview.edge?.online ?? null;
      if (overview.edge?.online === false) this.status = '边缘离线';
      else if (overview.mqtt === 'down') this.status = this.connected ? 'MQTT 离线 · WS 在线' : 'MQTT 离线';
      else if (!this.connected) this.status = '后端在线 · WS 重连中';
      else this.status = '实时连接';
      this.updateRuleHits();
    } catch (err) {
      this.status = '后端连接失败';
      this.pushEvent(`后端连接失败：${err.message}`, 'warn');
    }
  }

  async refreshHistory() {
    try {
      const data = await this.request('/api/history?points=temp,hum,lux,co2,moist&hours=24&step=5m');
      this.historyX = Array.isArray(data.x) ? data.x : [];
      for (const point of POINTS) {
        const values = Array.isArray(data.series?.[point]) ? data.series[point] : [];
        this.historySeries[point] = values.map(finite);
        this.series[point] = this.historySeries[point].filter((v) => v !== null);
      }
    } catch (err) {
      this.pushEvent(`历史曲线加载失败：${err.message}`, 'warn');
    }
  }

  async refreshReport() {
    try {
      const rows = await this.request('/api/report/daily?days=7');
      this.reportRows = Array.isArray(rows) ? rows : [];
      this.today = this.reportRows.find((r) => r.date === localDate()) || this.reportRows[this.reportRows.length - 1] || {};
      this.ppHistory = this.reportRows.map((r) => ({ d: r.date, spore: 0, pest: 0 }));
    } catch (err) {
      this.pushEvent(`日报加载失败：${err.message}`, 'warn');
    }
  }

  async refreshRules() {
    try {
      const rules = await this.request('/api/rules');
      this.rules = Array.isArray(rules) ? rules : [];
      this.updateRuleHits();
    } catch (err) {
      this.pushEvent(`策略加载失败：${err.message}`, 'warn');
    }
  }

  async refreshAlarms() {
    try {
      const rows = await this.request('/api/alarms?limit=50');
      if (Array.isArray(rows)) this.alarmList = rows.map((a) => this.normalizeAlarm(a));
    } catch (err) {
      this.pushEvent(`告警加载失败：${err.message}`, 'warn');
    }
  }

  applyEnv(env, append = true) {
    for (const point of POINTS) {
      const value = finite(env[point]);
      if (value !== null) this.env[point] = value;
    }
    this.env.solar = finite(env.solar);
    this.env.hour = finite(env.hour);
    this.stale = Array.isArray(env.stale) ? env.stale : [];
    this.safeMode = Boolean(env.safeMode);
    this.envTs = env.ts || this.envTs;
    if (append && env.ts && env.ts === this.lastPushedTs) return;
    if (append) {
      this.lastPushedTs = env.ts;
      for (const point of POINTS) {
        const value = finite(env[point]);
        this.historySeries[point].push(value);
        if (this.historySeries[point].length > 360) this.historySeries[point].shift();
        if (value === null) continue;
        this.series[point].push(value);
        if (this.series[point].length > 360) this.series[point].shift();
      }
      this.historyX.push(env.ts);
      if (this.historyX.length > 360) this.historyX.shift();
    }
    this.updateRuleHits();
    this.emit();
  }

  normalizeAlarm(a) {
    const ts = a.ts || new Date().toISOString();
    return { ts, t: this.fmt(new Date(ts.replace(' ', 'T'))), level: a.level || 'info', msg: String(a.msg || '') };
  }

  pushEvent(msg, level = 'ev') {
    this.events.unshift({ t: this.fmt(), level, msg });
    if (this.events.length > 60) this.events.pop();
  }

  updateRuleHits() {
    this.ruleHit = {};
    for (const rule of this.rules) {
      if (!rule || !rule.enabled || !Array.isArray(rule.when)) continue;
      this.ruleHit[rule.id] = rule.when.every((c) => {
        const value = finite(this.env[c.point]);
        if (value === null) return false;
        if (c.onAbove !== undefined && value <= Number(c.onAbove)) return false;
        if (c.onBelow !== undefined && value >= Number(c.onBelow)) return false;
        return true;
      });
    }
  }

  connect() {
    if (this.stopped) return;
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) return;
    const base = this.apiBase || location.origin;
    const wsUrl = new URL('/ws', base);
    wsUrl.protocol = wsUrl.protocol === 'https:' ? 'wss:' : 'ws:';
    if (this.token) wsUrl.searchParams.set('token', this.token);
    this.ws = new WebSocket(wsUrl);
    this.ws.onopen = () => {
      this.connected = true;
      this.retry = 0;
      this.status = '实时连接';
      this.pushEvent('实时链路已连接', 'ev');
      this.emit();
      this.refreshAll();
    };
    this.ws.onmessage = (event) => {
      let packet;
      try { packet = JSON.parse(event.data); } catch (_) { return; }
      if (packet.type === 'telemetry') this.applyEnv(packet.data || {});
      else if (packet.type === 'state') this.applyState(packet.data || {});
      else if (packet.type === 'edge') {
        this.edgeOnline = Boolean(packet.data?.online);
        this.status = this.edgeOnline ? '实时连接' : '边缘离线';
        this.emit();
      } else if (packet.type === 'alarm') {
        const alarm = this.normalizeAlarm(packet.data || {});
        if (!this.alarmList.some((a) => a.ts === alarm.ts && a.msg === alarm.msg)) this.alarmList.unshift(alarm);
        this.alarmList = this.alarmList.slice(0, 50);
        this.emit();
      }
    };
    this.ws.onclose = () => {
      this.connected = false;
      this.ws = null;
      this.status = '连接断开 · 自动重连';
      this.emit();
      if (this.stopped) return;
      const delay = Math.min(30000, 1000 * 2 ** this.retry);
      this.retry += 1;
      setTimeout(() => { this.refreshAll().finally(() => this.connect()); }, delay);
    };
    this.ws.onerror = () => { this.ws?.close(); };
  }

  applyState(data) {
    if (!data.device || !(data.device in this.act)) return;
    this.act[data.device] = Boolean(data.on);
    this.deviceInfo[data.device] = data;
    this.emit();
  }

  async toggle(id) {
    if (!(id in this.act) || this.pending.has(id)) return;
    this.pending.add(id);
    this.emit();
    try {
      const ack = await this.request('/api/cmd', {
        method: 'POST',
        body: JSON.stringify({ device: id, action: this.act[id] ? 'off' : 'on' }),
      });
      if (!ack.ok) throw new Error('边缘机拒绝指令');
      this.act[id] = Boolean(ack.on);
      this.pushEvent(`${DEVICES.find((d) => d.id === id)?.name || id} ${ack.on ? '开启' : '关闭'}成功（${ack.requestId}）`, 'ev');
      return ack;
    } catch (err) {
      this.pushEvent(`${DEVICES.find((d) => d.id === id)?.name || id}控制失败：${err.message}`, 'warn');
      throw err;
    } finally {
      this.pending.delete(id);
      this.emit();
    }
  }

  setMode() {
    this.pushEvent('实时模式由边缘机策略控制；手动指令接管 60 秒', 'ev');
    this.emit();
  }

  fmt(d = this.envTs ? new Date(this.envTs.replace(' ', 'T')) : new Date()) {
    if (Number.isNaN(d.getTime())) d = new Date();
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  }

  rows7() {
    const today = localDate();
    return this.reportRows.map((r) => ({
      ...r,
      tmax: Number(r.tmax || 0).toFixed(1),
      tmin: Number(r.tmin || 0).toFixed(1),
      humAvg: Math.round(Number(r.humAvg || 0)),
      lightH: Number(r.lightH || 0).toFixed(1),
      irrig: Math.round(Number(r.irrig || 0)),
      alarms: Math.round(Number(r.alarms || 0)),
      lightsH: Number(r.lightH || 0),
      fansH: null,
      padH: null,
      spore: null,
      pest: null,
      today: r.date === today,
    }));
  }

  setToken(token) {
    this.token = String(token || '').trim();
    localStorage.setItem('gh_live_token', this.token);
    this.authNotified = false;
    if (!this.started) return;
    this.stop();
    this.stopped = false;
    this.connected = false;
    this.ws = null;
    this.retry = 0;
    this.start();
  }

  stop() {
    this.started = false;
    this.stopped = true;
    clearInterval(this.syncTimer);
    this.ws?.close();
  }
}
