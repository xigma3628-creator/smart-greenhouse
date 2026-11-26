"""规则引擎：条件滞回 + 优先级仲裁 + 灌溉计时（与前端 rules 同构）"""


class RulesEngine:
    def __init__(self, rules):
        self.rules = sorted(rules, key=lambda r: r.get("priority", 0))
        self.cond_state = {}
        self.fert_until = None

    def evaluate(self, sensors, now_s):
        """返回 (desired: dev->bool, events: list[str])"""
        desired = {}          # dev -> (value, priority)
        events = []

        for r in self.rules:
            if not r.get("enabled", True):
                continue
            active = True
            for i, c in enumerate(r.get("when", [])):
                v = sensors.get(c.get("point"))
                if v is None:
                    active = None
                    break
                key = (r["id"], i)
                st = self.cond_state.get(key, False)
                if "onAbove" in c:
                    st2 = (v > c["offBelow"]) if st else (v > c["onAbove"])
                else:
                    st2 = (v < c["offAbove"]) if st else (v < c["onBelow"])
                self.cond_state[key] = st2
                if not st2:
                    active = False
                    break
            if not active:
                continue

            pri = r.get("priority", 0)
            for dev, val in r.get("actions", {}).items():
                if dev == "fertMin":
                    continue
                if dev not in desired or pri >= desired[dev][1]:
                    desired[dev] = (bool(val), pri)

            fert_min = r.get("actions", {}).get("fertMin")
            if fert_min and self.fert_until is None:
                self.fert_until = now_s + fert_min * 60.0
                events.append("自动滴灌启动（%d 分钟）" % fert_min)

        if self.fert_until is not None:
            if now_s < self.fert_until:
                desired["fert"] = (True, 99)
            else:
                self.fert_until = None

        return {d: v[0] for d, v in desired.items()}, events