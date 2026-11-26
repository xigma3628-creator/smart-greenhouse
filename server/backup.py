"""P3 configuration/database backup and restore.

Run with the server stopped when importing a full archive:
    python server/backup.py export --output backups/gh01.zip
    python server/backup.py import backups/gh01.zip
    python server/backup.py restore backups/gh01.zip
"""
import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

import yaml

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

if __package__:
    from .config_store import ConfigValidationError, validate_document
    from .rules_store import RulesStore, RuleValidationError
else:
    from config_store import ConfigValidationError, validate_document
    from rules_store import RulesStore, RuleValidationError

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = "manifest.json"
FILES = {
    "config": "config.yaml",
    "rules": "rules.json",
    "database": "database.sqlite",
    "edge_config": "edge-config.yaml",
}


def load_yaml(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        value = yaml.safe_load(handle)
    if not isinstance(value, dict):
        raise ValueError("configuration root must be an object: %s" % path)
    return value


def database_snapshot(source, target):
    source = Path(source).resolve()
    if not source.is_file():
        raise FileNotFoundError("database not found: %s" % source)
    with sqlite3.connect(str(source)) as src, sqlite3.connect(str(target)) as dst:
        src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise ValueError("database integrity_check failed: %s" % result)


def export(args):
    output = Path(args.output)
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    config = load_yaml(args.config)
    rules = json.loads(Path(args.rules).read_text(encoding="utf-8"))
    RulesStore.validate(rules)
    database = Path(args.db) if args.db else ROOT / str(config.get("db_path", "server/data/p2.db"))
    if not database.is_absolute():
        database = ROOT / database
    with tempfile.TemporaryDirectory(prefix="greenhouse-backup-") as temp:
        temp = Path(temp)
        database_snapshot(database, temp / FILES["database"])
        manifest = {
            "format": "greenhouse-p3-backup",
            "version": 1,
            "createdAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "files": FILES,
        }
        with zipfile.ZipFile(str(output), "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2))
            archive.write(str(args.config), FILES["config"])
            archive.write(str(args.rules), FILES["rules"])
            archive.write(str(temp / FILES["database"]), FILES["database"])
            if args.edge_config:
                archive.write(str(args.edge_config), FILES["edge_config"])
        try:
            os.chmod(str(output), 0o600)
        except OSError:
            pass
    print(json.dumps({"ok": True, "output": str(output), "bytes": output.stat().st_size}, ensure_ascii=False))


def validate_archive(path, temp):
    with zipfile.ZipFile(str(path)) as archive:
        names = set(archive.namelist())
        required = {MANIFEST, FILES["config"], FILES["rules"], FILES["database"]}
        missing = required - names
        if missing:
            raise ValueError("backup is missing: %s" % ",".join(sorted(missing)))
        if archive.getinfo(MANIFEST).file_size > 1024 * 1024:
            raise ValueError("backup manifest is too large")
        manifest = json.loads(archive.read(MANIFEST).decode("utf-8"))
        if manifest.get("format") != "greenhouse-p3-backup" or manifest.get("version") != 1:
            raise ValueError("unsupported backup format")
        for key in ("config", "rules", "database"):
            info = archive.getinfo(FILES[key])
            limit = 1024 * 1024 * 1024 if key == "database" else 16 * 1024 * 1024
            if info.file_size > limit:
                raise ValueError("backup member is too large: %s" % FILES[key])
            with archive.open(info) as source, (temp / FILES[key]).open("wb") as target:
                shutil.copyfileobj(source, target)
        if FILES["edge_config"] in names:
            archive.extract(FILES["edge_config"], str(temp))
    config = load_yaml(temp / FILES["config"])
    document = {key: config[key] for key in (
        "site", "broker", "wecom_webhook", "expected_devices", "thresholds",
        "alarm_dedup_s", "webhook_timeout_s", "command_timeout_s",
    ) if key in config}
    validate_document(document, config)
    rules = json.loads((temp / FILES["rules"]).read_text(encoding="utf-8"))
    RulesStore.validate(rules)
    with sqlite3.connect(str(temp / FILES["database"])) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("backup database failed integrity_check")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required_tables = {"telemetry", "device_state", "alarms", "daily", "audit"}
        if not required_tables.issubset(tables):
            raise ValueError("backup database is missing required tables")
    if (temp / FILES["edge_config"]).exists():
        load_yaml(temp / FILES["edge_config"])
    return config


def restore(args):
    source = Path(args.archive)
    if not source.is_absolute():
        source = ROOT / source
    config_path = Path(args.config)
    rules_path = Path(args.rules)
    database_path = Path(args.db) if args.db else None
    edge_path = Path(args.edge_config) if args.edge_config else None
    if not config_path.is_absolute():
        config_path = ROOT / config_path
    if not rules_path.is_absolute():
        rules_path = ROOT / rules_path
    if edge_path is not None and not edge_path.is_absolute():
        edge_path = ROOT / edge_path
    with tempfile.TemporaryDirectory(prefix="greenhouse-restore-") as temp:
        temp = Path(temp)
        config = validate_archive(source, temp)
        if database_path is None:
            database_path = ROOT / str(config.get("db_path", "server/data/p2.db"))
        targets = {
            "config": config_path.resolve(),
            "rules": rules_path.resolve(),
            "database": database_path.resolve(),
        }
        if edge_path is not None and (temp / FILES["edge_config"]).exists():
            targets["edge_config"] = edge_path.resolve()
        if len(set(targets.values())) != len(targets):
            raise ValueError("restore targets must be distinct")
        staging = []
        replaced = []
        try:
            for key, target in targets.items():
                target.parent.mkdir(parents=True, exist_ok=True)
                context = tempfile.TemporaryDirectory(
                    prefix=".greenhouse-restore-", dir=str(target.parent)
                )
                staging.append(context)
                work = Path(context.name)
                saved = None
                if target.exists():
                    saved = work / "previous"
                    shutil.copy2(str(target), str(saved))
                if key == "database":
                    for suffix in ("-wal", "-shm"):
                        sidecar = Path(str(target) + suffix)
                        if sidecar.exists():
                            saved_sidecar = work / ("database" + suffix + ".previous")
                            shutil.copy2(str(sidecar), str(saved_sidecar))
                            sidecar.unlink()
                            replaced.append(("database" + suffix, saved_sidecar, sidecar, work))
                staged = work / "next"
                shutil.copy2(str(temp / FILES[key]), str(staged))
                with staged.open("r+b") as handle:
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(str(staged), str(target))
                replaced.append((key, saved, target, work))
        except Exception:
            for key, saved, target, work in reversed(replaced):
                if target.exists():
                    os.replace(str(target), str(work / (key + ".failed")))
                if saved is not None and saved.exists():
                    restored = work / (key + ".restored")
                    shutil.copy2(str(saved), str(restored))
                    os.replace(str(restored), str(target))
            raise
        finally:
            for context in staging:
                context.cleanup()
    print(json.dumps({"ok": True, "restored": {key: str(value) for key, value in targets.items()}}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(ROOT / "server/config.yaml"))
    parser.add_argument("--rules", default=str(ROOT / "server/data/rules.json"))
    parser.add_argument("--db", default=None)
    parser.add_argument("--edge-config", default=None)
    commands = parser.add_subparsers(dest="command", required=True)
    export_parser = commands.add_parser("export")
    export_parser.add_argument("--output", required=True)
    export_parser.set_defaults(func=export)
    for name in ("import", "restore"):
        command = commands.add_parser(name)
        command.add_argument("archive")
        command.set_defaults(func=restore)
    args = parser.parse_args()
    try:
        args.func(args)
    except (OSError, ValueError, ConfigValidationError, RuleValidationError, zipfile.BadZipFile, sqlite3.Error) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
