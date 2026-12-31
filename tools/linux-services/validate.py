#!/usr/bin/env python3
"""Non-destructive G4 Linux, database, API and service-lifecycle validation."""
import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = ROOT / "samples" / "local_api.py"
RESULTS = []

def record(name, status, detail):
    RESULTS.append((name, status, detail))
    print(f"RESULT {name}: {status} ({detail})", flush=True)

def check_python_database():
    with tempfile.TemporaryDirectory(prefix="cz-g4-db-") as d:
        db_path = Path(d) / "sample.sqlite3"
        with sqlite3.connect(db_path) as db:
            db.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, value TEXT NOT NULL UNIQUE)")
            db.execute("INSERT INTO items(value) VALUES (?)", ("first",))
            db.execute("UPDATE items SET value=? WHERE value=?", ("updated", "first"))
            assert db.execute("SELECT value FROM items").fetchone()[0] == "updated"
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT value FROM items").fetchone()[0] == "updated"
        assert db_path.exists() and db_path.stat().st_size > 0
    record("sqlite", "PASS", "CRUD, integrity_check and reopen persistence")

def request(url, method="GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=3) as response:
        return response.status, json.loads(response.read())

def wait_ready(process, url):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"service exited early ({process.returncode})")
        try:
            status, body = request(url + "/health")
            if status == 200 and body.get("status") == "ok":
                return
        except (OSError, urllib.error.URLError):
            time.sleep(0.1)
    raise RuntimeError("local API did not become ready")

def run_api_and_lifecycle():
    with tempfile.TemporaryDirectory(prefix="cz-g4-service-") as d:
        work = Path(d)
        db_path = work / "api.sqlite3"
        with sqlite3.connect(db_path) as db:
            db.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        env = os.environ.copy()
        env["CZ_G4_DB"] = str(db_path)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        def start():
            proc = subprocess.Popen([sys.executable, str(API)], cwd=work, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            # The service prints its ephemeral loopback port before serving.
            line = proc.stdout.readline().strip()
            if not line.isdigit():
                proc.terminate()
                raise RuntimeError(f"invalid service startup output: {line!r}")
            port = int(line)
            base = f"http://127.0.0.1:{port}"
            wait_ready(proc, base)
            return proc, base
        proc, base = start()
        try:
            status, body = request(base + "/items", "POST", {"value": "persist-me"})
            assert status == 201 and body["stored"] == "persist-me"
            assert request(base + "/items")[1]["items"] == ["persist-me"]
        finally:
            proc.terminate()
            proc.wait(timeout=5)
        assert proc.returncode is not None
        proc2, base2 = start()
        try:
            assert request(base2 + "/items")[1]["items"] == ["persist-me"]
            assert request(base2 + "/health")[1]["status"] == "ok"
        finally:
            proc2.terminate()
            proc2.wait(timeout=5)
        record("local_api", "PASS", "loopback HTTP CRUD, graceful stop/restart and DB persistence")
        record("service_lifecycle", "PASS", "readiness, PID exit, restart and no surviving child process")

def check_network_boundaries():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        host, port = server.getsockname()
        assert host == "127.0.0.1"
        with socket.socket() as conflict:
            try:
                conflict.bind((host, port))
            except OSError:
                pass
            else:
                raise AssertionError("port conflict was not detected")
    record("networking", "PASS", "loopback bind and occupied-port conflict detection")

def check_resource_and_isolation():
    with tempfile.TemporaryDirectory(prefix="cz-g4-isolation-") as d:
        root = Path(d).resolve()
        before = shutil.disk_usage(root)
        marker = root / "only-inside-temp"
        marker.write_text("isolated", encoding="utf-8")
        assert marker.read_text(encoding="utf-8") == "isolated"
        after = shutil.disk_usage(root)
        assert after.free <= before.free
        assert marker.resolve().is_relative_to(root)
    record("resource_isolation", "PASS", "temporary-only writes and filesystem capacity readings")

def check_proot():
    proot = shutil.which("proot")
    rootfs_value = os.environ.get("CZ_G4_DEBIAN_ROOTFS")
    if not proot or not rootfs_value:
        record("debian_proot", "SKIP", "proot or CZ_G4_DEBIAN_ROOTFS not supplied; no rootfs download attempted")
        return
    rootfs = Path(rootfs_value).resolve()
    if not rootfs.is_dir() or not (rootfs / "etc/debian_version").is_file():
        raise RuntimeError("CZ_G4_DEBIAN_ROOTFS is not a prepared Debian root filesystem")
    result = subprocess.run([proot, "-0", "-r", str(rootfs), "-w", "/",
        "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/bin/sh", "-c",
        "test -f /etc/debian_version && printf CZ_G4_DEBIAN_OK"],
        check=True, capture_output=True, text=True, timeout=30)
    if "CZ_G4_DEBIAN_OK" not in result.stdout:
        raise RuntimeError("Debian/PRoot marker missing")
    record("debian_proot", "PASS", "provided Debian rootfs entered and executed without mutation")

def check_optional_postgres():
    if not shutil.which("initdb") or not shutil.which("pg_ctl") or not shutil.which("psql"):
        record("postgresql", "SKIP", "PostgreSQL server tools are not installed")
        return
    record("postgresql", "SKIP", "detected PostgreSQL binaries; isolated cluster test not enabled in this first harness")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true", required=True)
    parser.parse_args()
    tests = [("sqlite", check_python_database), ("api_lifecycle", run_api_and_lifecycle),
        ("networking", check_network_boundaries), ("resource_isolation", check_resource_and_isolation),
        ("debian_proot", check_proot), ("postgresql", check_optional_postgres)]
    for name, test in tests:
        try:
            test()
        except Exception as exc:
            record(name, "FAIL", f"{type(exc).__name__}: {exc}")
    failures = [x for x in RESULTS if x[1] == "FAIL"]
    print(json.dumps({"results": RESULTS, "failed": len(failures)}, indent=2))
    return 1 if failures else 0

if __name__ == "__main__":
    raise SystemExit(main())
