#!/usr/bin/env python3
"""Read-only preflight for optional local AI runtimes and SSH remote development.

No model downloads, cloud fallback, configuration edits, key reads, or remote
connections occur unless --probe-ssh HOST is explicitly supplied.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import http.client
import os
from pathlib import Path
import shutil
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from threading import Event, Timer


def endpoint_url(value: str, default_port: int) -> str:
    raw = value.strip()
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme and parsed.scheme.lower() != "http":
        raise ValueError("AI runtime endpoint must use plain HTTP; HTTPS and other schemes are not supported")
    host = parsed.hostname or ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ValueError("AI runtime endpoint must use a numeric loopback address; hostnames and remote endpoints are refused")
    port = parsed.port if parsed.port is not None else default_port
    if not 1 <= port <= 65535:
        raise ValueError("invalid endpoint port")
    display_host = f"[{host}]" if ":" in host else host
    return f"http://{display_host}:{port}"


class _DeadlineHTTPConnection(http.client.HTTPConnection):
    """HTTP connection whose socket is forcibly closed at an absolute deadline."""

    def __init__(self, host, *, deadline: float, socket_holder: dict, **kwargs):
        super().__init__(host, **kwargs)
        self._deadline = deadline
        self._socket_holder = socket_holder

    def connect(self):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("HTTP probe total deadline exceeded")
        self.timeout = remaining
        super().connect()
        self._socket_holder["socket"] = self.sock
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            self.sock.close()
            raise TimeoutError("HTTP probe total deadline exceeded")
        self.sock.settimeout(remaining)


class _DeadlineHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, deadline: float, socket_holder: dict):
        super().__init__()
        self.deadline = deadline
        self.socket_holder = socket_holder

    def http_open(self, request):
        return self.do_open(
            lambda host, **kwargs: _DeadlineHTTPConnection(
                host, deadline=self.deadline,
                socket_holder=self.socket_holder, **kwargs
            ),
            request,
        )


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect from a supposedly loopback-only probe."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_response_body(
    response, body: bytearray, limit: int, deadline: float, expired: Event
) -> None:
    """Append up to limit bytes to body, enforcing one deadline across reads.

    The caller owns body so that bytes already read survive an exception.
    """
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None) or getattr(fp, "_sock", None)
    while len(body) < limit:
        remaining = deadline - time.monotonic()
        if expired.is_set() or remaining <= 0:
            raise TimeoutError("HTTP probe total deadline exceeded")
        if sock is not None:
            sock.settimeout(remaining)
        # One-byte reads let us refresh the socket timeout against the same
        # absolute deadline even when a peer trickles a response very slowly.
        chunk = response.read(1)
        if not chunk:
            # The deadline timer shuts the socket down, which reads as a clean
            # EOF. Do not mistake that for a complete response.
            if expired.is_set() or time.monotonic() >= deadline:
                raise TimeoutError("HTTP probe total deadline exceeded")
            remaining_length = getattr(response, "length", None)
            if remaining_length is None:
                headers = getattr(response, "headers", None)
                declared = headers.get("Content-Length") if headers is not None else None
                if declared is not None:
                    try:
                        remaining_length = max(0, int(declared) - len(body))
                    except (TypeError, ValueError):
                        remaining_length = None
            if isinstance(remaining_length, int) and remaining_length > 0:
                raise http.client.IncompleteRead(b"", remaining_length)
            break
        body.extend(chunk)


def local_http_probe(url: str, path: str, timeout: float = 1.5) -> dict:
    deadline = time.monotonic() + timeout
    request = urllib.request.Request(
        url.rstrip("/") + path, headers={"Accept": "application/json"}
    )
    # Ignore HTTP(S)_PROXY and related environment settings. Redirects are
    # refused rather than risking a hop from loopback to a remote host.
    socket_holder = {}
    expired = Event()
    body = bytearray()
    def abort_at_deadline():
        expired.set()
        active_socket = socket_holder.get("socket")
        if active_socket is not None:
            try:
                active_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                active_socket.close()
            except OSError:
                pass

    deadline_timer = Timer(timeout, abort_at_deadline)
    deadline_timer.daemon = True
    deadline_timer.start()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _RejectRedirects(),
        _DeadlineHTTPHandler(deadline, socket_holder),
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            try:
                _read_response_body(response, body, 4096, deadline, expired)
            except (http.client.HTTPException, OSError, TimeoutError, ValueError) as exc:
                # Count bytes from earlier reads as well as any carried by
                # IncompleteRead.
                body.extend(getattr(exc, "partial", b""))
                return {
                    "status": "reachable",
                    "http_status": response.status,
                    "response_bytes": len(body),
                    "body_read_error": True,
                    "reason": type(exc).__name__,
                }
            return {
                "status": "reachable",
                "http_status": response.status,
                "response_bytes": len(body),
            }
    except urllib.error.HTTPError as exc:
        # HTTPError is also a URLError: preserve server responses such as 404
        # and 503 instead of misreporting a listening endpoint as stopped.
        body_read_error = False
        try:
            _read_response_body(exc, body, 4096, deadline, expired)
        except (http.client.HTTPException, OSError, TimeoutError, ValueError):
            # The endpoint is still reachable even if its error body is
            # truncated or stalls; preserve the HTTP status for diagnosis.
            body_read_error = True
        finally:
            try:
                exc.close()
            except (http.client.HTTPException, OSError, TimeoutError):
                body_read_error = True
        return {
            "status": "reachable",
            "http_status": exc.code,
            "response_bytes": len(body),
            "redirect_refused": 300 <= exc.code < 400,
            "body_read_error": body_read_error,
        }
    except (http.client.HTTPException, OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
        return {"status": "not_running", "reason": type(exc).__name__}
    finally:
        deadline_timer.cancel()


COMMAND_OUTPUT_LIMIT = 64 * 1024


class _OutputLimitExceeded(Exception):
    pass


def _run_bounded_command(command: list[str], env: dict[str, str] | None,
                         timeout: float, output_limit: int = COMMAND_OUTPUT_LIMIT):
    """Run a command while bounding combined stdout/stderr in memory."""
    from threading import Thread
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    output = bytearray()
    lock = __import__("threading").Lock()
    overflow = Event()

    def drain(pipe):
        while True:
            chunk = pipe.read(4096)
            if not chunk:
                return
            with lock:
                remaining = output_limit - len(output)
                if len(chunk) > remaining:
                    if remaining > 0:
                        output.extend(chunk[:remaining])
                    overflow.set()
                    try:
                        process.kill()
                    except OSError:
                        pass
                    return
                output.extend(chunk)

    readers = [
        Thread(target=drain, args=(process.stdout,), daemon=True),
        Thread(target=drain, args=(process.stderr,), daemon=True),
    ]
    for reader in readers:
        reader.start()
    try:
        return_code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        for reader in readers:
            reader.join(timeout=2)
        for pipe in (process.stdout, process.stderr):
            if pipe:
                pipe.close()
    if overflow.is_set():
        raise _OutputLimitExceeded()
    return return_code, bytes(output)


def command_version(name: str, args: list[str], env: dict[str, str] | None = None) -> dict:
    path = shutil.which(name)
    if not path:
        return {"available": False}
    try:
        return_code, output = _run_bounded_command([path, *args], env, timeout=4)
        lines = output.decode("utf-8", errors="replace").strip().splitlines()
        return {
            "available": True,
            "exit_code": return_code,
            "version": lines[0][:160] if lines else "version output unavailable",
        }
    except (OSError, subprocess.TimeoutExpired, _OutputLimitExceeded) as exc:
        return {"available": True, "error": type(exc).__name__}


def resources() -> dict:
    # Resource observations are best-effort: restricted containers and
    # sandboxed environments must still receive the runtime/SSH preflight.
    data = {
        "cpu_count": os.cpu_count() or 0,
        "memory_status": "unavailable",
        "home_storage_status": "unavailable",
    }
    meminfo = Path("/proc/meminfo")
    try:
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith(("MemTotal:", "MemAvailable:")):
                    key, value = line.split(":", 1)
                    data[key.lower()] = int(value.strip().split()[0]) * 1024
            if "memtotal" in data or "memavailable" in data:
                data["memory_status"] = "available"
    except (OSError, UnicodeError, ValueError, IndexError):
        pass
    try:
        home = Path.home()
        usage = shutil.disk_usage(home)
        data["home_storage_total_bytes"] = usage.total
        data["home_storage_free_bytes"] = usage.free
        data["home_storage_status"] = "available"
    except (OSError, RuntimeError, ValueError):
        pass
    return data


def _ssh_pattern_match(alias: str, pattern: str) -> bool:
    expression = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    # OpenSSH Host patterns are case-sensitive.
    return re.fullmatch(expression, alias) is not None


def _host_patterns_match(patterns: list[str], alias: str) -> bool:
    positive = [p for p in patterns if not p.startswith("!")]
    negative = [p[1:] for p in patterns if p.startswith("!")]
    if not positive or any(_ssh_pattern_match(alias, p) for p in negative):
        return False
    return any(_ssh_pattern_match(alias, p) for p in positive)


def parse_ssh_alias(alias: str, config_path: Path | None = None) -> dict:
    """Parse a deliberately small SSH config subset; refuse unknown directives."""
    if (not alias or alias.startswith("-")
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", alias)):
        return {"config_status": "invalid_alias"}
    try:
        path = config_path if config_path is not None else Path.home() / ".ssh" / "config"
        # SSH config is untrusted input. Refuse symlinks so a config path
        # cannot redirect this parser into a private key or another file.
        if path.is_symlink():
            return {"config_status": "symlink_refused"}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            # Bound untrusted configuration input before decoding/parsing it.
            text = stream.read(64 * 1024 + 1)
            if len(text) > 64 * 1024:
                return {"config_status": "too_large"}
            lines = text.splitlines()
    except FileNotFoundError:
        return {"config_status": "not_found", "target_config": {"hostname": alias}}
    except (OSError, RuntimeError, UnicodeError) as exc:
        return {"config_status": "unreadable", "reason": type(exc).__name__}

    def tokenize(line: str) -> list[str]:
        text = line.strip()
        if not text or text.startswith("#"):
            return []
        # OpenSSH treats backslashes and mid-token comment markers specially.
        # Refuse these forms rather than letting shlex silently change values.
        if "\\" in text or re.search(r"\S#", text):
            raise ValueError("ambiguous comment or escape syntax")
        parts = shlex.split(text, comments=True, posix=True)
        if not parts:
            return []
        first = parts.pop(0)
        if "=" in first:
            key, first_value = first.split("=", 1)
            if not key:
                raise ValueError("missing directive")
            values = ([first_value] if first_value else []) + parts
        else:
            key = first
            if parts and parts[0].startswith("="):
                # Accept both "Keyword =value" and "Keyword = value".
                parts[0] = parts[0][1:]
                if not parts[0]:
                    parts.pop(0)
            elif parts and parts[0] == "=":
                parts.pop(0)
            values = parts
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", key):
            raise ValueError("unsupported directive syntax")
        return [key, *values]

    fields: dict[str, str] = {}
    patterns: list[str] | None = None
    recognized = {"hostname", "user", "port"}
    for line in lines:
        try:
            tokens = tokenize(line)
        except ValueError:
            return {"config_status": "unsupported_syntax"}
        if not tokens:
            continue
        key, *values = tokens
        key = key.lower()
        if key == "host":
            if not values or any(not value for value in values):
                return {"config_status": "unsupported_syntax"}
            patterns = values
            continue
        if key not in recognized:
            return {"config_status": "unsupported_directive", "directive": key}
        # The supported OpenSSH directives each take exactly one non-empty
        # value. Never silently ignore extras or accept an omitted value.
        if len(values) != 1 or not values[0]:
            return {"config_status": "unsupported_syntax", "directive": key}
        applies = patterns is None or _host_patterns_match(patterns, alias)
        if applies:
            fields.setdefault(key, values[0])

    hostname = fields.get("hostname", alias)
    user = fields.get("user", "")
    has_control = lambda value: any(ord(ch) < 32 or 0x7f <= ord(ch) <= 0x9f for ch in value)
    if (not hostname or hostname.startswith("-") or any(ch.isspace() for ch in hostname)
            or "@" in hostname or "://" in hostname or has_control(hostname)
            or (user and not re.fullmatch(r"[A-Za-z0-9._-]+", user))):
        return {"config_status": "invalid_target"}
    if "%" in hostname:
        return {"config_status": "unsupported_target_token"}
    if "port" in fields:
        if not re.fullmatch(r"[0-9]+", fields["port"]):
            return {"config_status": "invalid_target"}
        # Strip leading zeroes before conversion so even an enormous
        # digit-only value cannot hit Python's integer-string digit limit.
        port_text = fields["port"].lstrip("0") or "0"
        if len(port_text) > 5:
            return {"config_status": "invalid_target"}
        port = int(port_text)
        if not 1 <= port <= 65535:
            return {"config_status": "invalid_target"}
        fields["port"] = str(port)
    return {"config_status": "parsed", "target_config": {"hostname": hostname, **fields}}

def ssh_preflight(alias: str | None, probe: bool) -> dict:
    ssh = command_version("ssh", ["-V"])
    scp = command_version("scp", ["-V"])
    result = {
        "ssh": ssh,
        "scp": scp,
        "connection_attempted": False,
        "identity_files_may_be_read": False,
    }
    if alias is None:
        return result
    if not ssh.get("available"):
        result["config_status"] = "SKIP: ssh executable unavailable"
        return result

    parsed = parse_ssh_alias(alias)
    result.update(parsed)
    if parsed["config_status"] not in ("parsed", "not_found"):
        result["probe_status"] = "SKIP: SSH alias cannot be safely resolved"
        return result
    if not probe:
        return result

    target = parsed.get("target_config", {})
    hostname = target.get("hostname", alias)
    if not hostname or hostname.startswith("-") or any(ch.isspace() for ch in hostname):
        result["probe_status"] = "SKIP: invalid SSH target"
        return result
    command = [
        shutil.which("ssh") or "ssh",
        "-F", os.devnull,
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=5",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "UpdateHostKeys=no",
        "-T",
    ]
    if target.get("user"):
        command.extend(["-o", f"User={target['user']}"])
    if target.get("port"):
        command.extend(["-p", target["port"]])
    command.extend([hostname, "printf CZ_REMOTE_OK"])
    result["connection_attempted"] = True
    # SSH may inspect default identity files while authenticating. We do not
    # read key contents ourselves and report this possibility explicitly.
    result["identity_files_may_be_read"] = True
    try:
        # Discard remote output instead of buffering untrusted stdout/stderr.
        # A successful exit status is the bounded probe signal.
        check = subprocess.run(
            command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, timeout=8, check=False
        )
        result["probe_exit_code"] = check.returncode
        result["probe_status"] = "PASS" if check.returncode == 0 else "FAIL"
    except (OSError, subprocess.TimeoutExpired) as exc:
        result["probe_status"] = "FAIL"
        result["probe_error"] = type(exc).__name__
    return result


def _text_report(report: dict) -> str:
    runtimes = report["runtimes"]
    remote = report["remote_development"]
    lines = [
        "CZ optional workstation preflight",
        f"CPU cores: {report['resources'].get('cpu_count', 0)}",
        f"Memory total bytes: {report['resources'].get('memtotal', 'unavailable')}",
        f"Memory available bytes: {report['resources'].get('memavailable', 'unavailable')}",
        f"Home storage free bytes: {report['resources'].get('home_storage_free_bytes', 'unavailable')}",
        f"Ollama API: {runtimes['ollama_local_api']['status']}",
        f"llama-server API: {runtimes['llama_server_local_api']['status']}",
        f"SSH available: {remote['ssh'].get('available', False)}",
        f"SCP available: {remote['scp'].get('available', False)}",
        *([f"SSH config: {remote['config_status']}"] if "config_status" in remote else []),
        *([f"SSH probe: {remote['probe_status']}"] if "probe_status" in remote else []),
        *(["WARNING: OpenSSH may read default identity files during this explicitly requested SSH probe."]
          if remote.get("identity_files_may_be_read") else []),
        "Model inference: NOT RUN (requires separate approval)",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ollama-endpoint",
        default=os.environ.get("OLLAMA_HOST", "127.0.0.1:11434"),
    )
    parser.add_argument("--llama-server-endpoint", default="127.0.0.1:8080")
    parser.add_argument(
        "--ssh-alias", help="safely parse a simple SSH Host alias without connecting"
    )
    parser.add_argument(
        "--probe-ssh", metavar="ALIAS", help="explicitly attempt a batch-mode SSH command"
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args()
    try:
        ollama_url = endpoint_url(args.ollama_endpoint, 11434)
        llama_url = endpoint_url(args.llama_server_endpoint, 8080)
    except ValueError as exc:
        print(f"Refusing unsafe endpoint: {exc}", file=sys.stderr)
        return 2

    remote_alias = args.probe_ssh if args.probe_ssh is not None else args.ssh_alias
    remote = ssh_preflight(remote_alias, args.probe_ssh is not None)
    report = {
        "schema": 1,
        "policy": {
            "inference_mode": "local-only",
            "cloud_fallback": False,
            "model_download_attempted": False,
            "existing_keys_read": (
                "possible during an explicitly requested SSH probe"
                if args.probe_ssh
                else "not attempted"
            ),
            "configuration_modified": False,
        },
        "resources": resources(),
        "runtimes": {
            "ollama_cli": command_version("ollama", ["--version"], env={**os.environ, "OLLAMA_HOST": ollama_url}),
            "ollama_local_api": local_http_probe(ollama_url, "/api/version"),
            "llama_server": command_version("llama-server", ["--version"]),
            "llama_server_local_api": local_http_probe(llama_url, "/health"),
        },
        "remote_development": remote,
        "model_load_test": "NOT_RUN: requires an explicit model selection and separate resource approval",
    }
    print(json.dumps(report, indent=2) if args.json else _text_report(report))
    if args.probe_ssh is not None and remote.get("probe_status") != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
