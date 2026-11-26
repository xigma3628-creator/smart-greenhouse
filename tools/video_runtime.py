import argparse
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BIN_DIR = ROOT / "tools" / "bin"
MEDIAMTX = BIN_DIR / "mediamtx.exe"
TEMPLATE = ROOT / "deploy" / "mediamtx.yml"
RUNTIME_CONFIG = BIN_DIR / "mediamtx.runtime.yml"
PID_FILE = ROOT / "deploy" / "media.pid.json"
LOG_DIR = ROOT / "deploy" / "logs"
API_URL = "http://127.0.0.1:9997/v3/paths/list"
FFMPEG_CANDIDATES = [
    Path(os.environ.get("FFMPEG_PATH", "")),
    Path("G:/ComfyUI-aki(1)/ComfyUI-aki-v3.2/ComfyUI-aki-v3.2/python/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe"),
    Path("F:/20250312一补/SnowLeopard Vision/ffmpeg-stable/ffmpeg-8.1.1-essentials_build/bin/ffmpeg.exe"),
    BIN_DIR / "ffmpeg.exe",
]


def find_ffmpeg(value=""):
    candidates = [Path(value)] if value else FFMPEG_CANDIDATES
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise RuntimeError("ffmpeg not found; set FFMPEG_PATH to an H.264-capable ffmpeg.exe")


def lan_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]


def replace_tokens(value, ffmpeg, root):
    if isinstance(value, str):
        return value.replace("__FFMPEG__", str(ffmpeg)).replace("__ROOT__", str(root))
    if isinstance(value, list):
        return [replace_tokens(item, ffmpeg, root) for item in value]
    if isinstance(value, dict):
        return {key: replace_tokens(item, ffmpeg, root) for key, item in value.items()}
    return value


def write_runtime_config(ffmpeg):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with TEMPLATE.open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    config = replace_tokens(config, ffmpeg, ROOT)
    config["webrtcAdditionalHosts"] = [lan_ip()]
    with RUNTIME_CONFIG.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)
    return RUNTIME_CONFIG


def process_image_path(pid):
    if os.name != "nt":
        return ""
    query_limited = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(query_limited, False, int(pid))
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_ulong(len(buffer))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return str(Path(buffer.value).resolve())
    finally:
        kernel32.CloseHandle(handle)


def read_pid():
    if not PID_FILE.exists():
        return None
    try:
        return json.loads(PID_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def own_process(record):
    if not record:
        return False
    return process_image_path(record.get("pid")) == str(MEDIAMTX.resolve())


def api_ready():
    try:
        with urllib.request.urlopen(API_URL, timeout=1) as response:
            return response.status == 200
    except Exception:
        return False


def start(ffmpeg_value):
    existing = read_pid()
    if own_process(existing):
        print("MediaMTX already running, pid=%s" % existing["pid"])
        return
    if api_ready():
        raise RuntimeError("port 9997 is already served by another MediaMTX instance")
    if not MEDIAMTX.is_file():
        raise RuntimeError("missing %s" % MEDIAMTX)
    ffmpeg = find_ffmpeg(ffmpeg_value)
    config = write_runtime_config(ffmpeg)
    stdout_path = LOG_DIR / "mediamtx.stdout.log"
    stdout = stdout_path.open("a", encoding="utf-8", errors="replace")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    proc = subprocess.Popen([str(MEDIAMTX), str(config)], cwd=str(ROOT), stdout=stdout, stderr=subprocess.STDOUT, creationflags=flags)
    stdout.close()
    record = {"pid": proc.pid, "exe": str(MEDIAMTX.resolve()), "ffmpeg": str(ffmpeg), "config": str(config), "startedAt": time.strftime("%Y-%m-%d %H:%M:%S")}
    PID_FILE.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            PID_FILE.unlink(missing_ok=True)
            raise RuntimeError("MediaMTX exited with code %s; see %s" % (proc.returncode, stdout_path))
        if api_ready():
            print("MediaMTX READY pid=%s api=%s whep=http://%s:8889 hls=http://%s:8888" % (proc.pid, API_URL, lan_ip(), lan_ip()))
            return
        time.sleep(0.2)
    stop()
    raise RuntimeError("MediaMTX API startup timeout; see %s" % stdout_path)


def stop():
    record = read_pid()
    if not own_process(record):
        PID_FILE.unlink(missing_ok=True)
        print("MediaMTX is not running")
        return
    pid = record["pid"]
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        os.kill(pid, 15)
    PID_FILE.unlink(missing_ok=True)
    print("MediaMTX stopped, pid=%s" % pid)


def status():
    record = read_pid()
    running = own_process(record)
    print(json.dumps({"running": running, "pid": record.get("pid") if running else None, "api": api_ready(), "lanIp": lan_ip()}, ensure_ascii=False))
    return 0 if running and api_ready() else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop", "status", "config"])
    parser.add_argument("--ffmpeg", default="")
    args = parser.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    if args.action == "start":
        start(args.ffmpeg)
    elif args.action == "stop":
        stop()
    elif args.action == "status":
        return status()
    else:
        print(write_runtime_config(find_ffmpeg(args.ffmpeg)))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        raise SystemExit(1)
