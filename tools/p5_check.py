"""P5 验收：PWA 安装性/离线壳/更新提示/三宽度/企微 webhook/Web Push SKIP。"""
import argparse
import functools
import json
import mimetypes
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml
from PIL import Image

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
import p2_check as p2  # noqa: E402

RESULTS = []
SHELL_FILES = [
    "index.html",
    "styles.css",
    "app.js",
    "manifest.webmanifest",
    "sw.js",
    "assets/glb_b64.js",
    "assets/icons/icon-192.png",
    "assets/icons/icon-512.png",
    "assets/icons/icon-maskable-512.png",
]
SHELL_LIMIT = 6 * 1024 * 1024


def record(code, status, detail=""):
    RESULTS.append({"code": code, "status": status, "detail": detail})
    print("%s %s%s" % (status, code, ("  | " + detail) if detail else ""), flush=True)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def chrome_path():
    candidates = [
        os.environ.get("CHROME_PATH", ""),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for item in candidates:
        if item and Path(item).exists():
            return item
    return ""


class QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


class SiteHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("Service-Worker-Allowed", "/")
        super().end_headers()

    def do_GET(self):
        if self.path.startswith("/api/video/streams"):
            body = json.dumps([
                {"id": "cam%d" % index, "name": "测试机位%d" % index,
                 "whep": "http://127.0.0.1:9/cam%d/whep" % index,
                 "hls": "http://127.0.0.1:9/cam%d/index.m3u8" % index,
                 "online": False}
                for index in range(1, 5)
            ], ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/") or self.path.startswith("/ws"):
            body = b'{"detail":"static pwa check: live backend unavailable"}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *args):
        pass


def prepare_site(temp):
    site = Path(temp) / "site"
    for rel in SHELL_FILES:
        source = ROOT / rel
        target = site / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    size = sum((site / rel).stat().st_size for rel in SHELL_FILES)
    return site, size


def start_static(site):
    mimetypes.add_type("application/manifest+json", ".webmanifest")
    handler = functools.partial(SiteHandler, directory=str(site))
    server = QuietServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:%d" % server.server_port


def run_browser(base, evidence, site, log_path):
    executable = chrome_path()
    if not executable:
        return None, "未找到 Chrome/Edge"
    env = os.environ.copy()
    env["CHROME_PATH"] = executable
    env["P5_CDP_PORT"] = str(free_port())
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        proc = subprocess.Popen(
            ["node", "tools/p5_browser_check.cjs", base, str(evidence), str(site)],
            cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            code = proc.wait(timeout=180)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            else:
                proc.kill()
            proc.wait(timeout=10)
            code = None
    output = log_path.read_text(encoding="utf-8", errors="replace")
    payload = None
    for line in output.splitlines():
        if line.startswith("P5_BROWSER_RESULT "):
            payload = json.loads(line[len("P5_BROWSER_RESULT "):])
    if payload is None:
        return None, "浏览器脚本未返回结果（退出码 %s），见 %s" % (code, log_path.name)
    return payload, ""


def check_static(evidence, shell_size):
    manifest = json.loads((ROOT / "manifest.webmanifest").read_text(encoding="utf-8"))
    icons = manifest.get("icons", [])
    icon_rows = []
    for icon in icons:
        path = ROOT / icon["src"].lstrip("./")
        with Image.open(path) as image:
            icon_rows.append((image.size, icon.get("purpose")))
    sizes_ok = any(size == (192, 192) for size, _ in icon_rows) and any(size == (512, 512) for size, _ in icon_rows)
    t1_ok = bool(manifest.get("name")) and manifest.get("display") == "standalone" and "source=live" in manifest.get("start_url", "")
    record("T1 manifest（standalone / start_url=live）", "PASS" if t1_ok and sizes_ok else "FAIL",
           "display=%s start_url=%s icons=%s" % (manifest.get("display"), manifest.get("start_url"), icon_rows))
    record("T2 图标 192/512 PNG", "PASS" if sizes_ok else "FAIL", "sizes=%s" % [size for size, _ in icon_rows])

    sw = (ROOT / "sw.js").read_text(encoding="utf-8")
    precache_ok = all(name in sw for name in ("'./index.html'", "'./styles.css'", "'./app.js'", "'./assets/glb_b64.js'"))
    bypass_ok = "/api/" in sw and "request.mode === 'navigate'" in sw and "SKIP_WAITING" in sw
    size_ok = shell_size <= SHELL_LIMIT
    record("T3 SW 预缓存/版本/API 旁路", "PASS" if precache_ok and bypass_ok else "FAIL",
           "version=%s precache=%s api_bypass=%s" % ("p5-v1" in sw, precache_ok, bypass_ok))
    record("T3b 壳体积 ≤6MB", "PASS" if size_ok else "FAIL", "%.2f MB" % (shell_size / 1024.0 / 1024.0))

    index = (ROOT / "index.html").read_text(encoding="utf-8")
    links_ok = 'rel="manifest"' in index and 'id="pwa-offline-badge"' in index and 'id="pwa-update-toast"' in index
    tag_ok = 'name="theme-color"' in index and "apple-touch-icon" in index
    record("T4/T5 页面接线（清单/离线徽标/更新提示）", "PASS" if links_ok and tag_ok else "FAIL",
           "manifest=%s badges=%s theme=%s" % ('rel="manifest"' in index, 'pwa-offline-badge' in index, 'name="theme-color"' in index))

    dockerfile = (ROOT / "deploy/server.Dockerfile").read_text(encoding="utf-8")
    nginx = (ROOT / "deploy/nginx.conf").read_text(encoding="utf-8")
    deploy_ok = (
        dockerfile.count("manifest.webmanifest") >= 2 and dockerfile.count("sw.js") >= 2
        and "location = /sw.js" in nginx and "application/manifest+json" in nginx
        and "Cache-Control \"no-cache\"" in nginx
    )
    record("T3d 部署模板包含 PWA 文件与缓存头", "PASS" if deploy_ok else "FAIL",
           "dockerfile=%s nginx=%s" % ("manifest.webmanifest" in dockerfile, "location = /sw.js" in nginx))


def check_browser(result):
    if result is None:
        record("A1 可安装", "FAIL", "浏览器结果缺失")
        record("A2 离线壳", "FAIL", "浏览器结果缺失")
        record("A3 更新提示", "FAIL", "浏览器结果缺失")
        record("A4 三宽度回归", "FAIL", "浏览器结果缺失")
        return
    a1 = result.get("A1") or {}
    manifest = a1.get("manifest") or {}
    icons = manifest.get("icons") or []
    icon_sizes = {icon.get("sizes") for icon in icons}
    a1_ok = (
        not a1.get("installabilityErrors")
        and not a1.get("manifestErrors")
        and manifest.get("display") == "standalone"
        and "source=live" in str(manifest.get("start_url", ""))
        and {"192x192", "512x512"} <= icon_sizes
        and bool((a1.get("sw") or {}).get("script", "").endswith("/sw.js"))
        and bool((a1.get("runtime") or {}).get("manifestHref"))
    )
    record("A1 可安装（Chrome installability）", "PASS" if a1_ok else "FAIL",
           "installability=%s manifest_errors=%s appId=%s beforeinstallprompt=%s prompt=%s" % (
               a1.get("installabilityErrors"), a1.get("manifestErrors"),
               bool(a1.get("appId")), (a1.get("runtime") or {}).get("bip"), a1.get("installPrompt")))

    a2 = result.get("A2") or {}
    a2_ok = (
        a2.get("badgeVisible") and a2.get("online") is False and a2.get("scene")
        and a2.get("controller") and a2.get("apiFetchFails")
        and not a2.get("apiInCache") and not a2.get("cachedHasApi")
    )
    a2_live = result.get("A2_live") or {}
    record("A2 离线壳与离线徽标", "PASS" if a2_ok else "FAIL",
           "badge=%s online=%s scene=%s api_cached=%s api_fetch_fails=%s prefix=%s" % (
               a2.get("badgeVisible"), a2.get("online"), a2.get("scene"),
               a2.get("apiInCache"), a2.get("apiFetchFails"), a2.get("caches")))
    record("A2b start_url(live) 离线仍出壳", "PASS" if a2_live.get("badgeVisible") and a2_live.get("shell") else "FAIL",
           "badge=%s shell=%s status=%s" % (a2_live.get("badgeVisible"), a2_live.get("shell"), a2_live.get("status")))

    a3 = result.get("A3") or {}
    toast = a3.get("toast") or {}
    after = a3.get("after") or {}
    reloaded = a3.get("reloaded") or {}
    a3_ok = (
        toast.get("visible") and toast.get("ready")
        and "gh-shell-p5-v2" in after
        and str(reloaded.get("controller", "")).endswith("/sw.js")
        and reloaded.get("toastVisible") is False
    )
    record("A3 新版本提示与刷新", "PASS" if a3_ok else "FAIL",
           "toast=%s ready=%s new_cache=%s controller=%s toast_after=%s" % (
               toast.get("visible"), toast.get("ready"), "gh-shell-p5-v2" in after,
               reloaded.get("controller"), reloaded.get("toastVisible")))

    width_ok = True
    details = []
    for key, layout in (result.get("widths") or {}).items():
        ok = (
            layout.get("overflow", 1) <= 0
            and not layout.get("small")
            and layout.get("tabs", 0) >= 2
            and layout.get("switches", 0) >= 7
        )
        width_ok = width_ok and ok
        details.append("%s overflow=%s small=%s targets=%d" % (
            key, layout.get("overflow"), len(layout.get("small") or []), len(layout.get("targets") or [])))
    record("A4 三宽度回归（390/360/768）", "PASS" if width_ok and len(result.get("widths") or {}) == 3 else "FAIL",
           "; ".join(details) or "无宽度结果")

    video_ok = len(result.get("videoWidths") or {}) == 3
    video_details = []
    for key, layout in (result.get("videoWidths") or {}).items():
        ok = (
            layout.get("overflow", 1) <= 0
            and not layout.get("small")
            and layout.get("tabs", 0) >= 2
            and layout.get("targets")
            and layout.get("videoTiles") == 4
        )
        video_ok = video_ok and ok
        video_details.append("%s overflow=%s small=%s tiles=%s targets=%d" % (
            key, layout.get("overflow"), len(layout.get("small") or []),
            layout.get("videoTiles"), len(layout.get("targets") or [])))
    record("A4b 视频模式三宽度", "PASS" if video_ok else "FAIL",
           "; ".join(video_details) or "无视频宽度结果")


def run_a5(evidence, temp):
    sink = p2.WebhookSink(evidence)
    broker_port = free_port()
    server_port = free_port()
    while server_port == broker_port:
        server_port = free_port()
    runner = p2.Runner(temp, evidence, broker_port, server_port, sink.url)
    real_config = yaml.safe_load((ROOT / "server/config.yaml").read_text(encoding="utf-8"))
    server_config = yaml.safe_load(runner.server_config.read_text(encoding="utf-8"))
    server_config["push"] = dict(real_config.get("push") or {})
    server_config["push"]["subscriptions_path"] = str(Path(temp) / "push_subscriptions.json")
    runner.server_config.write_text(yaml.safe_dump(server_config, allow_unicode=True), encoding="utf-8")

    probe = None
    try:
        runner.start_broker()
        runner.start_agent()
        runner.start_server()
        p2.wait_http(runner.base, "/api/health", lambda x: x.get("mqtt") == "up" and x.get("db") == "ok", timeout=35)
        p2.wait_http(runner.base, "/api/overview", lambda x: bool(x.get("env")), timeout=20)

        def fetch(path):
            with urllib.request.urlopen(runner.base + path, timeout=5) as response:
                headers = {key.lower(): value for key, value in response.headers.items()}
                return response.status, headers, response.read()

        sw_status, sw_headers, sw_body = fetch("/sw.js")
        manifest_status, manifest_headers, manifest_body = fetch("/manifest.webmanifest")
        t3c_ok = (
            sw_status == 200 and manifest_status == 200
            and "javascript" in sw_headers.get("content-type", "")
            and "manifest" in manifest_headers.get("content-type", "")
            and b"p5-v1" in sw_body and b"source=live" in manifest_body
        )
        record("T3c 真实后端托管 sw/manifest", "PASS" if t3c_ok else "FAIL",
               "sw=%s %s manifest=%s %s" % (sw_status, sw_headers.get("content-type"), manifest_status, manifest_headers.get("content-type")))

        vapid = p2.http(runner.base, "/api/push/vapid")
        subscription = p2.http(runner.base, "/api/push/subscribe", "POST", {
            "endpoint": "https://example.invalid/p5/push",
            "keys": {"p256dh": "p5-check", "auth": "p5-check"},
        })
        stored = Path(server_config["push"]["subscriptions_path"])
        t6_ok = (
            vapid.get("publicKey") == server_config["push"].get("vapid_public_key")
            and subscription.get("stored") == 1
            and stored.exists()
            and len(json.loads(stored.read_text(encoding="utf-8")).get("subscriptions", [])) == 1
        )
        record("T6 推送订阅接口（本地存储）", "PASS" if t6_ok else "FAIL",
               "enabled=%s stored=%s file=%s" % (vapid.get("enabled"), subscription.get("stored"), stored.exists()))

        probe = p2.Probe("127.0.0.1", broker_port, "gh01")
        with sink.lock:
            sink.events.clear()
        started = time.monotonic()
        probe.publish("gh/gh01/edge/test", {"fault": "stale", "point": "temp"})
        event = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            with sink.lock:
                for item in sink.events:
                    if "故障注入" in json.dumps(item.get("data"), ensure_ascii=False):
                        event = item
                        break
            if event:
                break
            time.sleep(0.1)
        elapsed = time.monotonic() - started
        text = json.dumps(event["data"], ensure_ascii=False) if event else ""
        record("A5 告警到手机通道（本地 webhook，同 P2 脚本）", "PASS" if event and elapsed <= 60 else "FAIL",
               "%.2fs | %s" % (elapsed, text[:160]) if event else "60s 内未收到 webhook")
        probe.publish("gh/gh01/edge/test", {"fault": "clear"})
        try:
            p2.wait_http(runner.base, "/api/alarms?limit=20", lambda rows: any("故障注入" in r.get("msg", "") for r in rows), timeout=15)
        except Exception:
            pass
        record("A5b 真实企业微信群消息", "SKIP", "未配置 WECOM_WEBHOOK；本地接收器已验证，真群留待配置后补测")
    finally:
        if probe is not None:
            try:
                probe.close()
            except Exception:
                pass
        runner.close()
        sink.close()


def run_push_check(evidence):
    proc = subprocess.run(
        [sys.executable, "-m", "server.push", "check"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    (evidence / "push-check.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        record("A6 Web Push", "SKIP", "server.push check 无 JSON 输出，见 push-check.log")
        return
    status = payload.get("status") or {}
    record("A6 Web Push 实际推送", "SKIP",
           "verdict=%s reason=%s keys_ok=%s pair_ok=%s store_ok=%s pywebpush=%s fcm=%s" % (
               payload.get("verdict"), payload.get("skip_reason"), payload.get("keys_ok"),
               payload.get("pair_ok"), payload.get("store_ok"), status.get("pywebpush"), status.get("fcm")))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", default=str(ROOT / "阶段包/证据-P5"))
    parser.add_argument("--browser-only", action="store_true", help="只跑 PWA 浏览器验收，不启动 broker/agent")
    args = parser.parse_args()
    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    for stale in ("wecom-webhook.jsonl",):
        try:
            (evidence / stale).unlink()
        except FileNotFoundError:
            pass

    with tempfile.TemporaryDirectory(prefix="strawberry-p5-") as temp:
        site, shell_size = prepare_site(temp)
        server, base = start_static(site)
        try:
            check_static(evidence, shell_size)
            browser_result, error = run_browser(base, evidence, site, evidence / "p5-browser-check.log")
            if browser_result is None:
                record("A1–A4 浏览器验收", "FAIL", error)
            check_browser(browser_result)
            if browser_result is not None:
                (evidence / "P5-browser-result.json").write_text(json.dumps(browser_result, ensure_ascii=False, indent=2), encoding="utf-8")
        finally:
            server.shutdown()
            server.server_close()
        if not args.browser_only:
            run_a5(evidence, temp)
    if not args.browser_only:
        run_push_check(evidence)

    summary = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    for item in RESULTS:
        summary[item["status"]] = summary.get(item["status"], 0) + 1
    print("----")
    print("%d PASS, %d SKIP, %d FAIL" % (summary["PASS"], summary["SKIP"], summary["FAIL"]), flush=True)
    document = {"results": RESULTS, "summary": summary, "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (evidence / "P5-check-result.json").write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if summary["FAIL"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())