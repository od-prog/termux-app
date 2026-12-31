#!/usr/bin/env python3
"""Read-only preflight for optional local AI runtimes and SSH remote development.

No model downloads, cloud fallback, configuration edits, key reads, or remote
connections occur unless --probe-ssh HOST is explicitly supplied.
"""
from __future__ import annotations
import argparse
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

def endpoint_url(value: str, default_port: int) -> str:
    raw = value.strip()
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urllib.parse.urlparse(raw)
    host = parsed.hostname or ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    if not loopback:
        raise ValueError("AI runtime endpoint must resolve to localhost/loopback; remote and cloud endpoints are refused")
    port = parsed.port or default_port
    if not 1 <= port <= 65535:
        raise ValueError("invalid endpoint port")
    display_host = f"[{host}]" if ":" in host else host
    return f"http://{display_host}:{port}"

def local_http_probe(url: str, path: str, timeout: float = 1.5) -> dict:
    request = urllib.request.Request(url.rstrip("/") + path, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(4096)
            return {"status": "reachable", "http_status": response.status,
                    "response_bytes": len(body)}
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        return {"status": "not_running", "reason": type(exc).__name__}

def command_version(name: str, args: list[str]) -> dict:
    path = shutil.which(name)
    if not path:
        return {"available": False}
    try:
        result = subprocess.run([path, *args], capture_output=True, text=True, timeout=4, check=False)
        line = (result.stdout or result.stderr).strip().splitlines()
        return {"available": True, "exit_code": result.returncode,
                "version": line[0][:160] if line else "version output unavailable"}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": True, "error": type(exc).__name__}

def resources() -> dict:
    data = {"cpu_count": os.cpu_count() or 0}
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="ascii", errors="ignore").splitlines():
            if line.startswith(("MemTotal:", "MemAvailable:")):
                key, value = line.split(":", 1)
                data[key.lower()] = int(value.strip().split()[0]) * 1024
    usage = shutil.disk_usage(Path.home())
    data["home_storage_total_bytes"] = usage.total
    data["home_storage_free_bytes"] = usage.free
    return data

def ssh_preflight(alias: str | None, probe: bool) -> dict:
    ssh = command_version("ssh", ["-V"])
    scp = command_version("scp", ["-V"])
    result = {"ssh": ssh, "scp": scp, "connection_attempted": False}
    if not alias:
        return result
    if not ssh.get("available"):
        result["config_status"] = "SKIP: ssh executable unavailable"
        return result
    config = subprocess.run(["ssh", "-G", alias], capture_output=True, text=True, timeout=5, check=False)
    if config.returncode:
        result["config_status"] = "invalid_or_unknown_alias"
        return result
    fields = {}
    for line in config.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0] in ("hostname", "user", "port"):
            fields[parts[0]] = parts[1]
    result["config_status"] = "parsed"
    result["target_config"] = fields
    if probe:
        result["connection_attempted"] = True
        try:
            check = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                "-o", "StrictHostKeyChecking=yes", alias, "printf CZ_REMOTE_OK"],
                capture_output=True, text=True, timeout=8, check=False)
            result["probe_exit_code"] = check.returncode
            result["probe_status"] = "PASS" if check.returncode == 0 and "CZ_REMOTE_OK" in check.stdout else "FAIL"
        except (OSError, subprocess.TimeoutExpired) as exc:
            result["probe_status"] = "FAIL"
            result["probe_error"] = type(exc).__name__
    return result

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ollama-endpoint", default=os.environ.get("OLLAMA_HOST", "127.0.0.1:11434"))
    parser.add_argument("--llama-server-endpoint", default="127.0.0.1:8080")
    parser.add_argument("--ssh-alias", help="parse an existing SSH host alias without connecting")
    parser.add_argument("--probe-ssh", metavar="ALIAS", help="explicitly attempt a batch-mode SSH command")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        ollama_url = endpoint_url(args.ollama_endpoint, 11434)
        llama_url = endpoint_url(args.llama_server_endpoint, 8080)
    except ValueError as exc:
        print(f"Refusing unsafe endpoint: {exc}", file=sys.stderr)
        return 2
    report = {
        "schema": 1,
        "policy": {"inference_mode": "local-only", "cloud_fallback": False,
                   "model_download_attempted": False, "existing_keys_read": False,
                   "configuration_modified": False},
        "resources": resources(),
        "runtimes": {
            "ollama_cli": command_version("ollama", ["--version"]),
            "ollama_local_api": local_http_probe(ollama_url, "/api/version"),
            "llama_server": command_version("llama-server", ["--version"]),
            "llama_server_local_api": local_http_probe(llama_url, "/health"),
        },
        "remote_development": ssh_preflight(args.probe_ssh or args.ssh_alias, bool(args.probe_ssh)),
        "model_load_test": "NOT_RUN: requires an explicit model selection and separate resource approval",
    }
    print(json.dumps(report, indent=2) if args.json else json.dumps(report, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
