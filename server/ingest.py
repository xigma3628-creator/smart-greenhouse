"""MQTT ingestion, command acknowledgements and WebSocket fan-out."""
import asyncio
import concurrent.futures
import json
import logging
import threading
import time
import uuid
from collections import deque
from datetime import datetime

import paho.mqtt.client as mqtt

from .db import TS_FORMAT, iso_now


log = logging.getLogger(__name__)


class BrokerUnavailableError(RuntimeError):
    pass


class ClientQueue:
    def __init__(self, event_capacity):
        self.event_capacity = max(1, int(event_capacity))
        self.items = deque()
        self.telemetry_count = 0
        self.event_count = 0
        self.ready = asyncio.Event()

    def put(self, message):
        if message.get("type") == "telemetry":
            if self.telemetry_count:
                for index, item in enumerate(self.items):
                    if item.get("type") == "telemetry":
                        del self.items[index]
                        self.telemetry_count -= 1
                        break
            self.telemetry_count += 1
        else:
            if self.event_count >= self.event_capacity:
                for index, item in enumerate(self.items):
                    if item.get("type") not in ("telemetry", "edge"):
                        del self.items[index]
                        self.event_count -= 1
                        break
                else:
                    return
            self.event_count += 1
        self.items.append(message)
        self.ready.set()

    async def get(self):
        while not self.items:
            self.ready.clear()
            await self.ready.wait()
        message = self.items.popleft()
        if message.get("type") == "telemetry":
            self.telemetry_count -= 1
        else:
            self.event_count -= 1
        if not self.items:
            self.ready.clear()
        return message


class Hub:
    """Per-client latest telemetry plus a bounded queue for state/alarm events."""

    def __init__(self, maxsize=8):
        self.maxsize = int(maxsize)
        self._clients = {}
        self._lock = threading.Lock()

    def register(self):
        client_queue = ClientQueue(self.maxsize)
        loop = asyncio.get_running_loop()
        with self._lock:
            self._clients[client_queue] = loop
        return client_queue

    def unregister(self, client_queue):
        with self._lock:
            self._clients.pop(client_queue, None)

    def broadcast(self, message):
        with self._lock:
            clients = list(self._clients.items())
        for client_queue, loop in clients:
            try:
                loop.call_soon_threadsafe(client_queue.put, message)
            except RuntimeError:
                self.unregister(client_queue)

    @property
    def client_count(self):
        with self._lock:
            return len(self._clients)


