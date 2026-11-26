"""Optional Web Push delivery for the P5 PWA.

SKIP note (2026-11-26): this workstation has no pywebpush installed and no
reachable FCM endpoint, so no real phone notification was produced.  The
subscription store, VAPID key handling and pywebpush call path are kept so the
feature can be enabled on a machine with external network access:

    python -m server.push check      # keys / store / dependency / FCM status
    python -m server.push init       # print a fresh VAPID keypair for config.yaml

Enable by setting push.enabled: true, installing pywebpush, and configuring a
real FCM-reachable subscription from the phone.
"""
import argparse
import base64
import importlib.util
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _b64url_decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _clean_subscription(subscription):
    if not isinstance(subscription, dict):
        raise ValueError("subscription must be an object")
    endpoint = str(subscription.get("endpoint") or "").strip()
    if not endpoint.startswith("https://") or len(endpoint) > 2048:
        raise ValueError("subscription.endpoint must be an https URL")
    keys = subscription.get("keys") or {}
    if not isinstance(keys, dict):
        raise ValueError("subscription.keys must be an object")
    p256dh = str(keys.get("p256dh") or "").strip()
    auth = str(keys.get("auth") or "").strip()
    if not p256dh or not auth or len(p256dh) > 512 or len(auth) > 256:
        raise ValueError("subscription.keys.p256dh/auth are required and bounded")
    return {
        "endpoint": endpoint,
        "keys": {"p256dh": p256dh, "auth": auth},
        "expirationTime": subscription.get("expirationTime"),
    }


def _atomic_json(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


class PushService:
    def __init__(self, config, root=PROJECT_ROOT):
        data = (config or {}).get("push") or {}
        self.enabled = bool(data.get("enabled"))
        self.subject = str(data.get("subject") or "mailto:admin@example.com")
        self.public_key = str(data.get("vapid_public_key") or "").strip()
        self.private_key = str(data.get("vapid_private_key") or "").strip()
        self.timeout_s = max(1.0, float(data.get("timeout_s", 5)))
        path = Path(str(data.get("subscriptions_path") or "server/data/push_subscriptions.json"))
        self.path = path if path.is_absolute() else Path(root) / path
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="p5-push")
        self._dependency_warned = False
        self.subscriptions = self._load()

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows = raw.get("subscriptions") if isinstance(raw, dict) else raw
        return rows if isinstance(rows, list) else []

    def _save(self):
        _atomic_json(self.path, {"subscriptions": self.subscriptions})

    def status(self):
        return {
            "enabled": self.enabled,
            "vapid": bool(self.public_key and self.private_key),
            "publicKey": self.public_key,
            "subscriptions": len(self.subscriptions),
            "pywebpush": importlib.util.find_spec("pywebpush") is not None,
            "fcm": _fcm_reachable(),
        }

    def subscribe(self, subscription):
        clean = _clean_subscription(subscription)
        with self._lock:
            self.subscriptions = [item for item in self.subscriptions if item.get("endpoint") != clean["endpoint"]]
            self.subscriptions.append(clean)
            self.subscriptions = self.subscriptions[-50:]
            self._save()
            count = len(self.subscriptions)
        return {"ok": True, "stored": count, "enabled": self.enabled}

    def notify_alarm(self, alarm_id, data):
        if not self.enabled or not self.subscriptions or not self.public_key or not self.private_key:
            return False
        if importlib.util.find_spec("pywebpush") is None:
            if not self._dependency_warned:
                self._dependency_warned = True
                log.warning("Web Push enabled but pywebpush is not installed; skipping alarm %s", alarm_id)
            return False
        try:
            self._executor.submit(self._deliver, dict(data))
        except RuntimeError:
            return False
        return True

    def _deliver(self, alarm):
        from pywebpush import webpush

        payload = json.dumps({
            "title": "草莓大棚告警",
            "level": alarm.get("level", ""),
            "body": alarm.get("msg", ""),
            "ts": alarm.get("ts", ""),
        }, ensure_ascii=False)
        stale = []
        for subscription in list(self.subscriptions):
            try:
                webpush(
                    subscription_info=subscription,
                    data=payload,
                    vapid_private_key=self.private_key,
                    vapid_claims={"sub": self.subject},
                    timeout=self.timeout_s,
                )
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (404, 410):
                    stale.append(subscription.get("endpoint"))
                log.warning("Web Push delivery failed for %s: %s", subscription.get("endpoint", "?"), exc)
        if stale:
            with self._lock:
                self.subscriptions = [item for item in self.subscriptions if item.get("endpoint") not in stale]
                self._save()

    def close(self):
        self._executor.shutdown(wait=False)


