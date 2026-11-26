"""P2 端到端验收：默认启动临时 broker/agent/server，也可用 --base 检查已运行服务。"""
import argparse
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import paho.mqtt.client as mqtt
import yaml
from websockets.sync.client import connect as ws_connect

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

ROOT = Path(__file__).resolve().parents[1]
RESULTS = []


def record(code, status, detail=""):
    RESULTS.append((code, status, detail))
    print("%s %s%s" % (status, code, ("  | " + detail) if detail else ""), flush=True)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_port(port, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def http(base, path, method="GET", body=None, timeout=8):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as res:
        raw = res.read()
        return json.loads(raw.decode("utf-8")) if raw else None


def wait_http(base, path, predicate, timeout=30):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            last = http(base, path, timeout=2)
            if predicate(last):
                return last
        except Exception as exc:
            last = str(exc)
        time.sleep(0.2)
    raise RuntimeError("wait_http %s timeout: %s" % (path, last))


class Probe:
    def __init__(self, host, port, site):
        self.site = site
        self.latest = {}
        self.messages = []
        self.lock = threading.Lock()
        try:
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="p2-check-" + uuid.uuid4().hex[:8])
        except (AttributeError, TypeError):
            self.client = mqtt.Client(client_id="p2-check-" + uuid.uuid4().hex[:8])
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message
        self.client.connect(host, port, 30)
        self.client.loop_start()
        self.client.subscribe("gh/%s/#" % site, qos=0)

    def on_connect(self, client, userdata, flags, reason_code, *args):
        client.subscribe("gh/%s/#" % self.site, qos=0)

    def on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8"))
        except ValueError:
            return
        with self.lock:
            self.latest[msg.topic] = data
            self.messages.append((time.monotonic(), msg.topic, data))

    def publish(self, topic, data):
        self.client.publish(topic, json.dumps(data, ensure_ascii=False), qos=0)

    def get(self, topic):
        with self.lock:
            return dict(self.latest.get(topic) or {})

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


