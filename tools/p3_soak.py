#!/usr/bin/env python3
"""P3 长稳采样：真实等待指定时长，HTTP 轮询与 WS 自动重连，安全落盘 JSON/JSONL。

HTTP、JSON、内存采样和 WS 降级客户端均只使用标准库。安装 websockets 时优先
使用其同步客户端；未安装时使用本文件的 RFC 6455 最小客户端。psutil 仅用于
本机 server RSS，缺失时记录 null，绝不把未知值伪造为 0。
"""
import argparse
import base64
import ctypes
import json
import math
import os
import select
import signal
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

try:
    from websockets.sync.client import connect as package_ws_connect
except ImportError:
    # 旧版 websockets 顶层 connect 是协程 API；直接降级到标准库客户端。
    package_ws_connect = None

ROOT = Path(__file__).resolve().parents[1]


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_memory():
    """返回 (total_mb, used_mb, available_mb, percent, source)。"""
    if os.name == "nt":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            total = status.ullTotalPhys / 1048576.0
            available = status.ullAvailPhys / 1048576.0
            return total, total - available, available, status.dwMemoryLoad, "GlobalMemoryStatusEx"
        return None, None, None, None, "GlobalMemoryStatusEx unavailable"
    try:
        values = {}
        with open("/proc/meminfo", "r", encoding="ascii") as handle:
            for line in handle:
                key, raw = line.split(":", 1)
                values[key] = float(raw.strip().split()[0]) / 1024.0
        total = values.get("MemTotal")
        available = values.get("MemAvailable")
        if available is None:
            available = sum(values.get(key, 0.0) for key in ("MemFree", "Buffers", "Cached"))
        if not total:
            return None, None, None, None, "/proc/meminfo unavailable"
        return total, total - available, available, (total - available) * 100.0 / total, "/proc/meminfo"
    except (OSError, ValueError, StopIteration):
        return None, None, None, None, "memory API unavailable"


def server_rss(base, explicit_pid, known_pids=None):
    """只测量本机进程；远程 server 或无法识别 PID 时返回 None。"""
    host = urllib.parse.urlsplit(base).hostname
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None, "remote server; RSS is not locally measurable", []
    try:
        import psutil
    except ImportError:
        return None, "psutil not installed; use Task Manager or install psutil", []

    port = urllib.parse.urlsplit(base).port or 8080
    try:
        if explicit_pid:
            process = psutil.Process(explicit_pid)
            return process.memory_info().rss / 1048576.0, "psutil pid=%d" % explicit_pid, [explicit_pid]
        if known_pids:
            processes = [psutil.Process(pid) for pid in known_pids]
            rss = sum(process.memory_info().rss for process in processes) / 1048576.0
            pids = ",".join(str(process.pid) for process in processes)
            return rss, "psutil pid(s)=" + pids, [process.pid for process in processes]
        matches = []
        for process in psutil.process_iter(["pid", "cmdline"]):
            try:
                cmd = process.info.get("cmdline") or []
                if not any("server.app:app" in str(part) for part in cmd):
                    continue
                selected_port = 8080
                if "--port" in cmd:
                    index = cmd.index("--port")
                    if index + 1 < len(cmd):
                        selected_port = int(cmd[index + 1])
                if selected_port == port:
                    matches.append(process)
            except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, TypeError):
                continue
        if not matches:
            return None, "no matching local uvicorn server.app:app process; use Task Manager or --server-pid", []
        rss = sum(process.memory_info().rss for process in matches) / 1048576.0
        pids = ",".join(str(process.pid) for process in matches)
        return rss, "psutil pid(s)=" + pids, [process.pid for process in matches]
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, TypeError) as exc:
        return None, "psutil: %s" % exc, []


