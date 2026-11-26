#!/usr/bin/env python3
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
ARCHIVE = ROOT / "阶段包/证据-P3/p3-backup.zip"
TARGET = ROOT / "阶段包/证据-P3/cross-drive-check"
MEMBERS = {
    "config": ("config.yaml", "server.yaml"),
    "rules": ("rules.json", "rules.json"),
    "database": ("database.sqlite", "database.sqlite"),
    "edge_config": ("edge-config.yaml", "edge.yaml"),
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if TARGET.exists():
        shutil.rmtree(TARGET)
    with tempfile.TemporaryDirectory(prefix="greenhouse-cross-drive-") as temp:
        temp_drive = Path(temp).drive.upper()
        target_drive = TARGET.drive.upper()
        if not temp_drive or not target_drive or temp_drive == target_drive:
            raise RuntimeError("cross-drive check requires different temp and target drives")
        command = [
            sys.executable, "-m", "server.backup",
            "--config", str(TARGET / "server.yaml"),
            "--rules", str(TARGET / "rules.json"),
            "--db", str(TARGET / "database.sqlite"),
            "--edge-config", str(TARGET / "edge.yaml"),
            "restore", str(ARCHIVE),
        ]
        subprocess.run(command, cwd=str(ROOT), check=True)
        with zipfile.ZipFile(ARCHIVE) as archive:
            checks = {}
            for key, (member, restored_name) in MEMBERS.items():
                restored = TARGET / restored_name
                expected = hashlib.sha256(archive.read(member)).hexdigest()
                actual = digest(restored)
                if expected != actual:
                    raise RuntimeError("restored bytes differ for " + key)
                checks[key] = {"sha256": actual, "byte_equal": True}
        database = sqlite3.connect(str(TARGET / "database.sqlite"))
        try:
            integrity = database.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            database.close()
        if integrity != "ok":
            raise RuntimeError("SQLite integrity_check failed: " + str(integrity))
        print("CROSS_DRIVE_RESTORE_OK " + json.dumps({
            "temp_drive": temp_drive,
            "target_drive": target_drive,
            "members": checks,
            "integrity_check": integrity,
        }, ensure_ascii=False))
    shutil.rmtree(TARGET)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("CROSS_DRIVE_RESTORE_FAIL " + str(exc), file=sys.stderr)
        sys.exit(1)
