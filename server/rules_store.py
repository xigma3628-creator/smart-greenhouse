"""Atomic storage of the edge-compatible rule array."""
import json
import os
import shutil
import tempfile
import threading
from pathlib import Path


class RuleValidationError(ValueError):
    pass


class RulesStore:
    def __init__(self, data_path, default_path, db, publish_reload):
        self.path = Path(data_path)
        self.default_path = Path(default_path)
        self.db = db
        self.publish_reload = publish_reload
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            if not self.default_path.is_file():
                raise FileNotFoundError(
                    "default rules not found: %s" % self.default_path
                )
            shutil.copyfile(str(self.default_path), str(self.path))

    @staticmethod
    def validate(rules):
        if not isinstance(rules, list) or not rules:
            raise RuleValidationError("rules must be a non-empty list")
        seen = set()
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                raise RuleValidationError("rule %s must be an object" % index)
            rule_id = rule.get("id")
            if not isinstance(rule_id, str) or not rule_id.strip():
                raise RuleValidationError("rule %s id must be a non-empty string" % index)
            if rule_id in seen:
                raise RuleValidationError("duplicate rule id: %s" % rule_id)
            seen.add(rule_id)
            if not isinstance(rule.get("when"), list):
                raise RuleValidationError("rule %s when must be a list" % rule_id)
            for index, condition in enumerate(rule["when"]):
                if not isinstance(condition, dict):
                    raise RuleValidationError(
                        "rule %s condition %s must be an object" % (rule_id, index)
                    )
                if not isinstance(condition.get("point"), str) or not condition["point"]:
                    raise RuleValidationError(
                        "rule %s condition %s point must be a non-empty string"
                        % (rule_id, index)
                    )
                if "onAbove" not in condition and "onBelow" not in condition:
                    raise RuleValidationError(
                        "rule %s condition %s needs onAbove or onBelow"
                        % (rule_id, index)
                    )
                for key in ("onAbove", "offBelow", "onBelow", "offAbove"):
                    if key in condition and (
                        isinstance(condition[key], bool)
                        or not isinstance(condition[key], (int, float))
                    ):
                        raise RuleValidationError(
                            "rule %s condition %s %s must be numeric"
                            % (rule_id, index, key)
                        )
            if not isinstance(rule.get("actions"), dict):
                raise RuleValidationError("rule %s actions must be an object" % rule_id)
            for device, value in rule["actions"].items():
                if not isinstance(device, str) or not device:
                    raise RuleValidationError("rule %s action device must be a string" % rule_id)
                if device == "fertMin":
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                        raise RuleValidationError("rule %s fertMin must be positive" % rule_id)
                elif not isinstance(value, bool):
                    raise RuleValidationError(
                        "rule %s action %s must be boolean" % (rule_id, device)
                    )
            if "enabled" in rule and not isinstance(rule["enabled"], bool):
                raise RuleValidationError("rule %s enabled must be boolean" % rule_id)
            if "priority" in rule and (
                isinstance(rule["priority"], bool)
                or not isinstance(rule["priority"], (int, float))
            ):
                raise RuleValidationError("rule %s priority must be numeric" % rule_id)
        return rules

    def list(self):
        with self._lock:
            with self.path.open("r", encoding="utf-8") as handle:
                rules = json.load(handle)
        return self.validate(rules)

    def update(self, rules, who="web"):
        self.validate(rules)
        with self._lock:
            temporary_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=str(self.path.parent),
                    prefix=".rules-",
                    suffix=".tmp",
                    delete=False,
                ) as handle:
                    temporary_path = handle.name
                    json.dump(rules, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary_path, str(self.path))
                temporary_path = None
            finally:
                if temporary_path is not None:
                    try:
                        os.unlink(temporary_path)
                    except FileNotFoundError:
                        pass

            published = False
            try:
                published = bool(self.publish_reload())
            except Exception:
                # Saving the rule is independent of broker availability.  The
                # caller can retry the save after the broker reconnects.
                published = False
            self.db.insert_audit(
                who,
                "rules.update",
                {"count": len(rules), "reloadPublished": published},
            )
            return rules
