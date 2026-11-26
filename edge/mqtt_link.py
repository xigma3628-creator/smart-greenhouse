"""MQTT 连接封装：断线重连、断网落库、恢复补发"""
import json
import paho.mqtt.client as mqtt


class MqttLink:
    def __init__(self, cfg, client_id, on_message, store, on_connected=None):
        self.store = store
        self.connected = False
        self.on_connected = on_connected
        self._on_message = on_message
        try:
            # paho-mqtt 2.x
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        except (AttributeError, TypeError):
            self.client = mqtt.Client(client_id=client_id)
        if cfg.get("username"):
            self.client.username_pw_set(cfg["username"], cfg.get("password", ""))
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_msg
        self.client.reconnect_delay_set(1, 5)
        self.host = cfg.get("host", "127.0.0.1")
        self.port = int(cfg.get("port", 1883))

    def start(self):
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, *args):
        ok = (reason_code == 0) or (getattr(reason_code, "value", 1) == 0)
        self.connected = bool(ok)
        if ok and self.on_connected:
            self.on_connected()

    def _on_disconnect(self, client, userdata, *args):
        self.connected = False

    def _on_msg(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8") or "{}")
        except ValueError:
            payload = {}
        self._on_message(msg.topic, payload)

    def subscribe(self, topic):
        self.client.subscribe(topic, qos=0)

    def publish_json(self, topic, obj, retain=False):
        if not self.connected:
            self.store.add(topic, obj, retain)
            return False
        info = self.client.publish(
            topic, json.dumps(obj, ensure_ascii=False), qos=0, retain=retain
        )
        ok = info.rc == 0
        if not ok:
            self.store.add(topic, obj, retain)
        return ok

    def flush(self):
        return self.store.flush(self.publish_json)

    def stop(self):
        try:
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:
            pass