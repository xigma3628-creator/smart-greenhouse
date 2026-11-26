"""P1 端到端自检：遥测 / 指令回执 / 安全降级
用法：python tools/p1_check.py --site gh01 --host 127.0.0.1 --port 1883
退出码 0 = 全过
"""
import argparse
import json
import sys
import time
import uuid

import paho.mqtt.client as mqtt

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print("%s %s%s" % ("PASS" if ok else "FAIL", name, ("  | " + detail) if detail else ""), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="gh01")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=1883)
    args = ap.parse_args()
    prefix = "gh/%s/" % args.site

    msgs = []

    def on_message(client, userdata, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8"))
        except ValueError:
            data = {}
        msgs.append((time.monotonic(), msg.topic, data))

    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="p1-check")
    except (AttributeError, TypeError):
        client = mqtt.Client(client_id="p1-check")
    client.on_message = on_message
    client.connect(args.host, args.port, 30)
    client.loop_start()
    client.subscribe(prefix + "#", qos=0)

    def wait_for(pred, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for m in msgs:
                if pred(m):
                    return m
            time.sleep(0.1)
        return None

    # A1 遥测
    m = wait_for(lambda x: x[1] == prefix + "env", 8)
    if m:
        d = m[2]
        keys = ["temp", "hum", "lux", "co2", "moist", "solar", "hour"]
        missing = [k for k in keys if d.get(k) is None]
        record("A1 遥测字段完整", not missing, "missing=%s" % missing if missing else "temp=%s hum=%s" % (d.get("temp"), d.get("hum")))
    else:
        record("A1 遥测字段完整", False, "8s 内未收到 env")

    # A2 心跳
    msgs.clear()
    m = wait_for(lambda x: x[1] == prefix + "edge/heartbeat", 14)
    record("A2 心跳上报", bool(m), ("uptime=%ss" % m[2].get("uptimeS")) if m else "14s 内未收到心跳")

    # A3 指令回执
    req = uuid.uuid4().hex[:8]
    t0 = time.monotonic()
    client.publish(prefix + "dev/vents/cmd", json.dumps({"requestId": req, "action": "on", "ttlMs": 5000}))
    ack = wait_for(lambda x: x[1] == prefix + "dev/vents/ack" and x[2].get("requestId") == req, 5)
    dt = (time.monotonic() - t0) if ack else None
    ok = bool(ack and ack[2].get("ok") is True and ack[2].get("on") is True and dt <= 2.0)
    record("A3 指令回执 ≤2s", ok, ("%.2fs on=%s" % (dt, ack[2].get("on"))) if ack else "无回执")
    st = wait_for(lambda x: x[1] == prefix + "dev/vents/state" and x[2].get("on") is True, 12)
    record("A3b 状态广播 vents=on", bool(st))

    # A4 安全降级
    msgs.clear()
    client.publish(prefix + "edge/test", json.dumps({"fault": "stale", "point": "temp"}))
    t0 = time.monotonic()
    al = wait_for(lambda x: x[1] == prefix + "alarm" and "安全状态" in str(x[2].get("msg", "")), 18)
    dt = (time.monotonic() - t0) if al else None
    record("A4 数据过期安全降级 ≤15s", bool(al and dt <= 15.0), ("%.1fs | %s" % (dt, al[2].get("msg"))) if al else "未触发")
    sm = wait_for(lambda x: x[1] == prefix + "env" and x[2].get("safeMode") is True, 6)
    record("A4b 遥测标记 safeMode", bool(sm))
    fan_on = wait_for(lambda x: x[1] == prefix + "dev/fans/state" and x[2].get("on") is True, 12)
    record("A4c 安全状态执行（风机开）", bool(fan_on))

    # 恢复
    client.publish(prefix + "edge/test", json.dumps({"fault": "clear"}))
    rec = wait_for(lambda x: x[1] == prefix + "alarm" and "退出安全状态" in str(x[2].get("msg", "")), 12)
    record("A4d 故障清除后恢复", bool(rec))

    client.loop_stop()
    client.disconnect()

    fails = [r for r in RESULTS if not r[1]]
    print("----")
    print("%d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()