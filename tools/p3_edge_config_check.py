"""Exercise edge/config.yaml overrides without starting MQTT."""
import copy
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "edge"))
from agent import Agent, load_rules

RESULTS = []


def record(code, ok, detail=""):
    RESULTS.append((code, bool(ok), detail))
    print("%s %s%s" % ("PASS" if ok else "FAIL", code, (" | " + detail) if detail else ""), flush=True)


def main():
    source = yaml.safe_load((ROOT / "edge/config.yaml").read_text(encoding="utf-8"))
    rules_path = ROOT / "edge/rules/default_rules.json"
    before_hash = __import__("hashlib").sha256(rules_path.read_bytes()).hexdigest()
    rules = load_rules(str(rules_path), source.get("hysteresis"))
    by_id = {rule["id"]: rule for rule in rules}
    expected = source["hysteresis"]
    applied = all(
        all(all(rule["when"][index].get(key) == value for key, value in condition.items()) for index, condition in enumerate(expected[rule_id]))
        for rule_id, rule in by_id.items() if rule_id in expected
    )
    record("T2 滞回阈值从 edge/config.yaml 加载", applied and len(expected) == len(rules), "rules=%d" % len(rules))
    record("T2 规则 JSON 结构未被改写", before_hash == __import__("hashlib").sha256(rules_path.read_bytes()).hexdigest())

    with tempfile.TemporaryDirectory(prefix="p3-edge-config-") as temp:
        temp = Path(temp)
        cfg = copy.deepcopy(source)
        cfg["broker"]["port"] = 1
        cfg["agent"]["db_path"] = str(temp / "edge.db")
        cfg["agent"]["restart_safe_hold_s"] = 0
        test_rules = temp / "rules.json"
        shutil.copyfile(str(rules_path), str(test_rules))
        cfg["rules"] = str(test_rules)
        cfg["manual_takeover_s"] = 7
        cfg["hysteresis"]["temp_high"] = [{"point": "temp", "onAbove": -10, "offBelow": -11}]
        cfg["hysteresis"]["pad_on"] = [{"point": "temp", "onAbove": -10, "offBelow": -11}, {"point": "solar", "onAbove": -10, "offBelow": -11}]
        cfg["devices"]["actuators"]["fans"]["max_on_min"] = 0.001
        args = SimpleNamespace(site=None, fault_stale=None, stale_timeout=None)
        agent = Agent(cfg, str(temp), args)
        try:
            configured_window = abs(agent.manual_takeover_s - 7) < 1e-9
            agent.apply_command("fans", {"requestId": "p3-config-test", "action": "on"})
            remaining = agent.manual_until["fans"] - time.monotonic()
            record("T2 手动接管窗口可配", configured_window and 5.5 <= remaining <= 7.1, "remaining=%.3fs" % remaining)
            agent.driver.states["pad"] = False
            agent.driver.states["fans"] = False
            agent.manual_until.clear()
            agent.driver.tick(0)
            agent.step()
            interlock_ok = agent.driver.states["pad"] and agent.driver.states["fans"]
            record("T2 配置互锁表生效", interlock_ok and agent.interlocks == {"pad": ["fans"]}, "pad=%s fans=%s" % (agent.driver.states["pad"], agent.driver.states["fans"]))
            agent.driver.on_minutes["fans"] = 1
            agent.driver.states["pad"] = False
            agent.manual_until.clear()
            agent.step()
            record("T2 max_on_min 可配保护", not agent.driver.states["fans"], "fans=%s" % agent.driver.states["fans"])
            agent.driver.states["pad"] = True
            agent.driver.states["fert"] = True
            agent.driver.faults.add("temp")
            agent.manual_until["pad"] = time.monotonic() + 60
            agent.step()
            safe_ok = agent.safe_mode and not agent.driver.states["pad"] and not agent.driver.states["fert"]
            record("T2 手动接管不覆盖安全态", safe_ok, "safe=%s pad=%s fert=%s" % (agent.safe_mode, agent.driver.states["pad"], agent.driver.states["fert"]))
            restart = source.get("restart_safe_devices", [])
            record("T6 泵/滴灌列入重启安全复位", "pad" in restart and "fert" in restart, str(restart))
            agent.driver.faults.clear()
            agent.safe_mode = False
            agent.manual_until.clear()
            agent.driver.on_minutes["pad"] = 0
            agent.driver.on_minutes["fert"] = 0
            agent.driver.states["pad"] = True
            agent.driver.states["fert"] = True
            agent.engine.rules = [{
                "id": "restart-window-test", "when": [], "enabled": True,
                "priority": 99, "actions": {"pad": True, "fert": True},
            }]
            agent.restart_safe_until = time.monotonic() + 2
            agent.restart_hold_logged = False
            agent.step()
            blocked = agent.driver.states["pad"] is False and agent.driver.states["fert"] is False
            agent.restart_safe_until = time.monotonic() - 1
            agent.step()
            resumed = agent.driver.states["pad"] is True and agent.driver.states["fert"] is True
            record("T6 重启安全窗先挡规则再恢复", blocked and resumed,
                   "blocked=%s resumed=%s" % (blocked, resumed))
            changed_rules = json.loads(test_rules.read_text(encoding="utf-8"))
            changed_rules[0]["label"] = "P3 reload 测试"
            test_rules.write_text(json.dumps(changed_rules, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            agent.reload_rules()
            reloaded = any(rule.get("label") == "P3 reload 测试" for rule in agent.engine.rules)
            record("T2 规则 reload 真实加载", reloaded, "label=%s" % agent.engine.rules[0].get("label"))
        finally:
            agent.stop()
    failed = [item for item in RESULTS if not item[1]]
    print("----\n%d/%d PASS" % (len(RESULTS) - len(failed), len(RESULTS)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
