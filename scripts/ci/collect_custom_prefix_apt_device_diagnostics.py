#!/usr/bin/env python3
"""Collect redacted, read-only diagnostics after a device APT failure."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 1
DEFAULT_TIMEOUT_SECONDS = 15.0
MAX_CAPTURE_CHARS = 200_000
MAX_LOGCAT_LINES = 200

PACKAGE_PATTERN = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")
PREFIX_PATTERN = re.compile(r"^/[A-Za-z0-9._/-]+$")

SECRET_PATTERNS = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?"
            r"-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "<redacted-private-key>",
    ),
    (
        re.compile(
            r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"
        ),
        "<redacted-token>",
    ),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<redacted-token>"),
    (
        re.compile(r"(?i)(\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]{8,}"),
        r"\1<redacted-token>",
    ),
    (
        re.compile(r"(?im)^(\s*authorization\s*:\s*).*$"),
        r"\1<redacted-token>",
    ),
    (
        re.compile(
            r"(?i)(\b(?:password|passwd|secret|token|api[_-]?key|credential|credentials)\b"
            r"\s*[=:]\s*)([^\s,;]+)"
        ),
        r"\1<redacted-token>",
    ),
    (re.compile(r"(https?://)[^/\s@]+@"), r"\1<redacted>@"),
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "<redacted-email>",
    ),
    (re.compile(r"(?i)([A-Za-z]:\\Users\\)([^\\\s]+)"), r"\1<redacted>"),
    (re.compile(r"(?i)(/(?:Users|home)/)([^/\s]+)"), r"\1<redacted>"),
    (re.compile(r"(?<!\d)\+?\d{10,15}(?!\d)"), "<redacted-number>"),
)


@dataclass
class CommandResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_seconds: float = 0.0


def _decode(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def _cap(text: str) -> str:
    if len(text) <= MAX_CAPTURE_CHARS:
        return text
    return text[:MAX_CAPTURE_CHARS] + "\n[output truncated]\n"


def run_command(
    argv: list[str],
    timeout: float,
    input_text: str | None = None,
) -> CommandResult:
    started = time.monotonic()
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if input_text is not None:
        kwargs["input"] = input_text
    try:
        completed = subprocess.run(argv, **kwargs)
        return CommandResult(
            argv=list(argv),
            returncode=completed.returncode,
            stdout=_cap(completed.stdout or ""),
            stderr=_cap(completed.stderr or ""),
            timed_out=False,
            duration_seconds=time.monotonic() - started,
        )
    except subprocess.TimeoutExpired as error:
        stderr = _decode(error.stderr)
        if stderr and not stderr.endswith("\n"):
            stderr += "\n"
        stderr += f"[diagnostic command timed out after {timeout:g}s]"
        return CommandResult(
            argv=list(argv),
            returncode=124,
            stdout=_cap(_decode(error.stdout)),
            stderr=_cap(stderr),
            timed_out=True,
            duration_seconds=time.monotonic() - started,
        )
    except OSError as error:
        return CommandResult(
            argv=list(argv),
            returncode=127,
            stdout="",
            stderr=f"{type(error).__name__}: {error}",
            timed_out=False,
            duration_seconds=time.monotonic() - started,
        )


def sanitize(
    text: str,
    serials: tuple[str, ...] | list[str] = (),
) -> str:
    for serial in sorted({value for value in serials if value}, key=len, reverse=True):
        text = text.replace(serial, "<redacted-serial>")
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _parse_device_serials(output: str) -> set[str]:
    serials: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("List of devices", "*")):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2 and len(parts[0]) >= 4:
            serials.add(parts[0])
    return serials


def _render_result(label: str, result: CommandResult, serials: tuple[str, ...]) -> str:
    command = shlex.join(result.argv)
    sections = [
        f"=== {label} ===",
        f"command={sanitize(command, serials)}",
        f"exit_code={result.returncode}",
        f"timed_out={str(result.timed_out).lower()}",
        f"duration_seconds={result.duration_seconds:.3f}",
    ]
    if result.stdout:
        sections.extend(["--- stdout ---", result.stdout.rstrip("\n")])
    if result.stderr:
        sections.extend(["--- stderr ---", result.stderr.rstrip("\n")])
    return "\n".join(sections) + "\n"


def _record(
    records: list[dict],
    label: str,
    result: CommandResult,
    serials: tuple[str, ...],
) -> None:
    records.append(
        {
            "label": label,
            "command": sanitize(shlex.join(result.argv), serials),
            "exit_code": result.returncode,
            "timed_out": result.timed_out,
            "duration_seconds": round(result.duration_seconds, 3),
            "stdout_bytes": len(result.stdout.encode("utf-8")),
            "stderr_bytes": len(result.stderr.encode("utf-8")),
        }
    )


def _remote_env(prefix: str) -> str:
    return (
        f"export PREFIX={shlex.quote(prefix)}\n"
        'export HOME="${PREFIX%/usr}/home"\n'
        'export TMPDIR="$PREFIX/tmp"\n'
        'export PATH="$PREFIX/bin:/system/bin"\n'
        'export LD_LIBRARY_PATH="$PREFIX/lib"\n'
        "export TERMUX_PACKAGE_MANAGER=apt\n"
        "export TERMUX_PACKAGE_ARCH=aarch64\n"
        'cd "$HOME" 2>/dev/null || true\n'
    )


def _storage_device_script() -> str:
    return """set +e