class IngestService:
    def __init__(self, config, db, hub, alarms):
        self.config = config
        self.db = db
        self.hub = hub
        self.alarms = alarms
        self.site = str(config.get("site", "gh01"))
        self.expected_devices = tuple(
            str(item) for item in config.get(
                "expected_devices", ["vents", "fans", "pad", "shade", "lights", "fert"]
            ) if str(item)
        )
        broker = config.get("broker", {})
        self.host = str(broker.get("host", "127.0.0.1"))
        self.port = int(broker.get("port", 1883))
        self.command_timeout_s = min(5.0, max(0.1, float(config.get("command_timeout_s", 5))))

        self._connected = False
        self._connect_lock = threading.Lock()
        self._memory_lock = threading.RLock()
        self._latest_env = None
        self._latest_devices = {}
        self._env_seen = False
        self._last_env_mono = None
        self._last_device_mono = {}
        self._last_heartbeat_mono = None
        self._heartbeat = None
        self._started_mono = None
        self._pending_lock = threading.Lock()
        self._pending = {}
        self._started = False
        self.client = None

        self.client = self._create_client(broker)

    def _create_client(self, broker):
        try:
            client = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2,
                client_id="p2-backend-%s" % uuid.uuid4().hex[:10],
            )
        except (AttributeError, TypeError):
            client = mqtt.Client(
                client_id="p2-backend-%s" % uuid.uuid4().hex[:10]
            )
        if broker.get("username"):
            client.username_pw_set(
                str(broker.get("username")), str(broker.get("password", ""))
            )
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        client.reconnect_delay_set(min_delay=1, max_delay=5)
        return client

    def reload_config(self, config):
        broker = config.get("broker", {})
        connection_changed = (
            self.host != str(broker.get("host", "127.0.0.1"))
            or self.port != int(broker.get("port", 1883))
            or self.config.get("broker", {}).get("username") != broker.get("username")
            or self.config.get("broker", {}).get("password") != broker.get("password")
        )
        site_changed = self.site != str(config.get("site", "gh01"))
        self.config = config
        self.site = str(config.get("site", "gh01"))
        self.expected_devices = tuple(str(item) for item in config.get("expected_devices", []) if str(item))
        self.host = str(broker.get("host", "127.0.0.1"))
        self.port = int(broker.get("port", 1883))
        self.command_timeout_s = min(5.0, max(0.1, float(config.get("command_timeout_s", 5))))
        if connection_changed or site_changed:
            self.stop()
            self.client = self._create_client(broker)
            self.start()

    @property
    def connected(self):
        with self._connect_lock:
            return self._connected

    @property
    def latest_env(self):
        with self._memory_lock:
            return None if self._latest_env is None else dict(self._latest_env)

    @property
    def latest_devices(self):
        with self._memory_lock:
            return {name: dict(value) for name, value in self._latest_devices.items()}

    @property
    def env_seen(self):
        with self._memory_lock:
            return self._env_seen

    @property
    def last_env_received_monotonic(self):
        with self._memory_lock:
            return self._last_env_mono

    @property
    def env_age_s(self):
        with self._memory_lock:
            if self._last_env_mono is None:
                if self._started_mono is None:
                    return None
                return max(0.0, time.monotonic() - self._started_mono)
            return max(0.0, time.monotonic() - self._last_env_mono)

    @property
    def last_heartbeat_monotonic(self):
        with self._memory_lock:
            return self._last_heartbeat_mono

    @property
    def heartbeat(self):
        with self._memory_lock:
            return None if self._heartbeat is None else dict(self._heartbeat)

    @property
    def heartbeat_age_s(self):
        with self._memory_lock:
            if self._last_heartbeat_mono is None:
                if self._started_mono is None:
                    return None
                return max(0.0, time.monotonic() - self._started_mono)
            return max(0.0, time.monotonic() - self._last_heartbeat_mono)

    @property
    def edge_online(self):
        with self._memory_lock:
            if self._last_heartbeat_mono is None:
                return False
        age = self.heartbeat_age_s
        return age is not None and age <= float(self.config.get("thresholds", {}).get("edge_timeout_s", 30))

    def device_age_s(self, device):
        with self._memory_lock:
            received = self._last_device_mono.get(device)
            if received is None:
                if self._started_mono is None:
                    return None
                return max(0.0, time.monotonic() - self._started_mono)
            return max(0.0, time.monotonic() - received)

    def _age_from_timestamp(self, value):
        try:
            stamp = datetime.strptime(str(value), TS_FORMAT)
            return max(0.0, (datetime.now() - stamp).total_seconds())
        except (TypeError, ValueError):
            return 0.0

    def _hydrate(self):
        env = self.db.latest_telemetry()
        devices = self.db.latest_devices()
        now = time.monotonic()
        with self._memory_lock:
            self._latest_env = env
            if env is not None:
                self._env_seen = True
                self._last_env_mono = now - self._age_from_timestamp(env.get("ts"))
            self._latest_devices = {item["device"]: item for item in devices}
            for item in devices:
                self._last_device_mono[item["device"]] = now - self._age_from_timestamp(
                    item.get("ts")
                )

    def start(self):
        if self._started:
            return
        self._started_mono = time.monotonic()
        self._hydrate()
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()
        self._started = True

    def stop(self):
        if not self._started and self.client is None:
            return
        self._started = False
        with self._connect_lock:
            self._connected = False
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for future in pending:
            if not future.done():
                try:
                    future.set_exception(BrokerUnavailableError("MQTT client stopped"))
                except concurrent.futures.InvalidStateError:
                    pass
        try:
            self.client.disconnect()
        except Exception:
            pass
        try:
            self.client.loop_stop()
        except Exception:
            pass

    def _on_connect(self, client, userdata, flags, reason_code, *args):
        ok = reason_code == 0 or getattr(reason_code, "value", 1) == 0
        with self._connect_lock:
            self._connected = bool(ok)
        if ok:
            client.subscribe("gh/+/#", qos=0)
            log.info("MQTT connected to %s:%s", self.host, self.port)
        else:
            log.warning("MQTT connection rejected: %s", reason_code)

    def _on_disconnect(self, client, userdata, *args):
        with self._connect_lock:
            self._connected = False
        log.info("MQTT disconnected")

    def _on_message(self, client, userdata, message):
        try:
            payload = json.loads(message.payload.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            log.warning("Ignoring invalid JSON on %s", message.topic)
            return
        if not isinstance(payload, dict):
            return
        try:
            parts = message.topic.split("/")
            if len(parts) < 3 or parts[0] != "gh" or parts[1] != self.site:
                return
            suffix = parts[2:]
            if suffix == ["env"]:
                self._handle_env(payload)
            elif suffix == ["alarm"]:
                self._handle_alarm(payload)
            elif suffix == ["edge", "heartbeat"]:
                self._handle_heartbeat(payload)
            elif len(suffix) == 3 and suffix[0] == "dev" and suffix[2] == "state":
                self._handle_state(suffix[1], payload)
            elif len(suffix) == 3 and suffix[0] == "dev" and suffix[2] == "ack":
                self._handle_ack(payload)
        except Exception:
            # A malformed or temporarily unwritable message must not kill the
            # paho network thread or stop subsequent telemetry.
            log.exception("Failed to process MQTT message on %s", message.topic)

    def _handle_env(self, payload):
        data = {
            key: payload.get(key)
            for key in ("temp", "hum", "lux", "co2", "moist", "solar", "hour")
        }
        data["ts"] = str(payload.get("ts") or iso_now())
        stale = payload.get("stale", [])
        data["stale"] = stale if isinstance(stale, list) else []
        data["safeMode"] = bool(payload.get("safeMode", False))
        self.db.insert_telemetry(data)
        now = time.monotonic()
        with self._memory_lock:
            self._latest_env = data
            self._env_seen = True
            self._last_env_mono = now
        if self.alarms is not None:
            self.alarms.evaluate_env(data)
        self.hub.broadcast({"type": "telemetry", "data": data})

    def _handle_state(self, device, payload):
        if not device:
            return
        if "on" not in payload:
            return
        data = {
            "on": bool(payload.get("on")),
            "source": payload.get("source"),
            "ts": str(payload.get("ts") or iso_now()),
            "runtimeMin": payload.get("runtimeMin"),
        }
        self.db.insert_device_state(device, payload)
        now = time.monotonic()
        with self._memory_lock:
            self._latest_devices[device] = dict(data)
            self._last_device_mono[device] = now
        self.hub.broadcast({"type": "state", "data": {"device": device, **data}})

    def _handle_alarm(self, payload):
        data = {
            "ts": str(payload.get("ts") or iso_now()),
            "level": str(payload.get("level") or "info"),
            "msg": str(payload.get("msg") or ""),
        }
        alarm_id = self.db.insert_alarm(data["ts"], data["level"], data["msg"])
        if alarm_id is None:
            return
        self.hub.broadcast({"type": "alarm", "data": data})
        if self.alarms is not None:
            self.alarms.notify_alarm(alarm_id, data)

    def _handle_heartbeat(self, payload):
        data = dict(payload)
        data["ts"] = str(data.get("ts") or iso_now())
        with self._memory_lock:
            self._heartbeat = data
            self._last_heartbeat_mono = time.monotonic()
        self.hub.broadcast({
            "type": "edge",
            "data": {"online": True, "ageS": 0, "heartbeat": data},
        })

    def _handle_ack(self, payload):
        request_id = payload.get("requestId")
        if not isinstance(request_id, str) or not request_id:
            return
        with self._pending_lock:
            future = self._pending.get(request_id)
        if future is not None and not future.done():
            try:
                future.set_result(dict(payload))
            except concurrent.futures.InvalidStateError:
                pass

    def publish_rules_reload(self):
        if not self.connected or self.client is None:
            return False
        payload = json.dumps({"ts": iso_now()}, ensure_ascii=False)
        info = self.client.publish(
            "gh/%s/edge/rules/reload" % self.site, payload, qos=0, retain=False
        )
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    async def send_command(self, device, action, who="web"):
        if action not in ("on", "off", "toggle"):
            raise ValueError("action must be on, off or toggle")
        if not isinstance(device, str) or not device or len(device) > 128:
            raise ValueError("device must be a non-empty string")
        if any(char in device for char in "/+#\x00"):
            raise ValueError("device contains invalid MQTT characters")

        request_id = uuid.uuid4().hex
        if not self.connected or self.client is None:
            self.db.insert_audit(
                who, "cmd", {"device": device, "action": action, "result": "mqtt_down"}
            )
            raise BrokerUnavailableError("MQTT broker is not connected")

        future = concurrent.futures.Future()
        with self._pending_lock:
            self._pending[request_id] = future
        command = {"requestId": request_id, "action": action, "ttlMs": 5000}
        result = "unknown"
        ack = None
        try:
            info = self.client.publish(
                "gh/%s/dev/%s/cmd" % (self.site, device),
                json.dumps(command, ensure_ascii=False),
                qos=0,
                retain=False,
            )
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                result = "publish_failed"
                raise BrokerUnavailableError("MQTT publish failed")
            try:
                ack = await asyncio.wait_for(
                    asyncio.wrap_future(future), timeout=self.command_timeout_s
                )
                if not isinstance(ack, dict):
                    ack = {}
                result = "ack_ok" if ack.get("ok") else "ack_rejected"
            except asyncio.TimeoutError:
                result = "timeout"
                return None
            on = ack.get("on")
            return {
                "ok": bool(ack.get("ok", False)),
                "requestId": request_id,
                "on": on if isinstance(on, bool) else None,
            }
        except BrokerUnavailableError:
            raise
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            self.db.insert_audit(
                who,
                "cmd",
                {
                    "device": device,
                    "action": action,
                    "requestId": request_id,
                    "result": result,
                    "ok": None if ack is None else bool(ack.get("ok")),
                },
            )
