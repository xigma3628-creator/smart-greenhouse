#!/usr/bin/env python3
"""P3 A6 崩溃恢复：kill -9 server/agent，重启并断言历史连续与安全态。

默认自动启动临时 aedes broker、server、agent（临时端口/数据库，auth.tokens={}）。
现场模式必须同时给出 --base --pid-server --pid-agent；脚本只杀指定 PID，重启由
systemd/其他 supervisor 的 Restart 策略负责。任何前置条件或断言失败均写 JSON
并以非零码退出，不把 SKIP 计作 PASS。
"""
import argparse
import ctypes
import json
import locale
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

ROOT = Path(__file__).resolve().parents[1]
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"


def utc_now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_port(port, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def http(base, path, method="GET", body=None, token=None, timeout=5):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": "p3-crash-recovery/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(base.rstrip("/") + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(4 * 1024 * 1024)
        return json.loads(raw.decode("utf-8")) if raw else None


def wait_http(base, path, predicate, timeout=40, token=None, interval=0.25):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            last = http(base, path, token=token, timeout=3)
            if predicate(last):
                return last
        except Exception as exc:
            last = "%s: %s" % (type(exc).__name__, exc)
        time.sleep(interval)
    raise RuntimeError("wait_http %s timeout; last=%s" % (path, last))


def health_ok(value):
    return isinstance(value, dict) and value.get("ok") is True and value.get("db") == "ok" and value.get("mqtt") == "up"


def parse_ts(value):
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def hard_kill(pid):
    """POSIX SIGKILL；Windows 强制 taskkill /F /PID（/T 包含子进程）。"""
    if pid <= 1 or pid == os.getpid():
        raise ValueError("unsafe PID %d" % pid)
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding=locale.getpreferredencoding(False), errors="replace", timeout=15,
        )
        if result.returncode != 0:
            raise RuntimeError("taskkill failed: " + result.stdout.strip())
        return result.stdout.strip()
    os.kill(pid, signal.SIGKILL)
    return "SIGKILL pid=%d" % pid


def pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) 在 Windows 上会对不存在的 PID 也返回成功，不能使用。
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            exit_code = ctypes.c_ulong()
            try:
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return True
                # 已终止进程在 Popen/其他句柄释放前仍可 OpenProcess，必须检查退出码。
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        error = kernel32.GetLastError()
        return error == 5  # ERROR_ACCESS_DENIED: 进程存在但无权查询
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def wait_pid_gone(pid, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


class Runner:
    def __init__(self, temp, broker_port, server_port, site):
        if yaml is None:
            raise RuntimeError("managed mode requires PyYAML (server/requirements.txt)")
        self.temp = Path(temp)
        self.broker_port = broker_port
        self.server_port = server_port
        self.site = site
        self.base = "http://127.0.0.1:%d" % server_port
        self.edge_config = self.temp / "edge.yaml"
        self.server_config = self.temp / "server.yaml"
        self.rules_path = self.temp / "rules.json"
        self.db_path = self.temp / "p3-crash.db"
        self.edge_db = self.temp / "edge_buffer.db"
        self.procs = {}
        self.logs = {}
        self.prepare_configs()

    def prepare_configs(self):
        with (ROOT / "edge/config.yaml").open("r", encoding="utf-8") as handle:
            edge = yaml.safe_load(handle) or {}
        edge["site"] = self.site
        edge["broker"] = {"host": "127.0.0.1", "port": self.broker_port, "username": "", "password": ""}
        edge["agent"]["publish_interval_s"] = 0.5
        edge["agent"]["heartbeat_s"] = 1
        edge["agent"]["stale_timeout_s"] = 2
        edge["agent"]["restart_safe_hold_s"] = 15
        edge["agent"]["db_path"] = str(self.edge_db)
        edge["rules"] = str(self.rules_path)
        edge["restart_safe_devices"] = ["pad", "fert"]
        with self.edge_config.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(edge, handle, allow_unicode=True, sort_keys=False)
        with (ROOT / "edge/rules/default_rules.json").open("r", encoding="utf-8") as handle:
            self.rules_path.write_text(handle.read(), encoding="utf-8")
        server = {
            "site": self.site,
            "broker": {"host": "127.0.0.1", "port": self.broker_port, "username": "", "password": ""},
            "db_path": str(self.db_path),
            "rules_path": str(self.rules_path),
            "wecom_webhook": "",
            "expected_devices": ["vents", "fans", "pad", "shade", "lights", "fert"],
            "thresholds": {"temp_high": 34, "hum_high": 96, "co2_high": 1050, "env_timeout_s": 30, "device_timeout_s": 900},
            "alarm_dedup_s": 600,
            "webhook_timeout_s": 5,
            "command_timeout_s": 5,
            "auth": {"tokens": {}},
        }
        with self.server_config.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(server, handle, allow_unicode=True, sort_keys=False)

    def start(self, name, command, extra_env=None, remove_env=()):
        log_path = self.temp / (name + ".log")
        handle = log_path.open("a", encoding="utf-8", errors="replace")
        self.logs[name] = handle
        env = os.environ.copy()
        for key in remove_env:
            env.pop(key, None)
        env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        if extra_env:
            env.update(extra_env)
        process = subprocess.Popen(command, cwd=str(ROOT), env=env, stdout=handle, stderr=subprocess.STDOUT)
        self.procs[name] = process
        return process

    def start_broker(self):
        process = self.start("broker", ["node", "tools/dev_broker.mjs"], {"MQTT_PORT": str(self.broker_port)})
        if not wait_port(self.broker_port):
            raise RuntimeError("temporary broker did not listen on %d" % self.broker_port)
        return process

    def start_agent(self):
        process = self.start("agent", [sys.executable, "edge/agent.py", "--config", str(self.edge_config)])
        time.sleep(0.7)
        if process.poll() is not None:
            raise RuntimeError("agent exited with %s; see %s" % (process.returncode, self.temp / "agent.log"))
        return process

    def start_server(self):
        env = {
            "P2_CONFIG": str(self.server_config),
            "P2_DB_PATH": str(self.db_path),
            "P2_RULES_PATH": str(self.rules_path),
        }
        process = self.start("server", [
            sys.executable, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1",
            "--port", str(self.server_port),
        ], env, remove_env=("ADMIN_TOKEN", "GUEST_TOKEN", "SITE", "MQTT_HOST", "MQTT_PORT", "MQTT_USERNAME", "MQTT_PASSWORD", "WECOM_WEBHOOK"))
        wait_http(self.base, "/api/health", health_ok, timeout=40)
        return process

    def stop(self, name):
        process = self.procs.pop(name, None)
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        handle = self.logs.pop(name, None)
        if handle:
            handle.close()

    def close(self):
        for name in list(self.procs):
            self.stop(name)

    def log_tails(self, lines=30):
        result = {}
        for name in ("broker", "server", "agent"):
            path = self.temp / (name + ".log")
            try:
                result[name] = path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
            except OSError:
                result[name] = []
        return result


def seed_history(db_path, site):
    """受管模式插入分钟历史夹具，避免为等待数分钟而延长演练。"""
    now = datetime.now()
    with sqlite3.connect(str(db_path), timeout=10) as connection:
        for seconds in range(240, -1, -30):
            stamp = (now - timedelta(seconds=seconds)).strftime(TS_FORMAT)
            connection.execute(
                "INSERT INTO telemetry(ts,temp,hum,lux,co2,moist,solar,hour,stale,safe_mode) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (stamp, 22.0, 70.0, 30.0, 560.0, 62.0, 0.2, 9.5, "[]", 0),
            )
    return {"site": site, "seeded": True, "window_s": 240, "interval_s": 30}


def get_history(base, token=None):
    value = http(base, "/api/history?points=temp&hours=1&step=1m", token=token, timeout=8)
    if not isinstance(value, dict) or not isinstance(value.get("x"), list):
        raise RuntimeError("invalid /api/history response")
    stamps = [parse_ts(item) for item in value["x"]]
    if any(item is None for item in stamps):
        raise RuntimeError("invalid timestamp in /api/history")
    values = value.get("series", {}).get("temp", [])
    if len(values) != len(stamps):
        raise RuntimeError("history series length mismatch")
    return list(zip(stamps, values))


def continuity(base, token, crash_at, restart_at, before):
    after = get_history(base, token)
    window_start = crash_at - timedelta(minutes=6)
    relevant = [(stamp, value) for stamp, value in after if window_start <= stamp <= datetime.now() + timedelta(seconds=2)]
    before_stamps = [stamp for stamp, _ in before if stamp <= crash_at]
    after_new = [stamp for stamp, _ in relevant if stamp >= restart_at.replace(second=0, microsecond=0)]
    gaps = [(b[0] - a[0]).total_seconds() for a, b in zip(relevant, relevant[1:])]
    max_gap = max(gaps) if gaps else None
    old_kept = len(before_stamps) >= 3 and all(stamp in {item[0] for item in relevant} for stamp in before_stamps[:-1])
    passed = len(before_stamps) >= 3 and len(after_new) >= 1 and max_gap is not None and max_gap <= 120 and old_kept
    detail = {
        "passed": passed,
        "before_points": len(before),
        "relevant_after_points": len(relevant),
        "new_after_points": len(after_new),
        "max_gap_s": max_gap,
        "allowed_gap_s": 120,
        "old_history_kept": old_kept,
        "window_start": window_start.strftime(TS_FORMAT),
        "window_end": datetime.now().strftime(TS_FORMAT),
    }
    return passed, detail


def force_devices_on(base, token):
    states = {}
    for device in ("pad", "fert"):
        ack = http(base, "/api/cmd", "POST", {"device": device, "action": "on"}, token=token, timeout=8)
        if not isinstance(ack, dict) or ack.get("ok") is not True or ack.get("on") is not True:
            raise RuntimeError("%s ON command failed: %s" % (device, ack))
        states[device] = ack
    overview = wait_http(base, "/api/overview", lambda value: all(
        isinstance(value, dict) and value.get("devices", {}).get(device, {}).get("on") is True
        for device in ("pad", "fert")
    ), timeout=15, token=token)
    return states, overview


def wait_recovered(base, token, old_env_ts, timeout=75):
    health = wait_http(base, "/api/health", health_ok, timeout=timeout, token=token)

    def fresh(value):
        if not isinstance(value, dict):
            return False
        stamp = value.get("envTs")
        if not stamp or stamp == old_env_ts:
            return False
        old = parse_ts(old_env_ts)
        new = parse_ts(stamp)
        return old is None or new is None or new > old

    overview = wait_http(base, "/api/overview", fresh, timeout=max(20, timeout), token=token)
    return health, overview


def safe_devices(base, token, timeout=25):
    def safe(value):
        return isinstance(value, dict) and all(
            value.get("devices", {}).get(device, {}).get("on") is False
            for device in ("pad", "fert")
        )

    overview = wait_http(base, "/api/overview", safe, timeout=timeout, token=token)
    return {device: overview.get("devices", {}).get(device) for device in ("pad", "fert")}


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(str(temporary), str(path))


def parse_args():
    parser = argparse.ArgumentParser(description="P3 A6：强杀 server/agent，重启并验证历史连续及 pad/fert OFF")
    parser.add_argument("--base", help="现场服务地址；与 --pid-server/--pid-agent 同时使用")
    parser.add_argument("--broker-port", type=int, default=1883, help="现场 broker 端口；受管模式默认自动选空闲端口")
    parser.add_argument("--pid-server", type=int, default=0, help="现场 uvicorn server PID")
    parser.add_argument("--pid-agent", type=int, default=0, help="现场 edge agent PID")
    parser.add_argument("--site", default="gh01", help="站点 ID（默认 gh01）")
    parser.add_argument("--token", default=os.environ.get("ADMIN_TOKEN"), help="现场控制所需 admin Bearer token")
    parser.add_argument("--restart-timeout", type=float, default=90.0, help="现场 supervisor 恢复超时秒数")
    parser.add_argument("--output", help="JSON 报告路径")
    args = parser.parse_args()
    onsite = bool(args.base or args.pid_server or args.pid_agent)
    if onsite and (not args.base or not args.pid_server or not args.pid_agent):
        parser.error("现场模式必须同时提供 --base --pid-server --pid-agent")
    if args.base:
        parsed = urllib.parse.urlsplit(args.base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            parser.error("--base must be an http(s) URL")
    if not 1 <= args.broker_port <= 65535:
        parser.error("--broker-port out of range")
    if args.pid_server < 0 or args.pid_agent < 0:
        parser.error("PID must be positive")
    if args.restart_timeout <= 0:
        parser.error("--restart-timeout must be > 0")
    args.managed = not onsite
    if not args.output:
        args.output = str(ROOT / "阶段包" / "证据-P3" / "crash-recovery.json")
    return args


def main():
    args = parse_args()
    output = Path(args.output).expanduser().resolve()
    report = {
        "schema": "p3-crash-recovery-v1",
        "started_at": utc_now(),
        "mode": "managed" if args.managed else "onsite",
        "site": args.site,
        "assertions": [],
        "notes": [
            "现场模式不拥有服务启动命令；强杀后由 systemd/supervisor 的 Restart 策略拉起。",
            "受管模式使用临时 broker/端口/data，server auth.tokens={}，不改 P2 配置。",
        ],
    }
    runner = None
    temporary = None
    base = args.base
    token = args.token
    broker_port = args.broker_port
    old_server_pid = args.pid_server
    old_agent_pid = args.pid_agent
    crash_at = None
    restart_at = None
    exit_code = 1

    def assertion(code, passed, detail):
        status = "PASS" if passed else "FAIL"
        report["assertions"].append({"code": code, "status": status, "detail": detail})
        print("%s %s | %s" % (status, code, json.dumps(detail, ensure_ascii=False)), flush=True)
        return passed

    try:
        if args.managed:
            temporary = tempfile.TemporaryDirectory(prefix="strawberry-p3-crash-")
            broker_port = free_port()
            server_port = free_port()
            while server_port == broker_port:
                server_port = free_port()
            runner = Runner(temporary.name, broker_port, server_port, args.site)
            base = runner.base
            runner.start_broker()
            runner.start_server()
            runner.start_agent()
            old_server_pid = runner.procs["server"].pid
            old_agent_pid = runner.procs["agent"].pid
            report["managed"] = {
                "broker_port": broker_port, "server_port": server_port,
                "auth_tokens": {}, "temporary_data": True,
            }
            report["history_seed"] = seed_history(runner.db_path, args.site)
            wait_http(base, "/api/overview", lambda value: isinstance(value, dict) and bool(value.get("envTs")), timeout=25)
            wait_http(base, "/api/overview", lambda value: value.get("safeMode") is False, timeout=25)
        else:
            report["managed"] = False
            wait_http(base, "/api/health", health_ok, timeout=20, token=token)
            if not wait_port(broker_port, timeout=5):
                raise RuntimeError("现场 broker 端口 %d 不可连接" % broker_port)
            if not pid_alive(old_server_pid) or not pid_alive(old_agent_pid):
                raise RuntimeError("现场 PID 不存在或无权访问")
            if old_server_pid == old_agent_pid:
                raise RuntimeError("server 与 agent PID 不得相同")

        report["base"] = base
        report["broker_port"] = broker_port
        report["pids_before"] = {"server": old_server_pid, "agent": old_agent_pid}
        before_overview = wait_http(base, "/api/overview", lambda value: isinstance(value, dict) and bool(value.get("envTs")), timeout=25, token=token)
        old_env_ts = before_overview.get("envTs")
        forced, on_overview = force_devices_on(base, token)
        report["devices_before"] = {device: on_overview.get("devices", {}).get(device) for device in ("pad", "fert")}
        report["force_on_ack"] = forced
        before = get_history(base, token)
        assertion("A6_precondition_devices_on", all(
            on_overview.get("devices", {}).get(device, {}).get("on") is True for device in ("pad", "fert")
        ), report["devices_before"])

        kill_results = {}
        for name, pid in (("server", old_server_pid), ("agent", old_agent_pid)):
            try:
                kill_results[name] = hard_kill(pid)
            except Exception as exc:
                kill_results[name] = "FAILED: %s" % exc
        crash_at = datetime.now()
        report["kill"] = kill_results
        report["crash_at"] = crash_at.strftime(TS_FORMAT)
        killed = all(not value.startswith("FAILED:") and wait_pid_gone(pid, 15)
                     for value, pid in ((kill_results["server"], old_server_pid), (kill_results["agent"], old_agent_pid)))
        assertion("A6_hard_kill", killed, {"results": kill_results, "pids_gone": killed})

        if args.managed:
            if runner.procs.get("server"):
                runner.procs["server"].wait(timeout=5)
            if runner.procs.get("agent"):
                runner.procs["agent"].wait(timeout=5)
            runner.stop("server")
            runner.stop("agent")
            new_agent = runner.start_agent()
            new_server = runner.start_server()
            report["pids_after"] = {"server": new_server.pid, "agent": new_agent.pid}
            restart_at = datetime.now()
            health, recovered = wait_recovered(base, token, old_env_ts, timeout=40)
            restarted = new_server.pid != old_server_pid and new_agent.pid != old_agent_pid
            assertion("A6_process_restart", restarted and health.get("mqtt") == "up", {
                "pids_before": {"server": old_server_pid, "agent": old_agent_pid},
                "pids_after": report["pids_after"], "health": health,
            })
        else:
            restart_at = datetime.now()
            report["pids_after"] = {"server": None, "agent": None, "note": "由现场 supervisor 管理，API 与新鲜遥测用于验证恢复"}
            health, recovered = wait_recovered(base, token, old_env_ts, timeout=args.restart_timeout)
            assertion("A6_supervisor_restart", health.get("mqtt") == "up", {
                "original_pids_gone": True, "health": health, "envTs": recovered.get("envTs"),
            })
        report["restart_at"] = restart_at.strftime(TS_FORMAT)
        report["recovered_overview"] = {"envTs": recovered.get("envTs"), "mqtt": recovered.get("mqtt")}
        if args.managed:
            assertion("A6_restart_safe_window", recovered.get("safeMode") is True, {
                "safeMode": recovered.get("safeMode"), "configured_hold_s": 15,
                "rules_enabled": any(rule.get("enabled", True) for rule in json.loads(runner.rules_path.read_text(encoding="utf-8"))),
            })
        assertion("A6_telemetry_resumed", parse_ts(recovered.get("envTs")) is not None and recovered.get("envTs") != old_env_ts, {
            "before": old_env_ts, "after": recovered.get("envTs"),
        })

        history_passed, history_detail = continuity(base, token, crash_at, restart_at, before)
        assertion("A6_history_continuity_le_120s", history_passed, history_detail)
        report["history"] = history_detail

        try:
            devices = safe_devices(base, token)
            report["devices_after"] = devices
            for device in ("pad", "fert"):
                assertion("A6_%s_off" % device, devices[device].get("on") is False, devices[device])
        except Exception as exc:
            for device in ("pad", "fert"):
                assertion("A6_%s_off" % device, False, str(exc))

        assertion("A6_broker_available", wait_port(broker_port, timeout=5) and health.get("mqtt") == "up", {
            "broker_port": broker_port, "health_mqtt": health.get("mqtt"),
        })
        exit_code = 0 if all(item["status"] == "PASS" for item in report["assertions"]) else 1
    except Exception as exc:
        assertion("A6_setup_or_execution", False, "%s: %s" % (type(exc).__name__, exc))
        if runner is not None:
            report["log_tails"] = runner.log_tails()
        exit_code = 1
    finally:
        if runner is not None:
            runner.close()
        if temporary is not None:
            temporary.cleanup()
        report["finished_at"] = utc_now()
        report["status"] = "PASS" if exit_code == 0 else "FAIL"
        report["exit_code"] = exit_code
        try:
            write_report(output, report)
            print("report=%s status=%s exit_code=%d" % (output, report["status"], exit_code), flush=True)
        except Exception as exc:
            print("failed to write report %s: %s" % (output, exc), file=sys.stderr, flush=True)
            exit_code = 2
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
