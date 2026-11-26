"""模拟驱动：环境模型与演示层一致（x120），执行器状态真实反馈到环境"""
import math
import random

DEVICES = ["vents", "fans", "pad", "shade", "lights", "fert"]


class SimDriver:
    def __init__(self, cfg):
        self.speed = float(cfg.get("speed", 120))
        self.sim_s = float(cfg.get("start_hour", 9.5)) * 3600.0
        self.temp = 21.5
        self.hum = 74.0
        self.co2 = 520.0
        self.moist = 62.0
        self.lux = 28.0
        self.solar = 0.0
        self.hour = self.sim_s / 3600.0
        self.states = {d: False for d in DEVICES}
        self.on_minutes = {d: 0.0 for d in DEVICES}
        self.faults = set()          # 故障注入：这些传感器读数置空

    def tick(self, dt_real):
        dt = dt_real * self.speed
        self.sim_s += dt
        day = int(self.sim_s // 86400)
        h = (self.sim_s % 86400) / 3600.0
        self.hour = h
        solar = max(0.0, math.sin((h - 6) / 12 * math.pi))
        cloud = 0.72 + 0.18 * math.sin(day * 0.7 + h * 0.35) + 0.08 * math.sin(h * 2.3)
        self.solar = solar
        a = self.states

        t_target = (15 + 17 * solar * cloud
                    - (3.8 if a["fans"] else 0) - (3.2 if a["pad"] else 0)
                    - (1.6 if a["vents"] else 0) - (2.2 if a["shade"] else 0))
        self.temp += (t_target - self.temp) * 0.055 + random.uniform(-0.05, 0.05)
        self.temp = min(38.0, max(8.0, self.temp))

        h_target = (90 - 26 * solar * cloud + (8 if a["pad"] else 0)
                    - (14 if a["fans"] else 0) - (6 if a["vents"] else 0))
        self.hum += (h_target - self.hum) * 0.075 + random.uniform(-0.2, 0.2)
        self.hum = min(99.0, max(42.0, self.hum))

        lux_t = 90 * solar * cloud * (0.45 if a["shade"] else 1.0) * 0.86
        self.lux += (lux_t - self.lux) * 0.3

        co2_t = 430 if a["vents"] else 520 - 90 * solar
        self.co2 += (co2_t - self.co2) * 0.05 + random.uniform(-2, 2)
        self.co2 = min(1200.0, max(380.0, self.co2))

        if a["fert"]:
            self.moist += (dt / 60.0) * 1.6
        else:
            self.moist -= (dt / 3600.0) * 1.1
        self.moist = min(96.0, max(18.0, self.moist))

        for d in DEVICES:
            if a[d]:
                self.on_minutes[d] += dt / 60.0
            else:
                self.on_minutes[d] = 0.0

    def read(self):
        """返回传感器字典；故障注入的传感器返回 None"""
        def val(name, v):
            return None if name in self.faults else v
        return {
            "temp": val("temp", round(self.temp, 1)),
            "hum": val("hum", round(self.hum)),
            "lux": val("lux", round(self.lux, 1)),
            "co2": val("co2", round(self.co2)),
            "moist": val("moist", round(self.moist)),
            "solar": round(self.solar, 3),
            "hour": round(self.hour, 2),
        }

    def set_state(self, dev, on):
        if dev not in self.states:
            return False
        on = bool(on)
        if self.states[dev] != on:
            self.states[dev] = on
            self.on_minutes[dev] = 0.0
        return True

    def runtime_min(self, dev):
        return self.on_minutes.get(dev, 0.0)