echo '=== df -h (device) ==='
/system/bin/df -h 2>&1
echo "df_h_rc=$?"
echo '=== df -i (device) ==='
/system/bin/df -i 2>&1
echo "df_i_rc=$?"
"""


def _storage_prefix_script(prefix: str) -> str:
    quoted_prefix = shlex.quote(prefix)
    return f"""set +e
echo '=== df -h (custom prefix) ==='
/system/bin/df -h {quoted_prefix} 2>&1
echo "df_h_rc=$?"
echo '=== df -i (custom prefix) ==='
/system/bin/df -i {quoted_prefix} 2>&1
echo "df_i_rc=$?"
"""


def _usb_script() -> str:
    return """set +e
export PATH="/system/bin:/system/xbin"
echo '=== USB/ADB properties ==='
for prop in sys.usb.state sys.usb.config persist.sys.usb.config sys.usb.configfs init.svc.adbd; do
  echo "$prop=$(getprop "$prop")"
done
"""


def _dpkg_script(prefix: str, app_package: str) -> str:
    cache_root = "/data/user/0/" + app_package + "/cache/apt/archives"
    return _remote_env(prefix) + f"""set +e
echo '=== dpkg --audit ==='
dpkg --audit 2>&1
echo "dpkg_audit_rc=$?"
echo '=== dpkg package states ==='
dpkg-query -W -f='${{Package}}\\t${{Version}}\\t${{Status}}\\n' 2>&1
echo "dpkg_query_rc=$?"
echo '=== dpkg database ==='
ls -la "$PREFIX/var/lib/dpkg" 2>&1
echo '=== dpkg updates ==='
ls -la "$PREFIX/var/lib/dpkg/updates" 2>&1
echo '=== dpkg locks and triggers ==='
ls -la "$PREFIX/var/lib/dpkg"/lock* "$PREFIX/var/lib/dpkg/triggers/Unincorp" 2>&1
echo '=== apt lists ==='
ls -la "$PREFIX/var/lib/apt/lists" 2>&1
echo '=== apt lists partial ==='
ls -la "$PREFIX/var/lib/apt/lists/partial" 2>&1
echo '=== apt archive cache ==='
ls -la {shlex.quote(cache_root)} 2>&1
echo '=== apt archive partial ==='
ls -la {shlex.quote(cache_root + "/partial")} 2>&1
echo '=== partial files ==='
find "$PREFIX/var/lib/dpkg/updates" "$PREFIX/var/lib/apt/lists/partial" {shlex.quote(cache_root + "/partial")} -maxdepth 1 -type f 2>/dev/null
echo "partial_find_rc=$?"
echo '=== package-manager processes ==='
ps -A 2>&1 | grep -E 'termux|apt|dpkg|curl' | grep -v grep
echo "package_processes_rc=$?"
"""


def _apt_config_script(prefix: str) -> str:
    return _remote_env(prefix) + """set +e