class WebhookSink:
    def __init__(self, evidence):
        self.events = []
        self.lock = threading.Lock()
        self.evidence = evidence
        sink = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", "replace")
                try:
                    data = json.loads(raw)
                except ValueError:
                    data = {"raw": raw}
                event = {"at": time.time(), "data": data}
                with sink.lock:
                    sink.events.append(event)
                    with open(sink.evidence / "wecom-webhook.jsonl", "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
                body = b'{"errcode":0}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d/webhook" % self.server.server_port

    def wait(self, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self.lock:
                if self.events:
                    return self.events[0]
            time.sleep(0.1)
        return None

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Runner:
    def __init__(self, temp, evidence, broker_port, server_port, webhook_url):
        self.temp = Path(temp)
        self.evidence = evidence
        self.broker_port = broker_port
        self.server_port = server_port
        self.webhook_url = webhook_url
        self.procs = {}
        self.logs = {}
        self.edge_config = self.temp / "edge.yaml"
        self.server_config = self.temp / "server.yaml"
        self.db_path = self.temp / "p2.db"
        self.base = "http://127.0.0.1:%d" % server_port
        self.prepare_configs()

    def prepare_configs(self):
        with open(ROOT / "edge/config.yaml", encoding="utf-8") as fh:
            edge = yaml.safe_load(fh)
        edge["broker"]["port"] = self.broker_port
        edge["agent"]["publish_interval_s"] = 0.5
        edge["agent"]["heartbeat_s"] = 1
        edge["agent"]["stale_timeout_s"] = 2
        edge["agent"]["db_path"] = str(self.temp / "edge_buffer.db")
        edge["rules"] = str(ROOT / "edge/rules/default_rules.json")
        with open(self.edge_config, "w", encoding="utf-8") as fh:
            yaml.safe_dump(edge, fh, allow_unicode=True)
        server = {
            "site": "gh01",
            "broker": {"host": "127.0.0.1", "port": self.broker_port, "username": "", "password": ""},
            "db_path": str(self.db_path),
            "rules_path": str(self.temp / "rules.json"),
            "wecom_webhook": self.webhook_url,
            "thresholds": {"temp_high": 34, "hum_high": 96, "co2_high": 1050, "env_timeout_s": 30, "device_timeout_s": 900},
            "alarm_dedup_s": 600,
            "webhook_timeout_s": 5,
            "command_timeout_s": 5,
        }
        with open(self.server_config, "w", encoding="utf-8") as fh:
            yaml.safe_dump(server, fh, allow_unicode=True)

    def start(self, name, command, env=None):
        log_path = self.evidence / (name + ".log")
        fh = open(log_path, "a", encoding="utf-8", errors="replace")
        self.logs[name] = fh
        merged = os.environ.copy()
        merged.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        if env:
            merged.update(env)
        proc = subprocess.Popen(command, cwd=str(ROOT), env=merged, stdout=fh, stderr=subprocess.STDOUT)
        self.procs[name] = proc
        return proc

    def start_broker(self):
        env = os.environ.copy()
        env["MQTT_PORT"] = str(self.broker_port)
        proc = self.start("broker", ["node", "tools/dev_broker.mjs"], env)
        if not wait_port(self.broker_port):
            raise RuntimeError("broker 未启动")
        return proc

    def start_agent(self):
        proc = self.start("agent", [sys.executable, "edge/agent.py", "--config", str(self.edge_config)])
        time.sleep(1)
        if proc.poll() is not None:
            raise RuntimeError("agent 启动失败")
        return proc

    def start_server(self):
        env = {"P2_CONFIG": str(self.server_config), "WECOM_WEBHOOK": self.webhook_url}
        proc = self.start("server", [sys.executable, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", str(self.server_port)], env)
        wait_http(self.base, "/api/health", lambda x: x.get("db") == "ok", timeout=30)
        return proc

    def stop(self, name):
        proc = self.procs.pop(name, None)
        if not proc:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        fh = self.logs.pop(name, None)
        if fh:
            fh.close()

    def close(self):
        for name in list(self.procs):
            self.stop(name)


def seed_history(probe):
    now = datetime.now()
    for i in range(12, 0, -1):
        ts = (now - timedelta(minutes=i * 10)).strftime("%Y-%m-%dT%H:%M:%S")
        probe.publish("gh/gh01/env", {
            "ts": ts, "temp": round(20 + i * 0.1, 1), "hum": 70 + i, "lux": 30 + i,
            "co2": 550 + i, "moist": 60, "solar": 0.2, "hour": 9.5, "stale": [], "safeMode": False,
        })
    time.sleep(1.5)


def db_counts(path):
    with sqlite3.connect(str(path)) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        duplicates = conn.execute("SELECT name, COUNT(*) FROM sqlite_master WHERE type='table' GROUP BY name HAVING COUNT(*) > 1").fetchall()
        counts = {}
        for table in ("telemetry", "device_state", "alarms", "daily", "audit"):
            try:
                counts[table] = conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
            except sqlite3.OperationalError:
                counts[table] = -1
    return tables, duplicates, counts


def run_browser(base, evidence):
    electron = ROOT / "node_modules/electron/dist/electron.exe"
    helper = ROOT / "tools/p2_browser_check.cjs"
    if not electron.exists() or not helper.exists():
        return None, "Electron 或浏览器验收脚本缺失"
    env = os.environ.copy()
    env["ELECTRON_DISABLE_SECURITY_WARNINGS"] = "true"
    last_error = ""
    for attempt in range(2):
        log_path = evidence / "browser-check.log"
        with log_path.open("w", encoding="utf-8", errors="replace") as log:
            proc = subprocess.Popen([str(electron), str(helper), "--", base, str(evidence)], cwd=str(ROOT), env=env,
                                    stdout=log, stderr=subprocess.STDOUT)
            try:
                returncode = proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                else:
                    proc.kill()
                proc.wait(timeout=10)
                returncode = None
                last_error = "Electron 验收超时"
        output = log_path.read_text(encoding="utf-8", errors="replace")
        result = None
        for line in output.splitlines():
            if line.startswith("P2_BROWSER_RESULT "):
                result = json.loads(line[len("P2_BROWSER_RESULT "):])
        if result is not None:
            if returncode == 0:
                return result, ""
            return None, "Electron 浏览器脚本退出码 %s" % returncode
        if not last_error:
            last_error = "Electron 验收失败，见 browser-check.log"
    return None, last_error


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", help="检查已运行服务；缺省时自动启动临时 broker/agent/server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--site", default="gh01")
    ap.add_argument("--evidence", default=str(ROOT / "阶段包/证据-P2"))
    args = ap.parse_args()
    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    managed = args.base is None
    base = args.base or ""
    runner = None
    sink = None
    probe = None
    temp = None
    try:
        if managed:
            temp = tempfile.TemporaryDirectory(prefix="strawberry-p2-")
            sink = WebhookSink(evidence)
            broker_port = free_port()
            server_port = free_port()
            while server_port == broker_port:
                server_port = free_port()
            runner = Runner(temp.name, evidence, broker_port, server_port, sink.url)
            base = runner.base
            runner.start_broker()
            runner.start_agent()
            runner.start_server()
        wait_http(base, "/api/health", lambda x: x.get("mqtt") == "up" and x.get("db") == "ok", timeout=35)
        probe_port = runner.broker_port if managed else args.port
        probe = Probe(args.host, probe_port, args.site)
        if managed:
            seed_history(probe)
        overview = wait_http(base, "/api/overview", lambda x: bool(x.get("env")), timeout=20)

        matched = False
        detail = ""
        for _ in range(30):
            overview = http(base, "/api/overview")
            env = probe.get("gh/%s/env" % args.site)
            if env and all(abs(float(env.get(k) or 0) - float(overview["env"].get(k) or 0)) <= 1 for k in ("temp", "hum", "lux", "co2", "moist")):
                matched = True
                detail = "temp=%s hum=%s ts=%s" % (env.get("temp"), env.get("hum"), env.get("ts"))
                break
            time.sleep(0.2)
        record("A1 live KPI 与 MQTT env 一致（±1）", "PASS" if matched else "FAIL", detail or "API 与 MQTT 最新值未对齐")

        history = http(base, "/api/history?points=temp,hum,lux&hours=24&step=5m")
        history_ok = len(history.get("x", [])) >= 2 and all(len(history.get("series", {}).get(p, [])) == len(history["x"]) for p in ("temp", "hum", "lux"))
        record("A2 历史曲线来自后端 SQL 聚合", "PASS" if history_ok else "FAIL", "points=%d" % len(history.get("x", [])))

        wait_http(base, "/api/overview", lambda x: x.get("safeMode") is False, timeout=25)
        before = http(base, "/api/overview")["devices"].get("fans", {}).get("on", False)
        started = time.monotonic()
        try:
            ack = http(base, "/api/cmd", "POST", {"device": "fans", "action": "off" if before else "on"}, timeout=8)
            elapsed = time.monotonic() - started
            cmd_ok = ack.get("ok") is True and ack.get("on") is (not before) and elapsed <= 2
            record("A4 页面控制后端闭环（API）", "PASS" if cmd_ok else "FAIL", "%.2fs on=%s requestId=%s" % (elapsed, ack.get("on"), ack.get("requestId")))
        except Exception as exc:
            record("A4 页面控制后端闭环（API）", "FAIL", str(exc))

        if managed:
            started = time.monotonic()
            probe.publish("gh/%s/edge/test" % args.site, {"fault": "stale", "point": "temp"})
            event = sink.wait(60)
            elapsed = time.monotonic() - started
            if event:
                text = json.dumps(event["data"], ensure_ascii=False)
                record("A5 webhook 告警适配（本地接收器）", "PASS" if elapsed <= 60 else "FAIL", "%.2fs | %s" % (elapsed, text[:180]))
            else:
                record("A5 企业微信 webhook 告警", "FAIL", "60s 内本地 webhook 未收到消息")
            probe.publish("gh/%s/edge/test" % args.site, {"fault": "clear"})
            wait_http(base, "/api/overview", lambda x: x.get("env", {}).get("temp") is not None, timeout=15)
        else:
            probe.publish("gh/%s/edge/test" % args.site, {"fault": "stale", "point": "temp"})
            wait_http(base, "/api/alarms?limit=20", lambda rows: any("故障注入" in r.get("msg", "") for r in rows), timeout=15)
            probe.publish("gh/%s/edge/test" % args.site, {"fault": "clear"})
            record("A5 webhook 告警适配（外部服务）", "SKIP", "外部服务模式不控制 webhook；已确认告警入库")

        if managed:
            current = http(base, "/api/overview")
            if current.get("devices", {}).get("lights", {}).get("on"):
                http(base, "/api/cmd", "POST", {"device": "lights", "action": "off"}, timeout=8)
                wait_http(base, "/api/overview", lambda x: x.get("devices", {}).get("lights", {}).get("on") is False, timeout=8)
            runner.stop("agent")
            time.sleep(0.5)
            report_before = http(base, "/api/report/daily?days=7")
            history_before = http(base, "/api/history?points=temp,hum,lux&hours=24&step=5m")
            tables_before, duplicates_before, counts_before = db_counts(runner.db_path)
            runner.stop("server")
            runner.start_server()
            history_after = http(base, "/api/history?points=temp,hum,lux&hours=24&step=5m")
            report_after = http(base, "/api/report/daily?days=7")
            tables_after, duplicates_after, counts_after = db_counts(runner.db_path)
            after_index = {stamp: i for i, stamp in enumerate(history_after.get("x", []))}
            history_kept = len(history_before.get("x", [])) >= 2 and all(
                stamp in after_index
                and all(
                    history_before["series"][point][i]
                    == history_after["series"][point][after_index[stamp]]
                    for point in ("temp", "hum", "lux")
                )
                for i, stamp in enumerate(history_before["x"][:-1])
            )
            today = time.strftime("%Y-%m-%d")
            past_before = [r for r in report_before if str(r.get("date")) != today]
            past_after = [r for r in report_after if str(r.get("date")) != today]
            dates_same = [r.get("date") for r in report_before] == [r.get("date") for r in report_after]
            report_past_equal = past_before == past_after
            persisted = history_kept and report_past_equal and dates_same and counts_after["telemetry"] >= counts_before["telemetry"] > 0
            no_duplicate = not duplicates_before and not duplicates_after and set(("telemetry", "device_state", "alarms", "daily", "audit")).issubset(tables_after)
            record("A6 重启后历史与日报持久", "PASS" if persisted else "FAIL", "telemetry %d→%d, daily=%d, past_equal=%s, dates_same=%s, history_kept=%s" % (counts_before["telemetry"], counts_after["telemetry"], counts_after["daily"], report_past_equal, dates_same, history_kept))
            record("A6b 重复启动不重复建表", "PASS" if no_duplicate else "FAIL", "tables=%s" % ",".join(tables_after))
            runner.start_agent()
        else:
            record("A6 重启后历史与日报持久", "SKIP", "外部服务模式不重启进程")
            record("A6b 重复启动不重复建表", "SKIP", "外部服务模式不重启进程")

        if managed:
            runner.stop("broker")
            down = False
            end = time.monotonic() + 30
            while time.monotonic() < end:
                try:
                    if http(base, "/api/health", timeout=2).get("mqtt") == "down":
                        down = True
                        break
                except Exception:
                    pass
                time.sleep(0.3)
            runner.start_broker()
            up = wait_http(base, "/api/health", lambda x: x.get("mqtt") == "up" and x.get("db") == "ok", timeout=30)
            record("A8 MQTT 健康状态中断/恢复", "PASS" if down and up.get("mqtt") == "up" else "FAIL", "down=%s recovered=%s" % (down, up.get("mqtt")))
        else:
            health = http(base, "/api/health")
            record("A8 MQTT 健康状态中断/恢复", "PASS" if health.get("mqtt") == "up" and health.get("db") == "ok" else "FAIL", "当前 mqtt=%s；中断/恢复需受管模式")
            record("A8b broker 拔插恢复", "SKIP", "外部服务模式不中断共享 broker")

        browser, browser_err = run_browser(base, evidence)
        if browser:
            live = browser["live"]
            kpi_ok = live.get("connected") and all(abs(float(live["kpi"][k]) - float(live["env"][k])) <= (5 if k == "co2" else 0.6) for k in ("temp", "hum", "lux", "co2", "moist"))
            record("A1b 浏览器 live KPI 实际渲染", "PASS" if kpi_ok else "FAIL", "status=%s temp=%s" % (live.get("status"), live["kpi"].get("temp")))
            reconnect_ok = browser["reconnectMs"] <= 20000 and browser["afterReconnect"] >= 2 and browser.get("afterEnvTs") != browser.get("beforeEnvTs")
            record("A2b 浏览器 WS 自动重连并补齐", "PASS" if reconnect_ok else "FAIL", "%.2fs points %d→%d, envTs %s→%s" % (browser["reconnectMs"] / 1000, live["historyPoints"], browser["afterReconnect"], browser.get("beforeEnvTs"), browser.get("afterEnvTs")))
            record("A3 日报页面与 API 逐行一致", "PASS" if browser["report"].get("match") else "FAIL", "rows=%d" % len(browser["report"].get("rows", [])))
            control = browser["control"]
            control_ok = control.get("after") != control.get("before") and control.get("ms", 99999) <= 2000 and not control.get("pending")
            record("A4b 浏览器点击风机到 ack 状态一致", "PASS" if control_ok else "FAIL", "%.2fs %s→%s" % (control.get("ms", 0) / 1000, control.get("before"), control.get("after")))
            demo = browser["demo"]
            demo_ok = not demo.get("isLive") and demo.get("toggled") and demo.get("reportRows") == 7 and demo.get("seriesPoints", 0) > 0 and demo.get("scene")
            record("A7 演示模式回归（3D/控制/报表）", "PASS" if demo_ok and not browser.get("errors") else "FAIL", json.dumps(demo, ensure_ascii=False))
        else:
            for code in ("A1b 浏览器 live KPI 实际渲染", "A2b 浏览器 WS 自动重连并补齐", "A3 日报页面与 API 逐行一致", "A4b 浏览器点击风机到 ack 状态一致", "A7 演示模式回归（3D/控制/报表）"):
                record(code, "FAIL", browser_err)
    finally:
        if probe:
            probe.close()
        if runner:
            runner.close()
        if sink:
            sink.close()
        if temp:
            temp.cleanup()

    passed = sum(1 for _, status, _ in RESULTS if status == "PASS")
    failed = sum(1 for _, status, _ in RESULTS if status == "FAIL")
    skipped = sum(1 for _, status, _ in RESULTS if status == "SKIP")
    print("----")
    print("%d/%d PASS, %d SKIP" % (passed, passed + failed, skipped), flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
