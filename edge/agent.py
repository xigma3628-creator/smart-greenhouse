"""M1 边缘控制机（P1）：遥测上报 / 本地规则闭环 / 指令回执 / 安全降级
运行：python edge/agent.py --config edge/config.yaml
"""
import argparse
import json
import os
import sys
import time
import uuid

import yaml

from drivers.sim_driver import SimDriver
from mqtt_link import MqttLink
from rules_engine import RulesEngine
from store import OutboxStore

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

CRITICAL = ("temp", "hum", "moist")


def load_rules(path, overrides):
    with open(path, encoding="utf-8") as handle:
        rules = json.load(handle)
    if not isinstance(rules, list):
        raise ValueError("rules must be a list")
    by_id = {rule.get("id"): rule for rule in rules}
    for rule_id, conditions in (overrides or {}).items():
        if rule_id not in by_id:
            raise ValueError("hysteresis references unknown rule: %s" % rule_id)
        rule = by_id[rule_id]
        if not isinstance(conditions, list) or len(conditions) != len(rule.get("when", [])):
            raise ValueError("hysteresis condition count mismatch: %s" % rule_id)
        for target, source in zip(rule["when"], conditions):
            if source.get("point") != target.get("point"):
                raise ValueError("hysteresis point mismatch: %s" % rule_id)
            for key in ("onAbove", "offBelow", "onBelow", "offAbove"):
                if key in source:
                    value = source[key]
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        raise ValueError("hysteresis values must be numeric: %s" % rule_id)
                    target[key] = value
    return rules


def iso_now():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