class RawWebSocket:
    """标准库 RFC 6455 客户端：握手、掩码、ping/pong、分片与关闭。"""

    def __init__(self, url, token=None):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
            raise ValueError("invalid WebSocket URL")
        self.sock = None
        self.buffer = bytearray()
        self.fragments = bytearray()
        self.fragment_opcode = None
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        self.sock = socket.create_connection((parsed.hostname, port), timeout=10)
        if parsed.scheme == "wss":
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=parsed.hostname)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        host = parsed.hostname
        if ":" in host:
            host = "[" + host + "]"
        if parsed.port:
            host += ":%d" % port
        headers = [
            "GET %s HTTP/1.1" % target,
            "Host: %s" % host,
            "Upgrade: websocket",
            "Connection: Upgrade",
            "Sec-WebSocket-Key: %s" % key,
            "Sec-WebSocket-Version: 13",
        ]
        if token:
            headers.append("Authorization: Bearer " + token)
        request = ("\r\n".join(headers) + "\r\n\r\n").encode("ascii")
        self.sock.sendall(request)
        response = bytearray()
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("WebSocket handshake closed")
            response.extend(chunk)
            if len(response) > 65536:
                raise OSError("WebSocket handshake too large")
        head, leftover = bytes(response).split(b"\r\n\r\n", 1)
        self.buffer.extend(leftover)
        lines = head.decode("iso-8859-1").split("\r\n")
        if len(lines) < 1 or " 101 " not in (lines[0] + " "):
            raise OSError("WebSocket upgrade failed: " + lines[0])
        fields = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                fields[name.strip().lower()] = value.strip()
        expected = base64.b64encode(hashlib_sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()).decode("ascii")
        if fields.get("sec-websocket-accept") != expected:
            raise OSError("WebSocket Sec-WebSocket-Accept mismatch")

    def _recv_exact(self, size):
        while len(self.buffer) < size:
            chunk = self.sock.recv(max(4096, size - len(self.buffer)))
            if not chunk:
                raise OSError("WebSocket closed")
            self.buffer.extend(chunk)
        result = bytes(self.buffer[:size])
        del self.buffer[:size]
        return result

    def _send_frame(self, opcode, payload=b""):
        if self.sock is None:
            return
        mask = os.urandom(4)
        length = len(payload)
        if length < 126:
            header = struct.pack("!BB", 0x80 | opcode, 0x80 | length)
        elif length <= 65535:
            header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, length)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, length)
        masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def recv(self, timeout=1.0):
        if self.buffer:
            readable = True
        else:
            readable, _, _ = select.select([self.sock], [], [], timeout)
        if not readable:
            return None
        self.sock.settimeout(10)
        first, second = self._recv_exact(2)
        final = bool(first & 0x80)
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        if length > 4 * 1024 * 1024:
            raise OSError("WebSocket frame too large")
        mask = self._recv_exact(4) if masked else None
        payload = self._recv_exact(length)
        if mask:
            payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        if opcode == 0x8:
            raise OSError("WebSocket close frame")
        if opcode == 0x9:
            self._send_frame(0xA, payload)
            return None
        if opcode == 0xA:
            return None
        if opcode in (0x1, 0x2):
            if self.fragment_opcode is not None:
                raise OSError("nested WebSocket fragment")
            self.fragment_opcode = opcode
            self.fragments = bytearray(payload)
        elif opcode == 0x0:
            if self.fragment_opcode is None:
                raise OSError("unexpected WebSocket continuation")
            self.fragments.extend(payload)
        else:
            raise OSError("unsupported WebSocket opcode %d" % opcode)
        if not final:
            return None
        complete = bytes(self.fragments)
        self.fragments.clear()
        self.fragment_opcode = None
        return complete.decode("utf-8", "replace")

    def close(self):
        if self.sock is not None:
            try:
                self._send_frame(0x8, struct.pack("!H", 1000))
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


def hashlib_sha1(data):
    # 保持导入清单精简；WebSocket 握手要求 SHA-1（不是安全哈希用途）。
    import hashlib
    return hashlib.sha1(data)


def package_connect(url, token):
    headers = [("Authorization", "Bearer " + token)] if token else None
    kwargs = {"open_timeout": 10, "close_timeout": 2, "ping_interval": 20, "max_size": 4 * 1024 * 1024}
    if headers:
        try:
            return package_ws_connect(url, additional_headers=headers, **kwargs)
        except TypeError:
            return package_ws_connect(url, extra_headers=headers, **kwargs)
    return package_ws_connect(url, **kwargs)


