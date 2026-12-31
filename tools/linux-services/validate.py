#!/usr/bin/env python3
"""Non-destructive G4 Linux, database, API and service-lifecycle validation."""
from __future__ import annotations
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
            line = proc.stdout.readline().strip()
            if not line.isdigit():
                proc.terminate()
                raise RuntimeError(f"invalid service startup output: {line!r}")
            base = f"http://127.0.0.1:{int(line)}"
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
        proc2, base2 = start()
        try:
            assert request(base2 + "/items")[1]["items"] == ["persist-me"]
            assert request(base2 + "/health")[1]["status"] == "ok"
        finally:
            proc2.terminate()
            proc2.wait(timeout=5)
        record("local_api", "PASS", "loopback HTTP CRUD, graceful stop/restart and DB persistence")
        record("service_lifecycle", "PASS", "readiness, PID exit and restart")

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
        after = shutil.disk_usage(root)
        assert marker.read_text(encoding="utf-8") == "isolated"
        assert after.free <= before.free
        assert marker.resolve().is_relative_to(root)
    record("resource_isolation", "PASS", "temporary-only writes and filesystem capacity readings")

def postgres_bindir():
    for name in ("initdb", "pg_ctl", "psql"):
        found = shutil.which(name)
        if found:
            continue
        pg_config = shutil.which("pg_config")
        if pg_config:
            result = subprocess.run([pg_config, "--bindir"], check=True, capture_output=True, text=True)
            candidate = Path(result.stdout.strip()) / name
            if candidate.is_file():
                return Path(result.stdout.strip())
        return None
    return Path(shutil.which("initdb")).parent

def check_postgresql():
    bindir = postgres_bindir()
    if bindir is None or not all((bindir / n).is_file() for n in ("initdb", "pg_ctl", "psql")):
        record("postgresql", "SKIP", "initdb, pg_ctl and psql server/client binaries unavailable")
        return
    if os.geteuid() == 0:
        record("postgresql", "SKIP", "initdb refuses root; CI and local harness must run as an unprivileged account")
        return
    with tempfile.TemporaryDirectory(prefix="cz-g4-postgres-") as d:
        root = Path(d)
        data = root / "data"
        log = root / "postgres.log"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        initdb = str(bindir / "initdb")
        pg_ctl = str(bindir / "pg_ctl")
        psql = str(bindir / "psql")
        subprocess.run([initdb, "-D", str(data), "--auth-local=trust", "--auth-host=trust",
                        "--no-locale", "--encoding=UTF8"], check=True, capture_output=True, text=True, timeout=60)
        options = f"-h 127.0.0.1 -p {port} -k {root}"
        def start():
            subprocess.run([pg_ctl, "-D", str(data), "-l", str(log), "-o", options, "-w", "start"],
                           check=True, capture_output=True, text=True, timeout=30)
        def stop():
            subprocess.run([pg_ctl, "-D", str(data), "-m", "fast", "-w", "stop"],
                           check=True, capture_output=True, text=True, timeout=30)
        def sql(statement):
            return subprocess.run([psql, "-X", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1",
                "-p", str(port), "-d", "postgres", "-At", "-c", statement],
                check=True, capture_output=True, text=True, timeout=15).stdout.strip()
        started = False
        try:
            start()
            started = True
            sql("CREATE TABLE cz_g4_probe(id integer PRIMARY KEY, value text NOT NULL)")
            sql("INSERT INTO cz_g4_probe VALUES (1, 'persisted')")
            assert sql("SELECT value FROM cz_g4_probe WHERE id=1") == "persisted"
            stop()
            started = False
            start()
            started = True
            assert sql("SELECT value FROM cz_g4_probe WHERE id=1") == "persisted"
            assert sql("SELECT count(*) FROM cz_g4_probe") == "1"
            stop()
            started = False
        finally:
            if started:
                subprocess.run([pg_ctl, "-D", str(data), "-m", "immediate", "-w", "stop"],
                               check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        record("postgresql", "PASS", "temporary initdb cluster, loopback start, SQL CRUD, stop/restart persistence and cleanup")

def check_proot():
    proot = shutil.which("proot")
    rootfs_value = os.environ.get("CZ_G4_DEBIAN_ROOTFS")
    if not proot:
        record("debian_proot", "SKIP", "proot executable unavailable")
        return
    if not rootfs_value:
        record("debian_proot", "SKIP", "CZ_G4_DEBIAN_ROOTFS not supplied")
        return
    rootfs = Path(rootfs_value).resolve()
    if not rootfs.is_dir() or not (rootfs / "etc/debian_version").is_file():
        raise RuntimeError("CZ_G4_DEBIAN_ROOTFS is not a prepared Debian root filesystem")
    marker = rootfs / "tmp" / f"cz-g4-proot-{os.getpid()}"
    before = (rootfs / "etc/debian_version").read_bytes()
    proot_command = (["sudo", "-n", proot] if os.environ.get("CZ_G4_PROOT_SUDO") == "1" else [proot])
    try:
        result = subprocess.run([*proot_command, "-v", "9", "-r", str(rootfs), "-w", "/", "/bin/sh", "-c",
            "test -f /etc/debian_version && printf CZ_G4_DEBIAN_OK"],
            check=False, capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            raise RuntimeError(f"PRoot Debian command failed ({result.returncode}): {result.stderr.strip()}")
        if "CZ_G4_DEBIAN_OK" not in result.stdout:
            raise RuntimeError("Debian/PRoot execution marker missing")
        failed = subprocess.run([*proot_command, "-r", str(rootfs), "-w", "/", "/bin/sh", "-c", "exit 23"],
                                check=False, capture_output=True, text=True, timeout=15)
        if failed.returncode != 23:
            raise RuntimeError(f"PRoot did not propagate command failure (exit {failed.returncode})")
        if (rootfs / "etc/debian_version").read_bytes() != before:
            raise RuntimeError("PRoot test unexpectedly changed Debian release metadata")
    finally:
        if marker.exists():
            marker.unlink()
    record("debian_proot", "PASS", "Debian identity, command execution, exit propagation and rootfs metadata integrity")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true", required=True)
    parser.parse_args()
    tests = [("sqlite", check_python_database), ("api_lifecycle", run_api_and_lifecycle),
        ("networking", check_network_boundaries), ("resource_isolation", check_resource_and_isolation),
        ("debian_proot", check_proot), ("postgresql", check_postgresql)]
    for name, test in tests:
        try:
            test()
        except Exception as exc:
            record(name, "FAIL", f"{type(exc).__name__}: {exc}")
    failures = [item for item in RESULTS if item[1] == "FAIL"]
    print(json.dumps({"results": RESULTS, "failed": len(failures)}, indent=2))
    return 1 if failures else 0

if __name__ == "__main__":
    raise SystemExit(main())