class Agent:
    def __init__(self, cfg, cfg_dir, args):
        self.cfg = cfg
        self.site = args.site or cfg["site"]
        self.store = OutboxStore(os.path.join(cfg_dir, cfg["agent"]["db_path"]))
        self.driver = SimDriver(cfg.get("sim", {}))
        if args.fault_stale:
            self.driver.faults.add(args.fault_stale)
        rules_path = os.path.join(cfg_dir, cfg["rules"])
        rules = load_rules(rules_path, cfg.get("hysteresis", {}))
        self.rules_path = rules_path
        self.engine = RulesEngine(rules)
        self.acts = cfg["devices"]["actuators"]
        self.order = cfg["devices"]["actuator_order"]
        self.safe_state = cfg.get("safe_state", {})
        self.interlocks = cfg.get("interlocks", {})
        self.manual_takeover_s = max(0.0, float(cfg.get("manual_takeover_s", 60)))
        for device, requirements in self.interlocks.items():
            if device not in self.order or not isinstance(requirements, list):
                raise ValueError("invalid interlock entry: %s" % device)
            if any(item not in self.order or item == device for item in requirements):
                raise ValueError("invalid interlock dependency for %s" % device)
        for device in cfg.get("restart_safe_devices", []):
            if device not in self.order:
                raise ValueError("unknown restart-safe device: %s" % device)
            self.driver.set_state(device, False)
        self.interval = float(cfg["agent"]["publish_interval_s"])
        self.hb_interval = float(cfg["agent"]["heartbeat_s"])
        self.stale_timeout = float(args.stale_timeout or cfg["agent"]["stale_timeout_s"])
        self.restart_safe_hold_s = max(0.0, float(cfg["agent"].get("restart_safe_hold_s", 15)))
        self.restart_safe_until = time.monotonic() + self.restart_safe_hold_s
        self.restart_hold_logged = self.restart_safe_hold_s == 0
        self.last_good = {}
        self.safe_mode = False
        self.manual_until = {}
        self.alarm_seen = {}
        self.started = time.time()
        self.tick_count = 0
        self.mqtt = MqttLink(
            cfg["broker"], "edge-%s" % self.site,
            self.on_message, self.store, self.on_connected,
        )

    # ---------------- MQTT ----------------
    def t(self, suffix):
        return "gh/%s/%s" % (self.site, suffix)

    def on_connected(self):
        self.mqtt.subscribe(self.t("dev/+/cmd"))
        self.mqtt.subscribe(self.t("edge/test"))
        self.mqtt.subscribe(self.t("edge/rules/reload"))
        sent, left = self.mqtt.flush()
        self.log("MQTT 已连接，补发缓存 %d 条，剩余 %d" % (sent, left))

    def on_message(self, topic, payload):
        parts = topic.split("/")
        if len(parts) == 5 and parts[4] == "cmd":
            self.apply_command(parts[3], payload)
        elif topic == self.t("edge/test"):
            self.inject_fault(payload)
        elif topic == self.t("edge/rules/reload"):
            try:
                self.reload_rules()
            except Exception as exc:
                self.alarm("err", "规则热加载失败：%s" % exc)

    def reload_rules(self):
        rules = load_rules(self.rules_path, self.cfg.get("hysteresis", {}))
        self.engine = RulesEngine(rules)
        self.log("规则已热加载：%d 条" % len(rules))

    def safety_active(self, now=None):
        now = time.monotonic() if now is None else now
        return self.safe_mode or now < self.restart_safe_until

    def inject_fault(self, payload):
        fault = payload.get("fault")
        point = payload.get("point", "temp")
        if fault == "stale":
            self.driver.faults.add(point)
            self.alarm("warn", "故障注入：%s 传感器离线" % point)
        elif fault in ("clear", "none"):
            self.driver.faults.clear()
            self.log("故障注入已清除")

    # ---------------- 指令 ----------------
    def apply_command(self, dev, payload):
        req = payload.get("requestId") or uuid.uuid4().hex[:8]
        action = payload.get("action", "toggle")
        if dev not in self.acts:
            self.mqtt.publish_json(self.t("dev/%s/ack" % dev),
                                   {"requestId": req, "ok": False, "error": "unknown device", "ts": iso_now()})
            return
        cur = self.driver.states[dev]
        target = (not cur) if action == "toggle" else (action == "on")
        if self.safety_active() and target != bool(self.safe_state.get(dev, cur)):
            self.mqtt.publish_json(self.t("dev/%s/ack" % dev),
                                   {"requestId": req, "ok": False, "on": cur,
                                    "error": "safety interlock", "ts": iso_now()})
            self.log("指令 %s %s 被安全态拦截 (req %s)" % (dev, action, req))
            return
        self.driver.set_state(dev, target)
        self.manual_until[dev] = time.monotonic() + self.manual_takeover_s
        self.publish_state(dev)
        self.mqtt.publish_json(self.t("dev/%s/ack" % dev),
                               {"requestId": req, "ok": True, "on": target, "ts": iso_now()})
        self.log("指令 %s %s -> %s (req %s)" % (dev, action, "ON" if target else "OFF", req))

    # ---------------- 发布 ----------------
    def publish_state(self, dev):
        self.mqtt.publish_json(
            self.t("dev/%s/state" % dev),
            {"on": self.driver.states[dev], "ts": iso_now(),
             "runtimeMin": round(self.driver.runtime_min(dev), 1), "source": "edge"},
            retain=True,
        )

    def alarm(self, level, msg):
        key = msg
        now = time.monotonic()
        if key in self.alarm_seen and now - self.alarm_seen[key] < 20:
            return
        self.alarm_seen[key] = now
        self.mqtt.publish_json(self.t("alarm"),
                               {"ts": iso_now(), "level": level, "msg": msg})
        self.log("[ALARM %s] %s" % (level, msg))

    # ---------------- 主循环 ----------------
    def step(self):
        now = time.monotonic()
        dt = now - getattr(self, "last_step", now - self.interval)
        self.last_step = now
        self.tick_count += 1

        self.driver.tick(dt)
        sensors = self.driver.read()

        stale = []
        for p, v in sensors.items():
            if v is not None:
                self.last_good[p] = now
        for p in CRITICAL:
            if sensors.get(p) is None or (now - self.last_good.get(p, 0)) > self.stale_timeout:
                stale.append(p)

        prev_safe = self.safe_mode
        effective_safe = self.safety_active(now)
        if stale and not self.safe_mode:
            self.safe_mode = True
            effective_safe = True
            self.alarm("err", "数据过期（%s）→ 进入安全状态：开窗+风机+关补光" % ",".join(stale))
        elif not stale and self.safe_mode:
            self.safe_mode = False
            self.alarm("info", "数据恢复，退出安全状态")
        if not effective_safe and not self.restart_hold_logged:
            self.restart_hold_logged = True
            self.log("启动安全窗结束，恢复规则控制")
        if self.safe_mode != prev_safe:
            for dev in self.order:
                self.publish_state(dev)

        if effective_safe:
            desired = dict(self.safe_state)
        else:
            engine = self.engine
            desired, events = engine.evaluate(sensors, self.driver.sim_s)
            for ev in events:
                self.alarm("info", ev)

        # 手动接管不能覆盖安全降级或重启安全窗。
        for dev, until in list(self.manual_until.items()):
            if now < until:
                if not effective_safe:
                    desired[dev] = self.driver.states[dev]
            else:
                self.manual_until.pop(dev, None)

        # 依赖型互锁全部来自配置；手动开启泵时也必须满足。
        for dev, requirements in self.interlocks.items():
            if not desired.get(dev, self.driver.states[dev]):
                continue
            for required in requirements:
                if not desired.get(required, self.driver.states[required]):
                    desired[required] = True
                    self.alarm("info", "互锁：%s 开启需 %s 联动，已强制开启" % (dev, required))

        # 执行器连续运行超时保护
        for dev, info in self.acts.items():
            mo = info.get("max_on_min", 0)
            if mo and desired.get(dev) and self.driver.runtime_min(dev) > mo:
                desired[dev] = False
                self.alarm("warn", "%s 连续运行超时（%d 分钟），已保护性关闭" % (info.get("name", dev), mo))

        # 应用并广播状态
        for dev in self.order:
            val = bool(desired.get(dev, self.driver.states[dev]))
            if val != self.driver.states[dev]:
                self.driver.set_state(dev, val)
                self.publish_state(dev)

        # 遥测
        self.mqtt.publish_json(self.t("env"), {
            "ts": iso_now(),
            "temp": sensors.get("temp"), "hum": sensors.get("hum"),
            "lux": sensors.get("lux"), "co2": sensors.get("co2"),
            "moist": sensors.get("moist"), "solar": sensors.get("solar"),
            "hour": sensors.get("hour"),
            "stale": stale, "safeMode": effective_safe,
        }, retain=True)

        # 心跳
        if self.tick_count % max(1, int(self.hb_interval / self.interval)) == 0:
            self.publish_heartbeat(stale)

        # 周期性补发一次设备状态（retained 兜底）
        if self.tick_count % 5 == 0:
            for dev in self.order:
                self.publish_state(dev)

    def publish_heartbeat(self, stale):
        self.mqtt.publish_json(self.t("edge/heartbeat"), {
            "ts": iso_now(),
            "uptimeS": int(time.time() - self.started),
            "mode": "safe" if self.safety_active() else "auto",
            "stale": stale,
            "overrides": len(self.manual_until),
            "pending": self.store.pending(),
            "delivered": self.store.delivered(),
        })

    def log(self, msg):
        print("[%s] %s" % (iso_now(), msg), flush=True)

    def stop(self):
        self.mqtt.stop()
        self.store.close()


def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--config", default=os.path.join(here, "config.yaml"))
    ap.add_argument("--site", default=None)
    ap.add_argument("--fault-stale", default=None, help="启动即注入某传感器离线（如 temp）")
    ap.add_argument("--stale-timeout", type=float, default=None)
    args = ap.parse_args()

    cfg_path = os.path.abspath(args.config)
    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    agent = Agent(cfg, os.path.dirname(cfg_path), args)
    agent.mqtt.start()
    agent.log("edge agent 启动: site=%s broker=%s:%s interval=%.1fs stale=%.0fs" % (
        agent.site, cfg["broker"]["host"], cfg["broker"]["port"], agent.interval, agent.stale_timeout))
    try:
        while True:
            agent.step()
            time.sleep(agent.interval)
    except KeyboardInterrupt:
        pass
    finally:
        agent.log("edge agent 退出")
        agent.stop()


if __name__ == "__main__":
    main()