class Soak:
    def __init__(self, args, base, token, output):
        self.args = args
        self.base = base.rstrip("/")
        self.token = token
        self.output = output
        self.jsonl = output.with_suffix(".jsonl")
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.started_mono = time.monotonic()
        self.started_at = utc_now()
        self.rows = []
        self.ws_disconnects = 0
        self.ws_connection_failures = 0
        self.ws_connections = 0
        self.ws_messages = 0
        self.ws_last_message = None
        self.ws_last_error = None
        self.http_errors = 0
        self.last_http_error = None
        self.alarm_rows = []
        self.alarm_known = False
        self.memory_source = None
        self.rss_source = None
        self.rss_pids = []
        self.ws_thread = None

        parsed = urllib.parse.urlsplit(self.base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("--base must be an http(s) URL, for example http://127.0.0.1:8080")
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        path = parsed.path.rstrip("/") + "/ws"
        self.ws_url = urllib.parse.urlunsplit((ws_scheme, parsed.netloc, path, parsed.query, ""))

    def headers(self):
        headers = {"Accept": "application/json", "User-Agent": "p3-soak/1.0"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        return headers

    def get_json(self, path):
        request = urllib.request.Request(self.base + path, headers=self.headers(), method="GET")
        with urllib.request.urlopen(request, timeout=self.args.http_timeout) as response:
            raw = response.read(4 * 1024 * 1024)
            return json.loads(raw.decode("utf-8"))

    def poll_http(self):
        overview_ok = alarms_ok = False
        overview = None
        try:
            overview = self.get_json("/api/overview")
            if not isinstance(overview, dict):
                raise ValueError("/api/overview did not return an object")
            overview_ok = True
        except Exception as exc:
            with self.lock:
                self.http_errors += 1
                self.last_http_error = "overview: %s" % exc
        try:
            rows = self.get_json("/api/alarms?limit=500")
            if not isinstance(rows, list):
                raise ValueError("/api/alarms did not return a list")
            self.alarm_rows = rows
            self.alarm_known = True
            alarms_ok = True
        except Exception as exc:
            with self.lock:
                self.http_errors += 1
                self.last_http_error = "alarms: %s" % exc
        return overview, overview_ok, alarms_ok

    @staticmethod
    def alarm_unhandled(row):
        # P3 若增加这些显式字段，优先采用；没有则保守地把 err/warn 都列为未处理。
        if row.get("resolved") is True or row.get("acked") is True or row.get("handled") is True:
            return False
        if row.get("active") is False:
            return False
        if str(row.get("status", "")).lower() in ("resolved", "closed", "acked", "cleared"):
            return False
        return str(row.get("level", "")).lower() in ("err", "warn", "error", "warning")

    def ws_worker(self):
        backoff = 1.0
        opened = False
        websocket = None
        mode = "package" if package_ws_connect is not None else "stdlib"
        while not self.stop.is_set():
            try:
                if package_ws_connect is not None:
                    websocket = package_connect(self.ws_url, self.token)
                else:
                    websocket = RawWebSocket(self.ws_url, self.token)
                opened = True
                backoff = 1.0
                with self.lock:
                    self.ws_connections += 1
                    self.ws_last_error = None
                while not self.stop.is_set():
                    if mode == "package":
                        try:
                            message = websocket.recv(timeout=1.0)
                        except TimeoutError:
                            continue
                    else:
                        message = websocket.recv(timeout=1.0)
                    if message is None:
                        continue
                    if isinstance(message, bytes):
                        message = message.decode("utf-8", "replace")
                    try:
                        packet = json.loads(message)
                    except (TypeError, ValueError):
                        packet = None
                    with self.lock:
                        self.ws_messages += 1
                        self.ws_last_message = utc_now()
                        if isinstance(packet, dict):
                            self.ws_last_type = packet.get("type")
            except Exception as exc:
                with self.lock:
                    self.ws_connection_failures += 1
                    self.ws_last_error = "%s: %s" % (type(exc).__name__, exc)
            finally:
                if websocket is not None:
                    try:
                        websocket.close()
                    except Exception:
                        pass
                    websocket = None
                abnormal = opened and not self.stop.is_set()
                if abnormal:
                    with self.lock:
                        self.ws_disconnects += 1
                opened = False
            self.stop.wait(backoff)
            backoff = min(30.0, backoff * 2.0)

    def sample(self, index):
        elapsed = time.monotonic() - self.started_mono
        overview, overview_ok, alarms_ok = self.poll_http()
        total, used, available, percent, memory_source = local_memory()
        rss, rss_source, rss_pids = server_rss(self.base, self.args.server_pid, self.rss_pids)
        self.rss_pids = rss_pids
        with self.lock:
            unhandled = [row for row in self.alarm_rows if self.alarm_unhandled(row)] if self.alarm_known else None
            row = {
                "ts": utc_now(),
                "elapsed_s": round(elapsed, 3),
                "ws_disconnects": self.ws_disconnects,
                "ws_connection_failures": self.ws_connection_failures,
                "ws_connections": self.ws_connections,
                "unhandled_alarms": None if unhandled is None else len(unhandled),
                "server_rss_mb": None if rss is None else round(rss, 3),
                "memory_total_mb": None if total is None else round(total, 3),
                "memory_used_mb": None if used is None else round(used, 3),
                "memory_available_mb": None if available is None else round(available, 3),
                "memory_percent": None if percent is None else round(percent, 3),
                "overview_ok": overview_ok,
                "alarms_ok": alarms_ok,
                "env_ts": (overview or {}).get("envTs"),
                "mqtt": (overview or {}).get("mqtt"),
            }
            self.rows.append(row)
            self.memory_source = memory_source
            self.rss_source = rss_source
            self.last_unhandled = unhandled
        with self.jsonl.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.save()
        print("sample=%d elapsed=%.1fs ws_disconnects=%d unhandled=%s rss_mb=%s" % (
            index + 1, elapsed, row["ws_disconnects"], row["unhandled_alarms"], row["server_rss_mb"]), flush=True)

    @staticmethod
    def curve_stats(rows, key):
        values = [row[key] for row in rows if isinstance(row.get(key), (int, float))]
        if not values:
            return {"count": 0, "min": None, "max": None, "avg": None, "first": None, "last": None}
        return {
            "count": len(values), "min": min(values), "max": max(values),
            "avg": round(sum(values) / len(values), 3), "first": values[0], "last": values[-1],
        }

    def report(self, completed, interrupted):
        with self.lock:
            latest = dict(self.rows[-1]) if self.rows else {}
            return {
                "schema": "p3-soak-v1",
                "status": "completed" if completed else "interrupted" if interrupted else "running",
                "started_at": self.started_at,
                "finished_at": utc_now(),
                "elapsed_s": round(time.monotonic() - self.started_mono, 3),
                "requested_duration_hours": self.args.duration_hours,
                "requested_duration_s": self.args.duration_hours * 3600,
                "sample_seconds": self.args.sample_seconds,
                "completed_duration": completed,
                "interrupted": interrupted,
                "base": self.base,
                "samples": len(self.rows),
                "ws_disconnects": self.ws_disconnects,
                "ws_connection_failures": self.ws_connection_failures,
                "ws_connections": self.ws_connections,
                "ws_messages": self.ws_messages,
                "ws_last_message": self.ws_last_message,
                "ws_last_error": self.ws_last_error,
                "http_errors": self.http_errors,
                "last_http_error": self.last_http_error,
                "latest": latest,
                "memory_source": self.memory_source,
                "server_rss_source": self.rss_source,
                "memory_total_mb_curve": self.curve_stats(self.rows, "memory_total_mb"),
                "memory_used_mb_curve": self.curve_stats(self.rows, "memory_used_mb"),
                "memory_percent_curve": self.curve_stats(self.rows, "memory_percent"),
                "server_rss_mb_curve": self.curve_stats(self.rows, "server_rss_mb"),
                "unhandled_alarms": latest.get("unhandled_alarms"),
                "unhandled_alarm_list": getattr(self, "last_unhandled", None),
                "unhandled_definition": "API 无 resolved/acked 字段时，保守地将 limit=500 内所有 err/warn 计为未处理；不把未知值计为 0。",
                "jsonl": str(self.jsonl.resolve()),
                "limitations": [
                    "server RSS 仅在本机且可识别 uvicorn 进程时测量；psutil 缺失或远程服务记录 null。",
                    "WS 断连按已建立连接的非计划关闭计数；连接失败另计 ws_connection_failures。",
                    "HTTP 告警轮询失败时 unhandled_alarms 为 null，并保留最后一次成功清单。",
                ],
            }

    def save(self):
        report = self.report(False, False)
        output = self.output
        temporary = output.with_name(output.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(output))
        if os.name != "nt":
            try:
                directory = os.open(str(output.parent), os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            except OSError:
                pass

    def run(self):
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.jsonl.write_text("", encoding="utf-8")
        self.ws_thread = threading.Thread(target=self.ws_worker, name="p3-soak-ws", daemon=True)
        self.ws_thread.start()
        self.save()
        deadline = self.started_mono + self.args.duration_hours * 3600
        next_sample = self.started_mono
        index = 0
        while not self.stop.is_set():
            now = time.monotonic()
            if now >= deadline:
                break
            delay = next_sample - now
            if delay > 0:
                self.stop.wait(delay)
                continue
            self.sample(index)
            index += 1
            next_sample = self.started_mono + index * self.args.sample_seconds
            # 系统休眠或单次采样超时后不补发积压样本；记录真实 elapsed_s。
            if next_sample < time.monotonic() - self.args.sample_seconds:
                next_sample = time.monotonic() + self.args.sample_seconds
        completed = time.monotonic() >= deadline and not self.stop.is_set()
        return completed


def parse_args():
    parser = argparse.ArgumentParser(description="P3 长稳：按真实时长轮询 API、重连 WS 并记录内存曲线")
    parser.add_argument("--base", default="http://127.0.0.1:8080", help="服务地址（默认 http://127.0.0.1:8080）")
    parser.add_argument("--duration-hours", type=float, default=24.0, help="真实运行小时数，默认 24；不会加速或伪造")
    parser.add_argument("--sample-seconds", type=float, default=60.0, help="采样间隔秒数，默认 60")
    parser.add_argument("--output", help="JSON 报告路径；同名 .jsonl 同步追加")
    parser.add_argument("--token", default=os.environ.get("ADMIN_TOKEN") or os.environ.get("GUEST_TOKEN"), help="Bearer token；默认读取 ADMIN_TOKEN/GUEST_TOKEN")
    parser.add_argument("--server-pid", type=int, default=0, help="可选：本机 uvicorn PID，用于 psutil RSS 测量")
    parser.add_argument("--http-timeout", type=float, default=5.0, help="单次 HTTP 超时秒数")
    args = parser.parse_args()
    if not math.isfinite(args.duration_hours) or args.duration_hours <= 0:
        parser.error("--duration-hours must be > 0")
    if not math.isfinite(args.sample_seconds) or args.sample_seconds <= 0:
        parser.error("--sample-seconds must be > 0")
    if args.server_pid < 0:
        parser.error("--server-pid must be >= 0")
    if not math.isfinite(args.http_timeout) or args.http_timeout <= 0:
        parser.error("--http-timeout must be > 0")
    if not args.output:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        args.output = str(ROOT / "阶段包" / "证据-P3" / ("soak-%s.json" % stamp))
    return args


def main():
    args = parse_args()
    output = Path(args.output).expanduser().resolve()
    soak = Soak(args, args.base, args.token, output)
    interrupted = False

    def request_stop(signum, frame):
        interrupted = True
        soak.stop.set()

    previous = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            previous[signum] = signal.signal(signum, request_stop)
        except (ValueError, OSError):
            pass
    try:
        completed = soak.run()
    except Exception as exc:
        interrupted = True
        completed = False
        with soak.lock:
            soak.last_http_error = "fatal: %s: %s" % (type(exc).__name__, exc)
        print("soak fatal: %s" % exc, file=sys.stderr, flush=True)
    finally:
        soak.stop.set()
        if soak.ws_thread:
            soak.ws_thread.join(timeout=3)
        report = soak.report(completed, interrupted)
        temporary = output.with_name(output.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(output))
        for signum, handler in previous.items():
            try:
                signal.signal(signum, handler)
            except (ValueError, OSError):
                pass
    print("report=%s status=%s samples=%d ws_disconnects=%d unhandled=%s" % (
        output, report["status"], report["samples"], report["ws_disconnects"], report["unhandled_alarms"]), flush=True)
    return 0 if completed else 130


if __name__ == "__main__":
    sys.exit(main())
