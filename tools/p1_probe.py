"""P1 联调小工具：订阅观察 / 发布指令
示例：
  python tools/p1_probe.py --seconds 15
  python tools/p1_probe.py --publish "gh/gh01/dev/fert/cmd" --json '{"action":"on","requestId":"t7"}' --seconds 20 --grep 超时
"""
import argparse
import json
import sys
import time

import paho.mqtt.client as mqtt

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="gh01")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--publish", default=None)
    ap.add_argument("--json", default=None)
    ap.add_argument("--grep", default=None)
    args = ap.parse_args()

    seen = []

    def on_message(c, u, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8"))
        except ValueError:
            data = {}
        text = json.dumps(data, ensure_ascii=False)
        seen.append((msg.topic, text))
        if args.grep and args.grep in text:
            print("HIT %s %s" % (msg.topic, text), flush=True)

    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="p1-probe")
    except (AttributeError, TypeError):
        client = mqtt.Client(client_id="p1-probe")
    client.on_message = on_message
    client.connect(args.host, args.port, 30)
    client.loop_start()
    client.subscribe("gh/%s/#" % args.site, qos=0)
    time.sleep(1)

    if args.publish:
        client.publish(args.publish, args.json or "{}")
        print("PUB %s %s" % (args.publish, args.json or "{}"), flush=True)

    time.sleep(args.seconds)
    client.loop_stop()
    client.disconnect()

    print("---- last messages ----")
    for topic, text in seen[-14:]:
        print("%-38s %s" % (topic, text[:160]))


if __name__ == "__main__":
    main()