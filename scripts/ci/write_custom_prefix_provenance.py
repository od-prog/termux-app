#!/usr/bin/env python3
"""Write per-package provenance and split package-builder logs."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

CUSTOM_PREFIX = "/data/data/com.termux.dev/files/usr"

BUILD_START_RE = re.compile(r"^termux - building (\S+) for arch (\S+)\.\.\.$")
BUILD_DONE_RE = re.compile(r"^termux - build of '(.+)' done\.?$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def deb_field(deb: Path, field: str, *, required: bool = True) -> str:
    result = subprocess.run(
        ["dpkg-deb", "--field", str(deb), field],
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        if required:
            raise SystemExit(
                f"Could not read {field} from {deb.name}: {result.stderr.strip()}"
            )
        return ""
    return result.stdout.strip()


def split_log(build_log: Path, out_dir: Path) -> dict[str, Path]:
    if not build_log.is_file():
        raise SystemExit(f"Package build log is missing: {build_log}")

    logs: dict[str, list[str]] = {}
    stack: list[str] = []
    started: set[str] = set()
    for line in build_log.read_text(encoding="utf-8", errors="replace").splitlines():
        start = BUILD_START_RE.match(line)
        if start:
            name = start.group(1)
            started.add(name)
            for active in stack:
                logs.setdefault(active, []).append(line + "\n")
            logs.setdefault(name, []).append(line + "\n")
            stack.append(name)
            continue

        done = BUILD_DONE_RE.match(line)
        if done:
            name = done.group(1)
            if name not in stack:
                raise SystemExit(f"Unmatched package build completion marker: {name}")
            for active in stack:
                if active != name:
                    logs.setdefault(active, []).append(line + "\n")
            logs.setdefault(name, []).append(line + "\n")
            if name in stack:
                reverse_index = stack[::-1].index(name)
                del stack[len(stack) - reverse_index - 1]
            continue

        for active in stack:
            logs.setdefault(active, []).append(line + "\n")

    if stack:
        raise SystemExit(f"Unfinished package build sections in {build_log}: {stack}")
    if not started:
        raise SystemExit(f"No package build sections found in {build_log}")

    out_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for name, lines in logs.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name):
            raise SystemExit(f"Unsafe package name in build log: {name!r}")
        path = out_dir / f"{name}.log"
        path.write_text("".join(lines), encoding="utf-8")
        paths[name] = path
    return paths


def source_package_name(value: str, binary_package: str) -> str:
    if not value.strip():
        return binary_package
    source = value.split("(", 1)[0].strip()
    return source.split()[0] if source else binary_package


def package_log_name(
    binary_package: str,
    source_package: str,
    package_logs: dict[str, Path],
) -> str:
    if binary_package in package_logs:
        return binary_package
    if source_package in package_logs:
        return source_package
    raise SystemExit(
        f"No build log for binary package {binary_package!r} "
        f"or source package {source_package!r}"
    )


def normalize_prefix(prefix: str) -> str:
    normalized = prefix.rstrip("/")
    if normalized != CUSTOM_PREFIX:
        raise SystemExit(
            f"Unsupported provenance prefix {prefix!r}; expected {CUSTOM_PREFIX}"
        )
    return normalized


def validate_audit_record(
    audit: dict,
    *,
    deb_name: str,
    package: str,
    version: str,
    architecture: str,
    prefix: str,
) -> None:
    expected = {
        "deb": deb_name,
        "package": package,
        "version": version,
        "architecture": architecture,
        "payload_root": prefix.lstrip("/"),
        "result": "PASS",
        "official_prefix_occurrences": 0,
    }
    for key, value in expected.items():
        if audit.get(key) != value:
            raise SystemExit(
                f"Provenance audit mismatch for {deb_name} field {key!r}: "
                f"got {audit.get(key)!r}, expected {value!r}"
            )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--debs", type=Path, required=True)
    parser.add_argument("--audits", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--build-log", type=Path, required=True)
    parser.add_argument("--source-ref", required=True)
    parser.add_argument("--builder-digest", required=True)
    parser.add_argument("--package-set-hash", required=True)
    parser.add_argument("--workflow-hash", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--prefix", default="/data/data/com.termux.dev/files/usr")
    args = parser.parse_args()
    args.prefix = normalize_prefix(args.prefix)

    args.out.mkdir(parents=True, exist_ok=True)
    package_logs = split_log(args.build_log, args.out / "logs")
    created_at = datetime.now(timezone.utc).isoformat()
    provenance_count = 0
    for deb in sorted(args.debs.glob("*.deb")):
        package = deb_field(deb, "Package")
        source_package = source_package_name(deb_field(deb, "Source", required=False), package)
        log_package = package_log_name(package, source_package, package_logs)
        audit_path = args.audits / f"{deb.name}.json"
        if not audit_path.is_file():
            raise SystemExit(f"Missing audit report for {deb.name}: {audit_path}")
        try:
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise SystemExit(f"Invalid audit report for {deb.name}: {error}") from error
        validate_audit_record(
            audit,
            deb_name=deb.name,
            package=package,
            version=deb_field(deb, "Version"),
            architecture=deb_field(deb, "Architecture"),
            prefix=args.prefix,
        )
        record = {
            "schema": 1,
            "deb": deb.name,
            "sha256": sha256_file(deb),
            "size_bytes": deb.stat().st_size,
            "package": package,
            "version": deb_field(deb, "Version"),
            "architecture": deb_field(deb, "Architecture"),
            "source_package": source_package,
            "depends": deb_field(deb, "Depends"),
            "pre_depends": deb_field(deb, "Pre-Depends"),
            "provides": deb_field(deb, "Provides"),
            "prefix": args.prefix,
            "source_ref": args.source_ref,
            "builder_digest": args.builder_digest,
            "package_set_hash": args.package_set_hash,
            "workflow_hash": args.workflow_hash,
            "commit": args.commit,
            "run_id": args.run_id,
            "run_attempt": args.run_attempt,
            "created_at": created_at,
            "audit_report": audit_path.name,
            "audit_result": audit["result"],
            "package_log_package": log_package,
            "package_log": str(package_logs[log_package].relative_to(args.out)),
        }
        (args.out / f"{package}.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
        provenance_count += 1
    print(f"Wrote {provenance_count} provenance records and {len(package_logs)} package logs")


if __name__ == "__main__":
    main()
