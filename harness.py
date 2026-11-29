"""Verify an ntfy release rollback against an isolated persistent cache."""
import argparse
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def request(port, method, endpoint, body=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        conn.request(method, endpoint, body)
        result = conn.getresponse()
        return result.status, result.read()
    finally:
        conn.close()


@contextmanager
def server(binary, db, output):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = db.parent / "empty.yml"
    config.write_text("{}\n")
    with output.open("w") as log:
        process = subprocess.Popen(
            [binary, "serve", "--config", config, "--listen-http", f"127.0.0.1:{port}",
             "--cache-file", db], stdout=log, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 8
            health = None
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    status, _ = request(port, "GET", "/v1/health")
                    if status == 200:
                        health = status
                        break
                except OSError:
                    pass
                time.sleep(0.05)
            yield process, port, health
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def publish(port, body):
    status, raw = request(port, "POST", "/rehearsal", body)
    require(status == 200, f"publish returned {status}")
    return json.loads(raw)["id"]


def cached(port):
    status, raw = request(port, "GET", "/rehearsal/json?poll=1&since=all")
    require(status == 200, f"cache poll returned {status}")
    return {item["id"]: item["message"] for line in raw.splitlines()
            if (item := json.loads(line)).get("event") == "message"}


def database_baseline(path):
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as db:
        return {"integrity_check": db.execute("PRAGMA integrity_check").fetchone()[0],
                "message_schema_version": db.execute(
                    "SELECT version FROM schemaVersion WHERE id=1").fetchone()[0]}


def snapshot(src, dest):
    with sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True) as source:
        with sqlite3.connect(dest) as target:
            source.backup(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("logs", type=Path)
    args = parser.parse_args()
    args.logs.mkdir(parents=True, exist_ok=False)
    binaries = [arg.resolve(strict=True) for arg in (args.old, args.candidate)]
    result = {"binaries": [{
        "version": subprocess.check_output([binary, "--version"], text=True).strip(),
        "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()
    } for binary in binaries]}
    with TemporaryDirectory() as temp:
        main_db, backup, repair = [Path(temp) / name for name in ("cache.db", "backup.db", "repair.db")]
        with server(binaries[0], main_db, args.logs / "01-old.log") as (_, port, health):
            require(health == 200, "old baseline did not become healthy")
            old_id = publish(port, "before-upgrade")
            require(cached(port).get(old_id) == "before-upgrade", "baseline read failed")
        snapshot(main_db, backup)
        result["before_candidate"] = database_baseline(main_db)
        with server(binaries[1], main_db, args.logs / "02-candidate.log") as (_, port, health):
            require(health == 200, "candidate did not become healthy")
            new_id = publish(port, "after-upgrade")
            require(cached(port) == {old_id: "before-upgrade", new_id: "after-upgrade"},
                    "candidate did not cache both expected messages")
        result["after_candidate"] = database_baseline(main_db)
        snapshot(main_db, repair)
        with server(binaries[0], main_db, args.logs / "03-old-unchanged-cache.log") as (proc, _, health):
            result["binary_only_rollback"] = {"healthy": health == 200, "exit": proc.poll()}
        raw_log = (args.logs / "03-old-unchanged-cache.log").read_text()
        require(result["binary_only_rollback"] == {"healthy": False, "exit": 1}
                and "schema version" in raw_log.lower(), "unexpected binary-only rollback result")
        with server(binaries[0], backup, args.logs / "04-old-backup.log") as (_, port, health):
            require(health == 200, "pre-upgrade snapshot did not start")
            result["pre_upgrade_snapshot"] = {
                "healthy": True, "baseline_retained": cached(port).get(old_id) == "before-upgrade",
                "candidate_write_retained": new_id in cached(port),
            }
        with sqlite3.connect(repair) as db:
            db.execute("UPDATE schemaVersion SET version = 16 WHERE id = 1")
        with server(binaries[0], repair, args.logs / "05-old-documented-recovery.log") as (_, port, health):
            require(health == 200, "documented recovery did not start")
            result["documented_recovery_on_copy"] = {
                "healthy": True, "baseline_retained": cached(port).get(old_id) == "before-upgrade",
                "candidate_write_retained": cached(port).get(new_id) == "after-upgrade",
            }
    require(result["before_candidate"] == {"integrity_check": "ok", "message_schema_version": 16},
            "unexpected initial database state")
    require(result["after_candidate"] == {"integrity_check": "ok", "message_schema_version": 17},
            "unexpected upgraded database state")
    require(result["pre_upgrade_snapshot"]["baseline_retained"]
            and not result["pre_upgrade_snapshot"]["candidate_write_retained"]
            and all(result["documented_recovery_on_copy"].values()), "recovery controls failed")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
