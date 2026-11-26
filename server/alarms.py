"""Server-side threshold/offline alarms and WeCom webhook delivery."""
import asyncio
import json
import logging
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .db import iso_now


log = logging.getLogger(__name__)


def _threshold(value):
    return format(float(value), "g")


def _numeric(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class AlarmService:
    def __init__(self, config, db, hub):
        self.config = config
        self.db = db
        self.hub = hub
        self.ingest = None
        thresholds = config.get("thresholds", {})
        self.temp_high = float(thresholds.get("temp_high", 34))
        self.hum_high = float(thresholds.get("hum_high", 96))
        self.co2_high = float(thresholds.get("co2_high", 1050))
        self.env_timeout_s = max(1, int(thresholds.get("env_timeout_s", 30)))
        self.edge_timeout_s = max(1, int(thresholds.get("edge_timeout_s", 30)))
        self.device_timeout_s = max(1, int(thresholds.get("device_timeout_s", 900)))
        self.webhook = str(config.get("wecom_webhook", "") or "").strip()
        self.webhook_timeout_s = max(0.1, float(config.get("webhook_timeout_s", 5)))
        self._task = None
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="p2-wecom")
        self._scheduled_lock = threading.Lock()
        self._scheduled = set()
        self._env_offline = False
        self._edge_offline = False
        self._device_offline = set()
        self._stopping = False
        self.push = None

    def set_push(self, push):
        self.push = push

    def reload_config(self, config):
        self.config = config
        thresholds = config.get("thresholds", {})
        self.temp_high = float(thresholds.get("temp_high", 34))
        self.hum_high = float(thresholds.get("hum_high", 96))
        self.co2_high = float(thresholds.get("co2_high", 1050))
        self.env_timeout_s = max(1, int(thresholds.get("env_timeout_s", 30)))
        self.edge_timeout_s = max(1, int(thresholds.get("edge_timeout_s", 30)))
        self.device_timeout_s = max(1, int(thresholds.get("device_timeout_s", 900)))
        self.webhook = str(config.get("wecom_webhook", "") or "").strip()
        self.webhook_timeout_s = max(0.1, float(config.get("webhook_timeout_s", 5)))

    def set_ingest(self, ingest):
        self.ingest = ingest

    def evaluate_env(self, data):
        temp = _numeric(data.get("temp"))
        hum = _numeric(data.get("hum"))
        co2 = _numeric(data.get("co2"))
        if temp is not None and temp >= self.temp_high:
            self.alarm("err", "棚内温度过高（阈值 %s℃）" % _threshold(self.temp_high))
        if hum is not None and hum >= self.hum_high:
            self.alarm("warn", "棚内湿度过高（阈值 %s%%）" % _threshold(self.hum_high))
        if co2 is not None and co2 >= self.co2_high:
            self.alarm(
                "warn", "棚内 CO₂ 浓度过高（阈值 %s ppm）" % _threshold(self.co2_high)
            )

    def alarm(self, level, msg, ts=None):
        """Insert with dedup, broadcast, then asynchronously deliver."""
        stamp = str(ts or iso_now())
        alarm_id = self.db.insert_alarm(stamp, level, msg)
        if alarm_id is None:
            return None
        data = {"ts": stamp, "level": str(level), "msg": str(msg)}
        self.hub.broadcast({"type": "alarm", "data": data})
        self.notify_alarm(alarm_id, data)
        if self.push is not None:
            self.push.notify_alarm(alarm_id, data)
        return alarm_id

    def notify_alarm(self, alarm_id, data):
        if not self.webhook or self._stopping:
            return False
        with self._scheduled_lock:
            if alarm_id in self._scheduled:
                return False
            self._scheduled.add(alarm_id)
        try:
            self._executor.submit(self._push_webhook, alarm_id, dict(data))
        except RuntimeError:
            with self._scheduled_lock:
                self._scheduled.discard(alarm_id)
            return False
        return True

    def _push_webhook(self, alarm_id, data):
        # Exactly one retry after the first failed attempt.
        for attempt in range(2):
            try:
                content = (
                    "### 草莓大棚告警\n"
                    "- 级别：%s\n"
                    "- 内容：%s\n"
                    "- 时间：%s"
                    % (data.get("level", ""), data.get("msg", ""), data.get("ts", ""))
                )
                body = json.dumps(
                    {"msgtype": "markdown", "markdown": {"content": content}},
                    ensure_ascii=False,
                ).encode("utf-8")
                request = urllib.request.Request(
                    self.webhook,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(
                    request, timeout=self.webhook_timeout_s
                ) as response:
                    status = getattr(response, "status", None)
                    if status is None:
                        status = response.getcode()
                    if not 200 <= int(status) < 300:
                        raise OSError("webhook HTTP %s" % status)
                    raw = response.read()
                    result = json.loads(raw.decode("utf-8")) if raw else {}
                    if result.get("errcode") not in (None, 0):
                        raise OSError(
                            "webhook errcode %s: %s"
                            % (result.get("errcode"), result.get("errmsg", ""))
                        )
                try:
                    self.db.mark_alarm_delivered(alarm_id)
                except Exception as exc:
                    # The HTTP delivery already succeeded; retrying it would
                    # duplicate the notification.
                    log.error("Failed to mark alarm %s delivered: %s", alarm_id, exc)
                    return False
                return True
            except Exception as exc:
                log.warning(
                    "WeCom webhook attempt %s/2 failed for alarm %s: %s",
                    attempt + 1,
                    alarm_id,
                    exc,
                )
        return False

    async def _monitor(self):
        while not self._stopping:
            await asyncio.sleep(5)
            try:
                self._check_offline()
            except Exception:
                log.exception("Offline alarm monitor iteration failed")

    def _check_offline(self):
        if self.ingest is None:
            return
        edge_age = self.ingest.heartbeat_age_s
        if edge_age is not None and edge_age > self.edge_timeout_s:
            if not self._edge_offline:
                self.alarm("err", "边缘心跳离线（超过 %s 秒未更新）" % self.edge_timeout_s)
                self._edge_offline = True
                self.hub.broadcast({
                    "type": "edge",
                    "data": {"online": False, "ageS": edge_age, "heartbeat": self.ingest.heartbeat},
                })
        elif self._edge_offline:
            self.alarm("info", "边缘心跳已恢复")
            self._edge_offline = False
            self.hub.broadcast({
                "type": "edge",
                "data": {"online": True, "ageS": edge_age or 0, "heartbeat": self.ingest.heartbeat},
            })

        age = self.ingest.env_age_s
        if age is not None and age > self.env_timeout_s:
            if not self._env_offline:
                self.alarm(
                    "err",
                    "环境遥测离线（超过 %s 秒未更新）" % self.env_timeout_s,
                )
                self._env_offline = True
        elif self._env_offline:
            self.alarm("info", "环境遥测已恢复")
            self._env_offline = False

        for device in self.ingest.expected_devices:
            age = self.ingest.device_age_s(device)
            if age is not None and age > self.device_timeout_s:
                if device not in self._device_offline:
                    self.alarm(
                        "warn",
                        "设备状态离线（超过 %s 分钟未更新）：%s"
                        % (self.device_timeout_s // 60, device),
                    )
                    self._device_offline.add(device)
            elif device in self._device_offline:
                self.alarm("info", "设备状态已恢复：%s" % device)
                self._device_offline.discard(device)

    def start(self):
        if self._task is None:
            self._stopping = False
            self._task = asyncio.create_task(self._monitor())

    async def stop(self):
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._executor.shutdown(wait=True)