echo '=== sources.list ==='
cat "$PREFIX/etc/apt/sources.list" 2>&1
echo '=== sources.list.d ==='
ls -la "$PREFIX/etc/apt/sources.list.d" 2>&1
echo '=== trusted.gpg.d ==='
ls -la "$PREFIX/etc/apt/trusted.gpg.d" 2>&1
echo '=== custom-prefix-archive.gpg ==='
readlink -f "$PREFIX/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg" 2>&1
sha256sum "$PREFIX/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg" 2>&1
echo '=== apt.conf.d ==='
ls -la "$PREFIX/etc/apt/apt.conf.d" 2>&1
echo '=== relevant apt configuration ==='
apt-config dump 2>/dev/null | grep -E '^Dir::(State|Cache|Etc)|^APT::Architecture' | head -n 80
"""


def filter_logcat(
    output: str,
    app_package: str,
) -> tuple[str | None, str | None, int, list[str], int]:
    lines = output.splitlines()
    timestamp_pattern = re.compile(r"^(\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})")
    timestamps = [
        match.group(1)
        for line in lines
        if (match := timestamp_pattern.match(line))
    ]
    oldest = timestamps[0] if timestamps else None
    newest = timestamps[-1] if timestamps else None
    target = app_package.lower()
    short_target = ".".join(app_package.split(".")[-2:]).lower()
    relevant: list[str] = []
    for line in lines:
        lower = line.lower()
        is_target = target in lower or short_target in lower
        lmk_keyword = any(
            token in lower
            for token in ("lowmemorykiller", "lmkd", " lmk", "lmk:")
        )
        lmk_event = lmk_keyword and any(
            token in lower
            for token in ("kill", "oom", "died", "death", "low memory", "low_memory")
        )
        if "tranmemoryinfo" in lower:
            lmk_event = False
        process_event = any(
            token in lower
            for token in (
                "am_proc_died",
                "am_kill",
                "am_anr",
                "am_crash",
                "process ",
                "process:",
                "fatal exception",
                "androidruntime",
                "anr in ",
                "sigkill",
                "sigsegv",
            )
        )
        package_event = any(
            token in lower
            for token in (
                "packagemanager",
                "packageinstaller",
                "installd",
                "dex2oat",
                "install_failed",
            )
        ) and any(
            token in lower
            for token in ("error", "fail", "exception", "denied", "kill")
        )
        if is_target and (lmk_event or process_event or package_event):
            relevant.append(line[:500])
    return oldest, newest, len(lines), relevant[:MAX_LOGCAT_LINES], len(relevant)


def collect_diagnostics(
    report_dir: Path,
    *,
    app_package: str,
    prefix: str,
    exit_status: int,
    adb: str = "adb",
    serial: str = "",
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    if not PACKAGE_PATTERN.match(app_package):
        raise SystemExit(f"Unsafe app package: {app_package!r}")
    if not PREFIX_PATTERN.match(prefix):
        raise SystemExit(f"Unsafe prefix path: {prefix!r}")
    if timeout <= 0:
        raise SystemExit("timeout must be positive")

    diagnostics_dir = report_dir / "diagnostics"
    if os.path.lexists(diagnostics_dir):
        raise FileExistsError(
            f"Refusing to overwrite existing diagnostics directory: {diagnostics_dir}"
        )
    diagnostics_dir.mkdir(parents=True, exist_ok=False)

    serials: set[str] = set()
    if serial:
        serials.add(serial)
    env_serial = os.environ.get("ANDROID_SERIAL", "")
    if env_serial:
        serials.add(env_serial)

    records: list[dict] = []
    serial_args = ["-s", serial] if serial else []
    adb_prefix = [adb, *serial_args]
    collected_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    devices_result = run_command(adb_prefix + ["devices", "-l"], timeout)
    serials.update(_parse_device_serials(devices_result.stdout))
    serials.update(_parse_device_serials(devices_result.stderr))
    _record(records, "adb devices -l", devices_result, tuple(serials))

    state_result = run_command(adb_prefix + ["get-state"], timeout)
    _record(records, "adb get-state", state_result, tuple(serials))
    device_online = (
        state_result.returncode == 0 and state_result.stdout.strip() == "device"
    )

    transport_sections = [
        _render_result("adb devices -l", devices_result, tuple(serials)),
        _render_result("adb get-state", state_result, tuple(serials)),
    ]
    storage_sections: list[str] = []
    dpkg_sections: list[str] = []
    apt_sections: list[str] = []
    notes: list[str] = []

    def run_shell_script(
        label: str,
        script: str,
        *,
        run_as: str | None,
        command_timeout: float,
    ) -> CommandResult:
        if run_as:
            argv = [adb, *serial_args, "shell", "run-as", run_as, "/system/bin/sh"]
        else:
            argv = [adb, *serial_args, "shell", "/system/bin/sh"]
        result = run_command(argv, command_timeout, input_text=script)
        _record(records, label, result, tuple(serials))
        return result

    if device_online:
        usb_result = run_shell_script(
            "USB/ADB transport properties (read-only)",
            _usb_script(),
            run_as=None,
            command_timeout=timeout,
        )
        transport_sections.append(
            _render_result("USB/ADB properties", usb_result, tuple(serials))
        )

        storage_device = run_shell_script(
            "Device storage df -h and df -i (read-only)",
            _storage_device_script(),
            run_as=None,
            command_timeout=timeout,
        )
        storage_sections.append(
            _render_result("Device df -h and df -i", storage_device, tuple(serials))
        )

        storage_prefix = run_shell_script(
            "Custom-prefix storage df -h and df -i (read-only)",
            _storage_prefix_script(prefix),
            run_as=app_package,
            command_timeout=timeout,
        )
        storage_sections.append(
            _render_result(
                "Custom-prefix df -h and df -i", storage_prefix, tuple(serials)
            )
        )

        dpkg_result = run_shell_script(
            "dpkg and APT partial-state inspection (read-only)",
            _dpkg_script(prefix, app_package),
            run_as=app_package,
            command_timeout=max(timeout, 20.0),
        )
        dpkg_sections.append(
            _render_result("dpkg and APT partial state", dpkg_result, tuple(serials))
        )

        apt_result = run_shell_script(
            "Custom-prefix APT configuration inspection (read-only)",
            _apt_config_script(prefix),
            run_as=app_package,
            command_timeout=timeout,
        )
        apt_sections.append(
            _render_result("APT source and key configuration", apt_result, tuple(serials))
        )

        logcat_result = run_command(
            adb_prefix + ["logcat", "-d", "-b", "all", "-v", "threadtime"],
            max(timeout, 20.0),
        )
        _record(records, "Android logcat (filtered)", logcat_result, tuple(serials))
        oldest, newest, total_lines, relevant, relevant_total = filter_logcat(
            logcat_result.stdout, app_package
        )
        logcat_summary = {
            "command": sanitize(shlex.join(logcat_result.argv), tuple(serials)),
            "exit_code": logcat_result.returncode,
            "timed_out": logcat_result.timed_out,
            "oldest_timestamp": oldest,
            "newest_timestamp": newest,
            "buffer_line_count": total_lines,
            "matching_line_count": relevant_total,
            "emitted_line_limit": MAX_LOGCAT_LINES,
        }
        logcat_relevant_text = (
            f"failure_observed_at_utc={collected_at}\n"
            f"app_package={app_package}\n"
            f"buffer_oldest_timestamp={oldest or 'unavailable'}\n"
            f"buffer_newest_timestamp={newest or 'unavailable'}\n"
            f"buffer_line_count={total_lines}\n"
            f"matching_line_count={relevant_total}\n"
            "note=Read-only filtered logcat excerpt; ring-buffer absence is not evidence of no event.\n"
            + "--- matching lines ---\n"
            + ("\n".join(relevant) if relevant else "(no matching entries in current buffers)")
            + "\n"
        )
    else:
        notes.append(
            "Android device is not reported as online/authorized; remote storage, "
            "dpkg, APT configuration, and logcat collection were skipped."
        )
        logcat_summary = {
            "skipped": True,
            "reason": "device not online/authorized",
        }
        logcat_relevant_text = (
            f"failure_observed_at_utc={collected_at}\n"
            f"app_package={app_package}\n"
            "note=Android device not online/authorized; logcat was not collected.\n"
        )
        storage_sections.append(
            "=== device diagnostics skipped: ADB device not online/authorized ===\n"
        )
        dpkg_sections.append(
            "=== dpkg diagnostics skipped: ADB device not online/authorized ===\n"
        )
        apt_sections.append(
            "=== APT configuration diagnostics skipped: ADB device not online/authorized ===\n"
        )

    files: dict[str, str] = {
        "adb-transport.txt": "\n".join(transport_sections),
        "storage.txt": "\n".join(storage_sections),
        "dpkg-state.txt": "\n".join(dpkg_sections),
        "apt-configuration.txt": "\n".join(apt_sections),
        "logcat-relevant.txt": logcat_relevant_text,
    }
    for filename, content in files.items():
        (diagnostics_dir / filename).write_text(
            sanitize(content, tuple(serials)), encoding="utf-8"
        )

    command_log = [
        "# Read-only failure diagnostics commands",
        f"failure_observed_at_utc={collected_at}",
        f"original_exit_status={exit_status}",
    ]
    for entry in records:
        command_log.append(
            f"{entry['label']}: {entry['command']} | rc={entry['exit_code']} "
            f"| timed_out={str(entry['timed_out']).lower()} "
            f"| duration_seconds={entry['duration_seconds']:.3f}"
        )
    (diagnostics_dir / "commands.txt").write_text(
        sanitize("\n".join(command_log) + "\n", tuple(serials)), encoding="utf-8"
    )
    (diagnostics_dir / "exit-status.txt").write_text(
        f"exit_status={exit_status}\n", encoding="utf-8"
    )
    logcat_summary_text = (
        "\n".join(f"{key}={value}" for key, value in logcat_summary.items())
        + "\n"
    )
    (diagnostics_dir / "logcat-summary.txt").write_text(
        sanitize(logcat_summary_text, tuple(serials)), encoding="utf-8"
    )

    summary = {
        "schema": SCHEMA,
        "collector": "collect_custom_prefix_apt_device_diagnostics.py",
        "collected_at_utc": collected_at,
        "exit_status": exit_status,
        "read_only": True,
        "app_package": app_package,
        "prefix": prefix,
        "device_online": device_online,
        "notes": notes,
        "logcat": logcat_summary,
        "commands": records,
        "files": sorted(
            [
                "commands.txt",
                "exit-status.txt",
                "adb-transport.txt",
                "storage.txt",
                "dpkg-state.txt",
                "apt-configuration.txt",
                "logcat-summary.txt",
                "logcat-relevant.txt",
            ]
        ),
    }
    summary_text = json.dumps(summary, indent=2) + "\n"
    (diagnostics_dir / "summary.json").write_text(
        sanitize(summary_text, tuple(serials)), encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Collect read-only, redacted diagnostics after a device APT failure."
    )
    parser.add_argument("--report-dir", required=True)
    parser.add_argument(
        "--app-package",
        default=os.environ.get("APP_PACKAGE", "com.termux.dev"),
    )
    parser.add_argument(
        "--prefix",
        default=os.environ.get(
            "TERMUX_PREFIX", "/data/data/com.termux.dev/files/usr"
        ),
    )
    parser.add_argument("--exit-status", type=int, required=True)
    parser.add_argument(
        "--adb",
        default=os.environ.get("ADB", "adb"),
    )
    parser.add_argument(
        "--serial",
        default=os.environ.get("ANDROID_SERIAL", ""),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(
            os.environ.get("DIAGNOSTICS_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)
        ),
    )
    args = parser.parse_args(argv)
    try:
        collect_diagnostics(
            Path(args.report_dir),
            app_package=args.app_package,
            prefix=args.prefix,
            exit_status=args.exit_status,
            adb=args.adb,
            serial=args.serial,
            timeout=args.timeout,
        )
    except Exception as error:
        print(
            sanitize(
                f"Failed to write failure diagnostics: {type(error).__name__}: {error}",
                (args.serial, os.environ.get("ANDROID_SERIAL", "")),
            ),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
