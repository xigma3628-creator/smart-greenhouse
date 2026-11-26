"""P3 local acceptance: watchdog, import, backup, audit, roles and recovery."""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml
from websockets.sync.client import connect as ws_connect

from p2_check import Runner, WebhookSink, free_port, http, record, RESULTS, wait_http

ROOT = Path(__file__).resolve().parents[1]
ADMIN = "p3-admin-test-token"
GUEST = "p3-guest-test-token"


def request(base, path, method="GET", body=None, token=None, timeout=8, raw=None):
    data = raw if raw is not None else None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            payload = res.read()
            return res.status, json.loads(payload.decode("utf-8")) if payload else None
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            detail = json.loads(payload.decode("utf-8"))
        except ValueError:
            detail = {"raw": payload.decode("utf-8", "replace")}
        return exc.code, detail


def http(base, path, method="GET", body=None, timeout=8, token=None):
    status, value = request(base, path, method=method, body=body, timeout=timeout, token=token)
    if status != 200:
        raise RuntimeError("%s %s returned %s: %s" % (method, path, status, value))
    return value


class P3Runner(Runner):
    def prepare_configs(self):
        super().prepare_configs()
        with open(self.server_config, encoding="utf-8") as handle:
            config = yaml.safe_load(handle)
        config["auth"] = {"enabled": True, "tokens": {ADMIN: "admin", GUEST: "guest"}}
        config["thresholds"]["edge_timeout_s"] = 30
        with open(self.server_config, "w", encoding="utf-8") as handle:
            yaml.safe_dump(config, handle, allow_unicode=True)
        with open(self.edge_config, encoding="utf-8") as handle:
            edge = yaml.safe_load(handle)
        edge["rules"] = str(self.temp / "rules.json")
        shutil.copyfile(str(ROOT / "edge/rules/default_rules.json"), edge["rules"])
        with open(self.edge_config, "w", encoding="utf-8") as handle:
            yaml.safe_dump(edge, handle, allow_unicode=True)

    def start_server(self):
        env = {"P2_CONFIG": str(self.server_config), "WECOM_WEBHOOK": self.webhook_url}
        proc = self.start("server", [sys.executable, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", str(self.server_port)], env)
        wait_http_auth(self.base, timeout=30)
        return proc


def wait_http_auth(base, timeout=30):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            status, value = request(base, "/api/health", token=ADMIN, timeout=2)
            if status == 200 and value.get("db") == "ok":
                return value
        except Exception as exc:
            last = str(exc)
        time.sleep(0.2)
    raise RuntimeError("authenticated health timeout: %s" % last)


def wait_api(base, path, predicate, timeout=30):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            status, value = request(base, path, token=ADMIN, timeout=2)
            if status == 200 and predicate(value):
                return value
        except Exception as exc:
            last = str(exc)
        time.sleep(0.2)
    raise RuntimeError("wait_api %s timeout: %s" % (path, last))


class EdgeWatcher:
    def __init__(self, url):
        self.events = []
        self.error = None
        self.stopped = False
        self.thread = threading.Thread(target=self.run, args=(url,), daemon=True)
        self.thread.start()

    def run(self, url):
        try:
            with ws_connect(url, open_timeout=10) as socket:
                while not self.stopped:
                    try:
                        packet = json.loads(socket.recv(timeout=0.5))
                    except TimeoutError:
                        continue
                    if packet.get("type") == "edge":
                        self.events.append((time.monotonic(), packet["data"]))
        except Exception as exc:
            self.error = str(exc)

    def close(self):
        self.stopped = True
        self.thread.join(timeout=3)


def cli_backup(arguments):
    env = os.environ.copy()
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    proc = subprocess.run([sys.executable, "server/backup.py"] + arguments, cwd=str(ROOT), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", timeout=120)
    if proc.returncode:
        raise RuntimeError(proc.stdout)
    return json.loads(proc.stdout.strip().splitlines()[-1])


def run_auth_browser(base, evidence):
    electron = ROOT / "node_modules/electron/dist/electron.exe"
    helper = ROOT / "tools/p3_browser_check.cjs"
    env = os.environ.copy()
    env["ELECTRON_DISABLE_SECURITY_WARNINGS"] = "true"
    proc = subprocess.run([str(electron), str(helper), "--", base, str(evidence), ADMIN, GUEST], cwd=str(ROOT), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", timeout=120)
    (evidence / "browser-auth.log").write_text(proc.stdout, encoding="utf-8")
    result = None
    for line in proc.stdout.splitlines():
        if line.startswith("P3_BROWSER_RESULT "):
            result = json.loads(line[len("P3_BROWSER_RESULT "):])
    if proc.returncode or result is None:
        raise RuntimeError("browser auth check failed; see browser-auth.log")
    return result


def normalized_overview(value):
    value = json.loads(json.dumps(value))
    value.pop("alarms", None)
    value.pop("edge", None)
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", default=str(ROOT / "阶段包/证据-P3"))
    args = parser.parse_args()
    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    temp = None
    runner = None
    sink = None
    watcher = None
    summary = {}
    try:
        temp = tempfile.TemporaryDirectory(prefix="strawberry-p3-")
        sink = WebhookSink(evidence)
        broker_port = free_port()
        server_port = free_port()
        while server_port == broker_port:
            server_port = free_port()
        runner = P3Runner(temp.name, evidence, broker_port, server_port, sink.url)
        runner.start_broker()
        runner.start_agent()
        runner.start_server()
        base = runner.base
        wait_http_auth(base, timeout=35)
        wait_api(base, "/api/overview", lambda value: value.get("edge", {}).get("online") is True, timeout=15)

        watcher = EdgeWatcher(base.replace("http:", "ws:") + "/ws?token=" + ADMIN)
        time.sleep(0.5)
        if not watcher.events or watcher.error:
            raise RuntimeError("edge watcher failed to receive snapshot: events=%s error=%s" % (len(watcher.events), watcher.error))
        stopped_at = time.monotonic()
        runner.stop("agent")
        offline = wait_api(base, "/api/overview", lambda value: value.get("edge", {}).get("online") is False, timeout=40)
        offline_elapsed = time.monotonic() - stopped_at
        alarms = http(base, "/api/alarms?limit=500", token=ADMIN)
        alarm_elapsed = None
        end = stopped_at + 36
        while time.monotonic() < end and not any("边缘心跳离线" in row.get("msg", "") for row in alarms):
            time.sleep(0.05)
            alarms = http(base, "/api/alarms?limit=500", token=ADMIN)
        if any("边缘心跳离线" in row.get("msg", "") for row in alarms):
            alarm_elapsed = time.monotonic() - stopped_at
        end = time.monotonic() + 2
        while time.monotonic() < end and not any(event[1].get("online") is False for event in watcher.events):
            time.sleep(0.05)
        ws_offline = any(event[1].get("online") is False for event in watcher.events)
        alarm_offline = any("边缘心跳离线" in row.get("msg", "") for row in alarms)
        (evidence / "alarms-offline.json").write_text(json.dumps(alarms, ensure_ascii=False, indent=2), encoding="utf-8")
        record("A1 边缘心跳丢失告警 ≤35s", "PASS" if alarm_elapsed is not None and alarm_elapsed <= 35 and ws_offline and alarm_offline else "FAIL",
               "alarm_s=%s marker_s=%.2fs ws_offline=%s alarm=%s" % (alarm_elapsed, offline_elapsed, ws_offline, alarm_offline))
        summary["A1_offline_s"] = None if alarm_elapsed is None else round(alarm_elapsed, 3)
        runner.start_agent()
        recovery_event_index = len(watcher.events)
        recovered_at = time.monotonic()
        recovered = wait_api(base, "/api/overview", lambda value: value.get("edge", {}).get("online") is True, timeout=10)
        recovery_elapsed = time.monotonic() - recovered_at
        end = time.monotonic() + 6
        while time.monotonic() < end and not any(event[1].get("online") is True for event in watcher.events[recovery_event_index:]):
            time.sleep(0.05)
        ws_recovered = any(event[1].get("online") is True for event in watcher.events[recovery_event_index:])
        recovery_alarm = False
        recovery_alarm_elapsed = None
        end = time.monotonic() + 8
        while time.monotonic() < end:
            recovery_alarm = any("边缘心跳已恢复" in row.get("msg", "") for row in http(base, "/api/alarms?limit=500", token=ADMIN))
            if recovery_alarm:
                recovery_alarm_elapsed = time.monotonic() - recovered_at
                break
            time.sleep(0.1)
        record("A1b 心跳恢复自动清除离线标记", "PASS" if recovered["edge"]["online"] and recovery_alarm and ws_recovered else "FAIL",
               "%.2fs recovery_alarm=%s alarm_s=%s ws_recovered=%s" % (recovery_elapsed, recovery_alarm, recovery_alarm_elapsed, ws_recovered))
        watcher.close()
        watcher = None

        status, _ = request(base, "/api/overview", token=GUEST)
        guest_read = status == 200
        status, _ = request(base, "/api/cmd", "POST", {"device": "fans", "action": "off"}, GUEST)
        guest_write = status == 403
        status, _ = request(base, "/api/overview")
        missing = status == 401
        status, login_body = request(base, "/api/auth/login", "POST", {"token": ADMIN})
        login_ok = status == 200 and login_body.get("role") == "admin"
        wait_api(base, "/api/overview", lambda value: value.get("safeMode") is False, timeout=25)

        before = http(base, "/api/overview", token=ADMIN)["devices"]["fans"]["on"]
        status, ack = request(base, "/api/cmd", "POST", {"device": "fans", "action": "off" if before else "on"}, ADMIN)
        admin_ok = status == 200 and ack.get("ok") is True and ack.get("on") is (not before)
        if admin_ok:
            wait_api(base, "/api/overview", lambda value: value.get("devices", {}).get("fans", {}).get("on") is (not before), timeout=10)
        record("A5 简版权限与登录", "PASS" if all((guest_read, guest_write, missing, login_ok, admin_ok)) else "FAIL",
               "guest_read=%s guest_write=%s missing=%s login=%s admin=%s" % (guest_read, guest_write, missing, login_ok, admin_ok))

        status, document = request(base, "/api/config/export", token=ADMIN)
        original = json.loads(json.dumps(document))
        config_hash = hashlib.sha256(runner.server_config.read_bytes()).hexdigest()
        status, error = request(base, "/api/config/import", "POST", token=ADMIN, raw=b'{')
        bad_json = 400 <= status < 500
        invalid = json.loads(json.dumps(original))
        invalid["thresholds"]["temp_high"] = "not-a-number"
        status, _ = request(base, "/api/config/import", "POST", invalid, ADMIN)
        bad_schema = 400 <= status < 500
        unchanged = hashlib.sha256(runner.server_config.read_bytes()).hexdigest() == config_hash
        record("A2 非法配置拒绝且文件哈希不变", "PASS" if bad_json and bad_schema and unchanged else "FAIL",
               "bad_json=%s bad_schema=%s hash_unchanged=%s" % (bad_json, bad_schema, unchanged))
        changed = json.loads(json.dumps(original))
        changed["thresholds"]["temp_high"] = 35.5
        status, imported = request(base, "/api/config/import", "POST", changed, ADMIN)
        _, exported = request(base, "/api/config/export", token=ADMIN)
        reloaded = status == 200 and imported.get("reloaded") and exported["thresholds"]["temp_high"] == 35.5
        status, _ = request(base, "/api/config/import", "POST", original, ADMIN)
        record("A2b 合法配置落盘并 reload", "PASS" if reloaded and status == 200 else "FAIL", "temp_high=%s" % exported["thresholds"]["temp_high"])

        rules = http(base, "/api/rules", token=ADMIN)
        agent_log = runner.evidence / "agent.log"

        def reload_count():
            try:
                return agent_log.read_text(encoding="utf-8", errors="replace").count("规则已热加载")
            except OSError:
                return 0

        reload_before = reload_count()
        rules[0]["label"] = "P3审计测试-高温通风"
        status, _ = request(base, "/api/rules", "PUT", rules, ADMIN)
        reload_deadline = time.monotonic() + 8
        while time.monotonic() < reload_deadline and reload_count() < reload_before + 1:
            time.sleep(0.1)
        status, _ = request(base, "/api/rules", "PUT", original["rules"], ADMIN)
        reload_deadline = time.monotonic() + 8
        while time.monotonic() < reload_deadline and reload_count() < reload_before + 2:
            time.sleep(0.1)
        reload_ok = reload_count() >= reload_before + 2
        audit = http(base, "/api/audit?limit=100", token=ADMIN)
        actions = {row["action"] for row in audit}
        required = {"cmd", "rules.update", "config.export", "config.import", "auth.login"}
        admins = {row["who"] for row in audit if row["action"] in required}
        record("A4 控制/规则/配置/登录审计可查", "PASS" if required.issubset(actions) and admins == {"admin"} else "FAIL",
               "actions=%s who=%s" % (sorted(required & actions), sorted(admins)))
        record("A4b 规则热加载到达边缘", "PASS" if reload_ok else "FAIL",
               "reloads=%d" % (reload_count() - reload_before))

        runner.stop("agent")
        wait_api(base, "/api/overview", lambda value: value.get("edge", {}).get("online") is False, timeout=40)
        time.sleep(1)
        before_overview = normalized_overview(http(base, "/api/overview", token=ADMIN))
        backup = evidence / "p3-backup.zip"
        cli_backup(["--config", str(runner.server_config), "--rules", str(runner.temp / "rules.json"), "--db", str(runner.db_path),
                    "--edge-config", str(runner.edge_config), "export", "--output", str(backup)])
        runner.stop("server")
        removed = runner.temp / "removed-data"
        removed.mkdir()
        for path in (runner.db_path, Path(str(runner.db_path) + "-wal"), Path(str(runner.db_path) + "-shm"), runner.temp / "rules.json"):
            if path.exists():
                os.replace(str(path), str(removed / path.name))
        restore_started = time.monotonic()
        cli_backup(["--config", str(runner.server_config), "--rules", str(runner.temp / "rules.json"), "--db", str(runner.db_path),
                    "--edge-config", str(runner.edge_config), "import", str(backup)])
        runner.start_server()
        after_overview = normalized_overview(http(base, "/api/overview", token=ADMIN))
        restore_elapsed = time.monotonic() - restore_started
        same = before_overview == after_overview
        (evidence / "backup-overview-before.json").write_text(json.dumps(before_overview, ensure_ascii=False, indent=2), encoding="utf-8")
        (evidence / "backup-overview-after.json").write_text(json.dumps(after_overview, ensure_ascii=False, indent=2), encoding="utf-8")
        record("A3 备份→清空→恢复 ≤10 分钟", "PASS" if same and restore_elapsed <= 600 else "FAIL",
               "%.2fs overview_equal=%s backup_bytes=%d" % (restore_elapsed, same, backup.stat().st_size))
        summary["A3_restore_s"] = round(restore_elapsed, 3)
        runner.start_agent()

        recovery_evidence = evidence / "crash-recovery.json"
        proc = subprocess.run([sys.executable, "tools/p3_crash_recovery.py", "--output", str(recovery_evidence)], cwd=str(ROOT),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", timeout=180)
        (evidence / "crash-recovery.log").write_text(proc.stdout, encoding="utf-8")
        recovery = json.loads(recovery_evidence.read_text(encoding="utf-8")) if recovery_evidence.exists() else {}
        record("A6 kill -9 崩溃恢复", "PASS" if proc.returncode == 0 and recovery.get("status") == "PASS" and recovery.get("history", {}).get("passed") else "FAIL", proc.stdout[-500:])

        browser = run_auth_browser(base, evidence)
        browser_ok = (
            browser["prompt"]["visible"] and browser["adminState"]["connected"]
            and browser["adminState"]["edgeOnline"] and browser["adminState"]["tokenPanelHidden"]
            and browser["permissions"] == {"guestGet": 200, "guestPost": 403}
            and browser["guestControl"]["rejected"]
            and browser["demo"]["isLive"] is False and not browser["demo"]["tokenPanel"]
            and browser["demo"]["devices"] == 6 and not browser["errors"]
        )
        record("A9 live 令牌/guest/演示页浏览器回归", "PASS" if browser_ok else "FAIL", json.dumps(browser, ensure_ascii=False))
    except Exception as exc:
        record("P3 验收执行", "FAIL", "%s: %s" % (type(exc).__name__, exc))
        (evidence / "exception.txt").write_text(str(exc), encoding="utf-8")
    finally:
        if watcher:
            watcher.close()
        if runner:
            runner.close()
        if sink:
            sink.close()
        if temp:
            temp.cleanup()
    report = {"results": [{"code": code, "status": status, "detail": detail} for code, status, detail in RESULTS], "metrics": summary}
    (evidence / "p3-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(1 for _, status, _ in RESULTS if status == "PASS")
    failed = sum(1 for _, status, _ in RESULTS if status == "FAIL")
    print("----\n%d/%d PASS, %d FAIL" % (passed, passed + failed, failed), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
