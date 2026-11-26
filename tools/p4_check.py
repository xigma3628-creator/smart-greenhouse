"""P4 一键验收：启动临时服务、跑浏览器 A1-A5，并静态核验 A6。"""
import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import yaml
from PIL import Image

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

ROOT = Path(__file__).resolve().parents[1]
MEDIAMTX_SHA256 = "8efb9839dcb44db3983108b75cc4c87fb1d53c861a9f56494de5880786cbcfb1"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_json(base, path, timeout=3):
    request = urllib.request.Request(base.rstrip("/") + path, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_http(base, path, predicate, timeout=30):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = http_json(base, path, timeout=2)
            if predicate(last):
                return last
        except Exception as exc:
            last = str(exc)
        time.sleep(0.2)
    raise RuntimeError("wait_http %s timeout: %s" % (path, last))


def run(command, cwd=ROOT, env=None, timeout=180):
    result = subprocess.run(command, cwd=str(cwd), env=env, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError("command failed (%s): %s" % (result.returncode, " ".join(map(str, command))))
    return result


def start_media():
    status = subprocess.run(
        [sys.executable, str(ROOT / "tools/video_runtime.py"), "status"],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if status.returncode == 0:
        return False
    run([sys.executable, str(ROOT / "tools/video_runtime.py"), "start"], timeout=30)
    return True


def stop_media():
    subprocess.run(
        [sys.executable, str(ROOT / "tools/video_runtime.py"), "stop"],
        cwd=str(ROOT), check=False, timeout=20,
    )


def start_server(temp, log_path):
    with (ROOT / "server/config.yaml").open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    config["db_path"] = str(temp / "p4.db")
    config["auth"] = {"enabled": False, "tokens": {}}
    config.setdefault("video", {})["public_host"] = "127.0.0.1"
    config_path = temp / "server.yaml"
    with config_path.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    env = os.environ.copy()
    env.update({
        "P2_CONFIG": str(config_path),
        "P2_DB_PATH": str(temp / "p4.db"),
        "P2_RULES_PATH": str(temp / "rules.json"),
        "MTX_PUBLIC_HOST": "127.0.0.1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    })
    log = log_path.open("a", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    log.close()
    return proc, base


def stop_process(proc):
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def verify_stream_api(base):
    streams = wait_http(base, "/api/video/streams", lambda value: isinstance(value, list) and len(value) == 4)
    required = {"id", "name", "whep", "hls", "online"}
    if not all(required.issubset(item) for item in streams):
        raise RuntimeError("stream API fields missing: %r" % streams)
    if [item["id"] for item in streams] != ["cam1", "cam2", "cam3", "cam4"]:
        raise RuntimeError("stream API ids mismatch: %r" % streams)
    for item in streams:
        if not item["whep"].endswith("/%s/whep" % item["id"]):
            raise RuntimeError("WHEP URL mismatch: %r" % item)
        if not item["hls"].endswith("/%s/index.m3u8" % item["id"]):
            raise RuntimeError("HLS URL mismatch: %r" % item)
    return streams


def verify_static(evidence):
    required = [
        ROOT / "tools/bin/mediamtx.exe",
        ROOT / "deploy/mediamtx.yml",
        ROOT / "deploy/media.bat",
        ROOT / "deploy/PI-部署.md",
        ROOT / "deploy/gh-mediamtx.service",
        ROOT / "src/video.js",
        ROOT / "server/app.py",
        ROOT / "阶段包/P4-视频接入-交付说明.md",
    ]
    missing = [str(path.relative_to(ROOT)) for path in required if not path.is_file()]
    if missing:
        raise RuntimeError("missing deliverables: %s" % ", ".join(missing))

    digest = hashlib.sha256((ROOT / "tools/bin/mediamtx.exe").read_bytes()).hexdigest()
    if digest != MEDIAMTX_SHA256:
        raise RuntimeError("MediaMTX SHA256 mismatch: %s" % digest)
    version = subprocess.run(
        [str(ROOT / "tools/bin/mediamtx.exe"), "--version"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
    )
    if version.returncode != 0 or "v1.15.6" not in version.stdout:
        raise RuntimeError("MediaMTX version mismatch: %r" % version.stdout)

    template_path = ROOT / "deploy/mediamtx.yml"
    text = template_path.read_text(encoding="utf-8")
    config = yaml.safe_load(text)
    paths = config.get("paths", {})
    if set(paths) != {"cam1", "cam2", "cam3", "cam4"}:
        raise RuntimeError("active MediaMTX test paths mismatch: %r" % list(paths))
    for index in range(1, 5):
        command = str(paths["cam%d" % index].get("runOnDemand", ""))
        if "testsrc2" not in command or "rtsp://127.0.0.1:8554/$MTX_PATH" not in command or "CAM %02d" % index not in command:
            raise RuntimeError("cam%d test publisher mismatch" % index)
    if config.get("apiAddress") != "127.0.0.1:9997":
        raise RuntimeError("MediaMTX API must listen on loopback only")
    if not config.get("hls") or not config.get("webrtc"):
        raise RuntimeError("HLS and WebRTC must remain enabled")
    if config.get("webrtcICEServers") != [] or config.get("webrtcIPsFromInterfaces") is not False:
        raise RuntimeError("ICE must use only the configured LAN host, without STUN/TURN")
    if not config.get("webrtcAdditionalHosts"):
        raise RuntimeError("webrtcAdditionalHosts is required")
    if re.search(r"stun:|turn:", text, re.IGNORECASE):
        raise RuntimeError("STUN/TURN is not allowed")
    production_sources = re.findall(r"^#\s+source:\s+rtsp://[^\n]+/Streaming/Channels/101", text, re.MULTILINE)
    if len(production_sources) != 4 or text.count("#     sourceOnDemand: yes") != 4:
        raise RuntimeError("production RTSP template must contain four on-demand sources")
    for instruction in ("生产相机模板", "webrtcAdditionalHosts", "H.264", "密码"):
        if instruction not in text:
            raise RuntimeError("replacement instruction missing: %s" % instruction)

    service = (ROOT / "deploy/gh-mediamtx.service").read_text(encoding="utf-8")
    if "ProtectSystem=strict" not in service or "ReadWritePaths=/var/lib/strawberry-greenhouse" not in service:
        raise RuntimeError("MediaMTX systemd hardening is incomplete")
    docs = (ROOT / "deploy/PI-部署.md").read_text(encoding="utf-8")
    if "真实相机" not in docs or "H.264" not in docs or "8189 proto udp" not in docs:
        raise RuntimeError("Pi field video instructions are incomplete")

    return {
        "status": "PASS",
        "fieldTest": "SKIP",
        "sha256": digest,
        "version": version.stdout.strip(),
        "productionRtspTemplates": len(production_sources),
        "security": {"publicCloud": False, "stunTurn": False, "apiLoopback": True},
    }


def verify_evidence(evidence):
    result_path = evidence / "P4-browser-result.json"
    if not result_path.is_file():
        raise RuntimeError("missing P4-browser-result.json")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    for code in ("A1", "A2", "A3", "A4", "A5"):
        if not result.get(code, {}).get("pass"):
            raise RuntimeError("%s did not pass in browser evidence" % code)
    if result.get("errors"):
        raise RuntimeError("browser page errors: %r" % result["errors"])
    if not result.get("pass"):
        raise RuntimeError("browser result is not passing")

    screenshots = ["P4-四宫格.png", "P4-单机位放大.png", "P4-断流恢复.png", "P4-演示模式回归.png"]
    for index in range(1, 4):
        screenshots.append("P4-延迟-%d.png" % index)
    dimensions = {}
    for name in screenshots:
        path = evidence / name
        with Image.open(path) as image:
            dimensions[name] = list(image.size)
            image.verify()
        if min(dimensions[name]) < 300 or path.stat().st_size < 10000:
            raise RuntimeError("invalid screenshot evidence: %s" % name)

    latencies = []
    for index in range(1, 4):
        metadata = json.loads((evidence / ("P4-延迟-%d.json" % index)).read_text(encoding="utf-8"))
        checked = subprocess.run([
            sys.executable, str(ROOT / "tools/p4_latency_ocr.py"),
            str(evidence / ("P4-延迟-%d.png" % index)),
            json.dumps(metadata, ensure_ascii=False),
        ], cwd=str(ROOT), capture_output=True, encoding="utf-8", errors="replace", timeout=90)
        if checked.returncode != 0:
            raise RuntimeError("latency evidence recheck failed: %s%s" % (checked.stdout, checked.stderr))
        measurement = json.loads(checked.stdout)
        if not measurement.get("ok"):
            raise RuntimeError("latency evidence recheck failed: %r" % measurement)
        recorded = result["A2"]["captures"][index - 1]["latencyMs"]
        if measurement["latencyMs"] != recorded:
            raise RuntimeError("latency evidence mismatch at sample %d" % index)
        latencies.append(measurement["latencyMs"])
    median = sorted(latencies)[1]
    if median != result["A2"]["medianLatencyMs"] or median >= 3000:
        raise RuntimeError("latency median mismatch or above threshold: %r" % latencies)
    a3 = result["A3"]
    if a3["placeholderMs"] > 3000 or a3["reconnectMs"] > 5000:
        raise RuntimeError("A3 timing threshold failed")
    if not any(item["state"] in ("offline", "error") and item["ms"] <= 3000 for item in a3["transitions"]):
        raise RuntimeError("A3 offline transition missing")
    if result["A5"]["videoRequests"]:
        raise RuntimeError("A5 observed video network requests")

    return {
        "status": "PASS",
        "latencyUpperBoundsMs": latencies,
        "medianLatencyUpperBoundMs": median,
        "placeholderMs": a3["placeholderMs"],
        "reconnectMs": a3["reconnectMs"],
        "defaultPageRequestCount": result["A5"]["requestCount"],
        "screenshots": dimensions,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="", help="检查已运行服务；为空时自动启动临时 FastAPI 服务")
    parser.add_argument("--evidence", default=str(ROOT / "阶段包/证据-P4"))
    args = parser.parse_args()
    if os.name != "nt":
        print("FAIL P4 浏览器验收当前仅在 Windows 运行（taskkill/WMI/Electron）")
        return 2
    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    server = None
    temp = None
    started_media = False
    checks = {}
    try:
        started_media = start_media()
        if args.base:
            base = args.base.rstrip("/")
        else:
            temp = tempfile.TemporaryDirectory(prefix="p4-check-")
            server, base = start_server(Path(temp.name), evidence / "P4-server.log")
        checks["API"] = {"status": "PASS", "streams": verify_stream_api(base)}
        npm = "npm.cmd" if os.name == "nt" else "npm"
        run([npm, "run", "build:js"], timeout=60)
        electron = ROOT / "node_modules/electron/dist/electron.exe"
        if not electron.is_file():
            raise RuntimeError("missing Electron runtime: %s" % electron)
        run([
            str(electron), str(ROOT / "tools/p4_browser_check.cjs"), "--", base, str(evidence),
        ], timeout=180)
        checks["A1-A5"] = verify_evidence(evidence)
        checks["A6"] = verify_static(evidence)
        ok = all(item.get("status") == "PASS" for item in checks.values())
    except Exception as exc:
        checks["error"] = {"status": "FAIL", "message": str(exc)}
        ok = False
    finally:
        stop_process(server)
        if temp is not None:
            temp.cleanup()
        if started_media:
            stop_media()

    output = {
        "ok": ok,
        "checkedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "base": args.base or "temporary",
        "checks": checks,
        "fieldCameraTest": "SKIP",
    }
    (evidence / "P4-check-result.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    for name, item in checks.items():
        print("%s %s%s" % (item.get("status"), name, (" | " + item["message"]) if item.get("message") else ""), flush=True)
    print("P4_CHECK_RESULT " + json.dumps(output, ensure_ascii=False), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