def _fcm_reachable(timeout=3):
    try:
        with socket.create_connection(("fcm.googleapis.com", 443), timeout=timeout):
            return True
    except OSError:
        return False


def _generate_keys():
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("openssl not found; cannot generate VAPID keys")
    with tempfile.TemporaryDirectory(prefix="p5-vapid-") as temp:
        pem = Path(temp) / "key.pem"
        der = Path(temp) / "key.der"
        pub = Path(temp) / "pub.der"
        subprocess.run([openssl, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(pem)], check=True, capture_output=True)
        subprocess.run([openssl, "pkcs8", "-topk8", "-nocrypt", "-in", str(pem), "-outform", "DER", "-out", str(der)], check=True, capture_output=True)
        subprocess.run([openssl, "pkey", "-in", str(pem), "-pubout", "-outform", "DER", "-out", str(pub)], check=True, capture_output=True)
        private_key = base64.urlsafe_b64encode(der.read_bytes()).rstrip(b"=").decode()
        public_raw = pub.read_bytes()[-65:]
        public_key = base64.urlsafe_b64encode(public_raw).rstrip(b"=").decode()
    return private_key, public_key


def _load_config(path):
    path = Path(path)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _check(config, push):
    status = push.status()
    public_raw = _b64url_decode(push.public_key) if push.public_key else b""
    private_der = _b64url_decode(push.private_key) if push.private_key else b""
    keys_ok = len(public_raw) == 65 and public_raw[:1] == b"\x04" and len(private_der) > 32
    pair_ok = None
    openssl = shutil.which("openssl")
    if keys_ok and openssl:
        with tempfile.TemporaryDirectory(prefix="p5-vapid-check-") as temp:
            key_path = Path(temp) / "key.der"
            key_path.write_bytes(private_der)
            result = subprocess.run(
                [openssl, "pkey", "-inform", "DER", "-in", str(key_path), "-pubout", "-outform", "DER"],
                check=False, capture_output=True,
            )
            pair_ok = result.returncode == 0 and result.stdout[-65:] == public_raw
    with tempfile.TemporaryDirectory(prefix="p5-push-store-") as temp:
        probe_config = {"push": dict(config.get("push") or {}, subscriptions_path=str(Path(temp) / "subs.json"))}
        probe = PushService(probe_config, PROJECT_ROOT)
        probe.subscribe({"endpoint": "https://example.invalid/push/demo", "keys": {"p256dh": "x", "auth": "y"}})
        stored = json.loads((Path(temp) / "subs.json").read_text(encoding="utf-8"))
        probe.close()
    store_ok = len(stored.get("subscriptions", [])) == 1
    return {
        "keys_ok": keys_ok,
        "pair_ok": pair_ok,
        "store_ok": store_ok,
        "status": status,
        "verdict": "SKIP" if not status["pywebpush"] or not status["fcm"] or not status["enabled"] else "READY",
        "skip_reason": (
            "push.enabled=false" if not status["enabled"] else
            "pywebpush not installed" if not status["pywebpush"] else
            "fcm.googleapis.com unreachable" if not status["fcm"] else
            ""
        ),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m server.push")
    parser.add_argument("command", choices=("status", "check", "init"), nargs="?", default="status")
    parser.add_argument("--config", default="server/config.yaml")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    if args.command == "init":
        private_key, public_key = _generate_keys()
        print("push:\n  enabled: false\n  subject: \"mailto:admin@example.com\"")
        print("  vapid_private_key: \"%s\"" % private_key)
        print("  vapid_public_key: \"%s\"" % public_key)
        print("  subscriptions_path: server/data/push_subscriptions.json")
        return 0
    config = _load_config(args.config)
    push = PushService(config, PROJECT_ROOT)
    try:
        if args.command == "status":
            print(json.dumps(push.status(), ensure_ascii=False, indent=2))
            return 0
        result = _check(config, push)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["keys_ok"] and result["store_ok"] and result["pair_ok"] is not False else 1
    finally:
        push.close()


if __name__ == "__main__":
    raise SystemExit(main())