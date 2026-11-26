"""Validation and atomic persistence for imported server configuration."""
import copy
import math
import os
import tempfile
from pathlib import Path

import yaml

if __package__:
    from .rules_store import RuleValidationError, RulesStore
else:
    from rules_store import RuleValidationError, RulesStore


class ConfigValidationError(ValueError):
    pass


def _number(value, name, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigValidationError("%s must be numeric" % name)
    if not math.isfinite(float(value)):
        raise ConfigValidationError("%s must be finite" % name)
    if minimum is not None and value < minimum:
        raise ConfigValidationError("%s must be >= %s" % (name, minimum))
    if maximum is not None and value > maximum:
        raise ConfigValidationError("%s must be <= %s" % (name, maximum))
    return value


def validate_document(document, current=None):
    if not isinstance(document, dict):
        raise ConfigValidationError("configuration root must be an object")
    if document.get("schemaVersion", 1) != 1:
        raise ConfigValidationError("unsupported schemaVersion")
    allowed = {
        "schemaVersion", "site", "broker", "wecom_webhook", "expected_devices",
        "thresholds", "alarm_dedup_s", "webhook_timeout_s", "command_timeout_s", "rules",
    }
    unknown = sorted(set(document) - allowed)
    if unknown:
        raise ConfigValidationError("unsupported configuration fields: %s" % ",".join(unknown))
    current = current or {}
    site = document.get("site", current.get("site", "gh01"))
    if not isinstance(site, str) or not site or len(site) > 128:
        raise ConfigValidationError("site must contain 1..128 characters")
    if any(char in site for char in "/+#\x00"):
        raise ConfigValidationError("site contains invalid MQTT characters")

    broker = copy.deepcopy(document.get("broker", current.get("broker", {})))
    if not isinstance(broker, dict):
        raise ConfigValidationError("broker must be an object")
    host = broker.get("host", "127.0.0.1")
    if not isinstance(host, str) or not host or len(host) > 255:
        raise ConfigValidationError("broker.host must be a non-empty string")
    broker["host"] = host
    broker["port"] = int(_number(broker.get("port", 1883), "broker.port", 1, 65535))
    for key in ("username", "password"):
        value = broker.get(key, "")
        if not isinstance(value, str):
            raise ConfigValidationError("broker.%s must be a string" % key)
        if value == "***":
            broker[key] = str((current.get("broker") or {}).get(key, ""))
        broker[key] = value

    webhook = document.get("wecom_webhook", current.get("wecom_webhook", ""))
    if not isinstance(webhook, str):
        raise ConfigValidationError("wecom_webhook must be a string")
    if webhook == "***":
        webhook = str(current.get("wecom_webhook", ""))

    devices = document.get("expected_devices", current.get("expected_devices", [
        "vents", "fans", "pad", "shade", "lights", "fert",
    ]))
    if not isinstance(devices, list) or not devices:
        raise ConfigValidationError("expected_devices must be a non-empty list")
    if any(not isinstance(item, str) or not item or any(c in item for c in "/+#\x00") for item in devices):
        raise ConfigValidationError("expected_devices contains an invalid device")
    if len(set(devices)) != len(devices):
        raise ConfigValidationError("expected_devices must not contain duplicates")

    thresholds = copy.deepcopy(document.get("thresholds", current.get("thresholds", {})))
    if not isinstance(thresholds, dict):
        raise ConfigValidationError("thresholds must be an object")
    limits = {
        "temp_high": (-50, 100), "hum_high": (0, 100), "co2_high": (0, 10000),
        "env_timeout_s": (1, 86400), "edge_timeout_s": (1, 86400), "device_timeout_s": (1, 604800),
    }
    for key, bounds in limits.items():
        thresholds[key] = _number(thresholds.get(key, {
            "temp_high": 34, "hum_high": 96, "co2_high": 1050,
            "env_timeout_s": 30, "edge_timeout_s": 30, "device_timeout_s": 900,
        }[key]), "thresholds.%s" % key, *bounds)

    rules = document.get("rules", current.get("rules"))
    if rules is not None:
        try:
            RulesStore.validate(rules)
        except RuleValidationError as exc:
            raise ConfigValidationError(str(exc)) from exc

    return {
        "site": site,
        "broker": broker,
        "wecom_webhook": webhook,
        "expected_devices": devices,
        "thresholds": thresholds,
        "alarm_dedup_s": int(_number(document.get("alarm_dedup_s", current.get("alarm_dedup_s", 600)), "alarm_dedup_s", 0, 604800)),
        "webhook_timeout_s": _number(document.get("webhook_timeout_s", current.get("webhook_timeout_s", 5)), "webhook_timeout_s", 0.1, 60),
        "command_timeout_s": _number(document.get("command_timeout_s", current.get("command_timeout_s", 5)), "command_timeout_s", 0.1, 5),
        "rules": copy.deepcopy(rules),
    }


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=str(path.parent), prefix=".%s-" % path.name, suffix=".tmp", delete=False) as handle:
            temporary = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, str(path))
        temporary = None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


class ConfigStore:
    def __init__(self, path, config):
        self.path = Path(path)
        self.config = config

    def export_document(self, rules):
        broker = copy.deepcopy(self.config.get("broker", {}))
        broker["password"] = "***" if broker.get("password") else ""
        return {
            "schemaVersion": 1,
            "site": self.config.get("site"),
            "broker": broker,
            "wecom_webhook": "***" if self.config.get("wecom_webhook") else "",
            "expected_devices": list(self.config.get("expected_devices", [])),
            "thresholds": copy.deepcopy(self.config.get("thresholds", {})),
            "alarm_dedup_s": self.config.get("alarm_dedup_s", 600),
            "webhook_timeout_s": self.config.get("webhook_timeout_s", 5),
            "command_timeout_s": self.config.get("command_timeout_s", 5),
            "rules": rules,
        }

    def import_document(self, document):
        validated = validate_document(document, self.config)
        with self.path.open("r", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
        if not isinstance(raw, dict):
            raise ConfigValidationError("configuration file root must be an object")
        updated = copy.deepcopy(raw)
        for key, value in validated.items():
            if key != "rules":
                updated[key] = value
        content = yaml.safe_dump(updated, allow_unicode=True, sort_keys=False)
        atomic_write(self.path, content)
        return validated
