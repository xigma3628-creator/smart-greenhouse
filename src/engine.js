// 模拟引擎：环境模型 + 闭环策略 + 告警 + 日报聚合
export const DEVICES = [
  { id: 'vents',  name: '顶开窗',     icon: '窗', note: '每跨通长 ×9，电机 27 台' },
  { id: 'fans',   name: '负压风机',   icon: '风', note: 'Φ1380 ×4，侧墙低位' },
  { id: 'pad',    name: '湿帘水泵',   icon: '帘', note: '侧墙湿帘 + 供回水管' },
  { id: 'shade',  name: '内遮阳',     icon: '遮', note: '电动开合，绿色幕布' },
  { id: 'lights', name: 'LED 补光',   icon: '灯', note: '吊装圆盘灯具' },
  { id: 'fert',   name: '水肥滴灌',   icon: '肥', note: '单通道施肥机 + 双滴灌带' },
];

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const rnd = (a) => Math.random() * a;

function dayKey(d) {
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

// 预生成近 6 天历史日报 + 今日 0 点至当前
function makeHistory() {
  const rows = [];
  const now = new Date();
  for (let i = 6; i >= 1; i--) {
    const d = new Date(now.getTime() - i * 86400000);
    const w = 0.6 + rnd(0.8);
    rows.push({
      date: dayKey(d),
      tmax: (29 + 5 * w + rnd(2)).toFixed(1),
      tmin: (8 + 3 * w + rnd(1.5)).toFixed(1),
      humAvg: Math.round(68 + 14 * w),
      lightH: (3.5 + 5 * w).toFixed(1),
      irrig: 2 + Math.round(3 * w),
      alarms: Math.round(rnd(3)),
      lightsH: (2 + 6 * w),
      fansH: (1.5 + 4 * w),
      padH: (0.5 + 2.5 * w),
      spore: Math.round(18 + 40 * w),
      pest: Math.round(10 + 30 * w),
    });
  }
  return rows;
}

export class Engine {
  constructor() {
    const now = new Date();
    this.time = new Date(now);
    this.time.setHours(9, 30, 0, 0);
    this.speed = 120;                    // 1 实秒 = 120 模拟秒
    this.mode = 'auto';
    this.env = { temp: 21.5, hum: 74, lux: 28, co2: 520, moist: 62, ec: 1.6 };
    this.out = { temp: 12.4, hum: 66, wind: 2.1, rad: 260 };
    this.act = { vents: false, fans: false, pad: false, shade: false, lights: false, fert: false };
    this.fertLeft = 0;                   // 剩余滴灌秒（模拟）
    this.alarmList = [];
    this.events = [];
    this.series = { temp: [], hum: [], lux: [] };
    this.rules = [
      { id: 't_high',  label: '温度 ≥ 30℃ → 开窗 + 风机' },
      { id: 'hum_hi',  label: '湿度 ≥ 90% → 通风除湿' },
      { id: 't_low',   label: '温度 ≤ 16℃ → 关窗保温' },
      { id: 'light',   label: '白天光照 < 15 klx → 补光' },
      { id: 'water',   label: '基质含水量 < 40% → 滴灌 15 分钟' },
      { id: 'pad',     label: '强光高温 → 湿帘降温' },
      { id: 'shade',   label: '光照 > 60 klx → 展开遮阳' },
    ];
    this.ruleHit = {};
    this.report = makeHistory();
    this.today = {
      date: dayKey(this.time), tmax: -99, tmin: 99, humSum: 0, humN: 0,
      lightMin: 0, irrig: 0, alarms: 0, fansMin: 0, padMin: 0,
      spore: 30, pest: 18, trap: 6,
      sporeHist: [], pestHist: [],
    };
    this.ppHistory = this.report.map((r) => ({ d: r.date, spore: r.spore, pest: r.pest }));
    this.lastSample = -1e9;
    this.sensorOfflineUntil = 0;
    this.sensorOfflineName = '';
    this.tickFns = new Set();
    this.prefillSeries();
  }

  get hour() { return this.time.getHours() + this.time.getMinutes() / 60; }

  // 用简化模型回填今日已过时段的曲线，图表一打开就有内容
  prefillSeries() {
    const t = new Date(this.time);
    t.setHours(0, 0, 0, 0);
    let temp = 14, hum = 92, lux = 0;
    while (t < this.time) {
      const h = t.getHours() + t.getMinutes() / 60;
      const solar = Math.max(0, Math.sin(((h - 6) / 12) * Math.PI));
      temp += ((15 + 16 * solar) - temp) * 0.08;
      hum += ((88 - 30 * solar) - hum) * 0.08;
      lux = 90 * solar * (0.75 + 0.25 * Math.sin(h * 0.9));
      if (t.getMinutes() % 15 === 0) {
        this.series.temp.push(+temp.toFixed(1));
        this.series.hum.push(Math.round(hum));
        this.series.lux.push(Math.round(lux));
      }
      t.setMinutes(t.getMinutes() + 5);
    }
    this.env.temp = +temp.toFixed(1);
    this.env.hum = Math.round(hum);
    this.env.lux = Math.round(lux);
    this.today.tmax = Math.max(...this.series.temp, -99);
    this.today.tmin = Math.min(...this.series.temp, 99);
    this.today.humN = this.series.hum.length;
    this.today.humSum = this.series.hum.reduce((a, b) => a + b, 0);
    this.today.lightMin = Math.round(this.series.lux.filter((v) => v > 0).length * 15 * 0.6);
    this.events.push({ t: this.fmt(), level: 'ev', msg: '系统接入：传感器节点在线（接入控制柜）' });
    this.events.push({ t: this.fmt(), level: 'ev', msg: '气象站数据同步正常' });
    const ev = (h, m, msg) => {
      const d = new Date(this.time);
      d.setHours(h, m, 0, 0);
      this.events.push({ t: this.fmt(d), level: 'ev', msg });
    };
    ev(8, 12, '自动滴灌完成（15 分钟，3 个分区）');
    ev(8, 40, '自动展开内遮阳（光照 64 klx > 60）');
    ev(9, 10, '孢子捕捉仪上传图像 24 帧，AI 识别 2 例疑似白粉孢子');
  }

  fmt(d = this.time) {
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  onTick(fn) { this.tickFns.add(fn); }

  start() {
    setInterval(() => this.step(), 1000);
  }

  toggle(id, fromUi = true) {
    if (!(id in this.act)) return;
    this.act[id] = !this.act[id];
    if (id === 'fert' && this.act.fert) {
      this.fertLeft = 15 * 60;
      this.today.irrig++;
    }
    if (this.mode === 'manual' && fromUi) {
      this.pushEvent(this.act[id] ? `手动开启 ${DEVICES.find((d) => d.id === id).name}` : `手动关闭 ${DEVICES.find((d) => d.id === id).name}`, 'ev');
    }
  }

  setMode(mode) {
    this.mode = mode;
    this.pushEvent(mode === 'auto' ? '切换为策略自动模式' : '切换为手动模式（策略暂停）', 'ev');
  }

  pushEvent(msg, level = 'ev') {
    this.events.unshift({ t: this.fmt(), level, msg });
    if (level !== 'ev') this.today.alarms++;
    if (this.events.length > 60) this.events.pop();
  }

  alarm(level, msg) {
    const key = msg;
    const dup = this.alarmList.find((a) => a.msg === key && this.time - a.at < 30 * 60 * 1000);
    if (dup) return;
    this.alarmList.unshift({ at: this.time.getTime(), t: this.fmt(), level, msg });
    if (this.alarmList.length > 30) this.alarmList.pop();
    this.pushEvent(msg, level);
  }

  // ---------- 每步推进 ----------
  step() {
    const dt = this.speed;              // 模拟秒
    this.time = new Date(this.time.getTime() + dt * 1000);
    const h = this.hour;
    const day = Math.floor(this.time / 86400000);

    const solar = Math.max(0, Math.sin(((h - 6) / 12) * Math.PI));
    const cloud = 0.72 + 0.18 * Math.sin(day * 0.7 + h * 0.35) + 0.08 * Math.sin(h * 2.3);
    const a = this.act;

    this.out.temp = +(6 + 9 * solar * cloud + 2 * Math.sin(day * 1.3)).toFixed(1);
    this.out.hum = Math.round(clamp(92 - 26 * solar, 50, 96));
    this.out.wind = +(1.2 + 2.6 * Math.abs(Math.sin(h * 0.8))).toFixed(1);
    this.out.rad = Math.round(880 * solar * cloud);

    // 棚内温度
    let tTarget = 15 + 17 * solar * cloud - (a.fans ? 3.8 : 0) - (a.pad ? 3.2 : 0) - (a.vents ? 1.6 : 0) + (a.shade ? -2.2 : 0);
    this.env.temp += (tTarget - this.env.temp) * 0.06 + rnd(0.06) - 0.03;
    this.env.temp = +clamp(this.env.temp, 8, 38).toFixed(1);

    // 湿度
    let hTarget = 90 - 26 * solar * cloud + (a.pad ? 8 : 0) - (a.fans ? 14 : 0) - (a.vents ? 6 : 0);
    this.env.hum += (hTarget - this.env.hum) * 0.08 + rnd(0.3) - 0.15;
    this.env.hum = Math.round(clamp(this.env.hum, 42, 99));

    // 光照（klx）
    const luxT = 90 * solar * cloud * (a.shade ? 0.45 : 1) * 0.86;
    this.env.lux = Math.round(this.env.lux + (luxT - this.env.lux) * 0.3);

    // CO2
    const co2T = a.vents ? 430 : 520 - 90 * solar;
    this.env.co2 = Math.round(this.env.co2 + (co2T - this.env.co2) * 0.05 + rnd(4) - 2);
    this.env.co2 = clamp(this.env.co2, 380, 1200);

    // 基质含水量与滴灌
    if (this.fertLeft > 0) {
      this.fertLeft -= dt;
      this.env.moist += (dt / 60) * 1.6;
      if (this.fertLeft <= 0) { this.act.fert = false; this.pushEvent('滴灌完成（15 分钟）', 'ev'); }
    } else {
      this.env.moist -= (dt / 3600) * 1.1 + rnd(0.03);
    }
    this.env.moist = +clamp(this.env.moist, 18, 96).toFixed(0);
    this.env.ec = +(1.4 + Math.sin(h * 0.5) * 0.25).toFixed(2);

    // 植保计数缓慢累计（每日）
    this.today.spore += (dt / 86400) * (a.fans ? 26 : 34);
    this.today.pest += (dt / 86400) * (h > 18 ? 30 : 12);
    this.today.trap += (dt / 86400) * 9;

    // 设备运行统计
    if (a.fans) this.today.fansMin += dt / 60;
    if (a.pad) this.today.padMin += dt / 60;
    if (a.lights) this.today.lightMin += dt / 60;

    if (this.mode === 'auto') this.applyStrategy(h, solar);

    // 告警
    if (this.env.temp >= 34) this.alarm('err', `棚内温度过高 ${this.env.temp}℃`);
    if (this.env.hum >= 96) this.alarm('warn', `棚内湿度饱和 ${this.env.hum}%（灰霉风险）`);
    if (this.env.co2 > 1050) this.alarm('warn', `CO₂ 浓度偏高 ${this.env.co2} ppm`);
    if (this.today.spore > 60) this.alarm('warn', `孢子捕捉量超阈值 ${Math.round(this.today.spore)} 个/日`);
    if (this.today.pest > 80) this.alarm('warn', `虫情测报超阈值 ${Math.round(this.today.pest)} 头/日`);

    // 传感器偶发离线（演示链路告警）
    if (this.time.getTime() > this.sensorOfflineUntil && this.sensorOfflineName === '' && Math.random() < 0.004) {
      const names = ['棚内 3# 温湿度节点', '光照传感器', '基质水分 5# 探头'];
      this.sensorOfflineName = names[Math.floor(rnd(names.length))];
      this.sensorOfflineUntil = this.time.getTime() + 90 * 1000;
      this.alarm('warn', `${this.sensorOfflineName} 离线（控制柜已切换推定值）`);
    } else if (this.sensorOfflineName && this.time.getTime() > this.sensorOfflineUntil) {
      this.pushEvent(`${this.sensorOfflineName} 恢复在线`, 'ev');
      this.sensorOfflineName = '';
    }

    // 日报与曲线
    this.today.tmax = Math.max(this.today.tmax, this.env.temp);
    this.today.tmin = Math.min(this.today.tmin, this.env.temp);
    this.today.humSum += this.env.hum;
    this.today.humN++;
    if (this.time.getTime() - this.lastSample >= 15 * 60000) {
      this.lastSample = this.time.getTime();
      this.series.temp.push(this.env.temp);
      this.series.hum.push(this.env.hum);
      this.series.lux.push(this.env.lux);
      if (this.series.temp.length > 288) {
        this.series.temp.shift(); this.series.hum.shift(); this.series.lux.shift();
      }
    }

    this.tickFns.forEach((f) => f(this));
  }

  applyStrategy(h, solar) {
    const e = this.env, a = this.act;
    const want = { vents: false, fans: false, pad: false, shade: false, lights: false };
    const why = {};
    // 带滞回的阈值，避免在临界点来回开关
    const tHi = a.fans ? 28.5 : 30;
    const hHi = a.fans ? 87 : 90;
    if (e.temp >= tHi) { want.vents = true; want.fans = true; why.vents = `温度 ${e.temp}℃ ≥ ${tHi}`; }
    if (e.hum >= hHi) { want.vents = true; want.fans = true; why.vents = why.vents || `湿度 ${e.hum}% ≥ ${hHi}`; }
    if (e.temp <= 16 && !want.fans) { want.vents = false; want.fans = false; why.vents = `温度 ${e.temp}℃ ≤ 16，保温`; }
    const luxOn = a.lights ? 18 : 15;
    if (h >= 7 && h < 17 && e.lux < luxOn) { want.lights = true; why.lights = `光照 ${e.lux} klx < ${luxOn}`; }
    if (e.moist < 40 && this.fertLeft <= 0 && !a.fert) {
      this.act.fert = true; this.fertLeft = 15 * 60; this.today.irrig++;
      this.pushEvent(`自动滴灌：基质含水量 ${e.moist}% < 40%`, 'ev');
    }
    const padOn = a.pad ? (solar > 0.45 && e.temp >= 29) : (solar > 0.55 && e.temp >= 31 && e.hum < 70);
    if (padOn) { want.pad = true; why.pad = `强光 ${Math.round(solar * 100)}% 高温 ${e.temp}℃`; }
    const shadeOn = a.shade ? e.lux > 55 : e.lux > 62;
    if (shadeOn) { want.shade = true; why.shade = `光照 ${e.lux} klx > ${a.shade ? 55 : 62}`; }
    if (e.lux < 25) want.shade = false;

    this.ruleHit = {
      t_high: e.temp >= 30, hum_hi: e.hum >= 90, t_low: e.temp <= 16,
      light: want.lights, water: this.fertLeft > 0, pad: want.pad, shade: want.shade,
    };

    for (const k of ['vents', 'fans', 'pad', 'shade', 'lights']) {
      if (want[k] !== a[k]) {
        a[k] = want[k];
        const devName = DEVICES.find((d) => d.id === k).name;
        const reason = why[k] || (want[k] ? '满足开启条件' : '条件解除');
        this.pushEvent(`自动${want[k] ? '开启' : '关闭'} ${devName}（${reason}）`, 'ev');
      }
    }
  }

  reportRow() {
    const t = this.today;
    return {
      date: t.date,
      tmax: (t.tmax > -50 ? t.tmax : 0).toFixed(1),
      tmin: (t.tmin < 50 ? t.tmin : 0).toFixed(1),
      humAvg: t.humN ? Math.round(t.humSum / t.humN) : 0,
      lightH: (t.lightMin / 60).toFixed(1),
      irrig: t.irrig,
      alarms: t.alarms,
      lightsH: t.lightMin / 60,
      fansH: t.fansMin / 60,
      padH: t.padMin / 60,
      spore: Math.round(t.spore),
      pest: Math.round(t.pest),
      today: true,
    };
  }

  rows7() {
    return [...this.report, this.reportRow()];
  }
}