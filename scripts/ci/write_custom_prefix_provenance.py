#!/usr/bin/env python3
"""Write per-package provenance and split package-builder logs."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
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


def split_log(
    build_log: Path, out_dir: Path, *, allow_empty: bool = False
) -> dict[str, Path]:
    if not build_log.is_file():
        raise SystemExit(f"Package build log is missing: {build_log}")

    logs: dict[str, list[bytes]] = {}
    stack: list[str] = []
    started: set[str] = set()
    for raw_line in build_log.read_bytes().splitlines(keepends=True):
        line = raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace")
        start = BUILD_START_RE.match(line)
        if start:
            name = start.group(1)
            started.add(name)
            for active in stack:
                logs.setdefault(active, []).append(raw_line)
            logs.setdefault(name, []).append(raw_line)
            stack.append(name)
            continue

        done = BUILD_DONE_RE.match(line)
        if done:
            name = done.group(1)
            if name not in stack:
                raise SystemExit(f"Unmatched package build completion marker: {name}")
            for active in stack:
                if active != name:
                    logs.setdefault(active, []).append(raw_line)
            logs.setdefault(name, []).append(raw_line)
            if name in stack:
                reverse_index = stack[::-1].index(name)
                del stack[len(stack) - reverse_index - 1]
            continue

        for active in stack:
            logs.setdefault(active, []).append(raw_line)

    if stack:
        raise SystemExit(f"Unfinished package build sections in {build_log}: {stack}")
    if not started:
        if allow_empty:
            return {}
        raise SystemExit(f"No package build sections found in {build_log}")

    out_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for name, lines in logs.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name):
            raise SystemExit(f"Unsafe package name in build log: {name!r}")
        path = out_dir / f"{name}.log"
        path.write_bytes(b"".join(lines))
        paths[name] = path
    return paths


def source_package_name(value: str, binary_package: str) -> str:
    if not value.strip():
        return binary_package
    source = value.split("(", 1)[0].strip()
    return source.split()[0] if source else binary_package


SUBPACKAGE_SUFFIX = ".subpackage.sh"
PACKAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")


def discover_subpackage_sources(
    termux_packages_dir: Path,
    package_logs: dict[str, Path],
) -> dict[str, str]:
    """Map binary subpackages to the source package that produced them.

    Upstream termux-packages derives each binary subpackage from either an
    explicit ``<name>.subpackage.sh`` file in the source package's builder
    directory or the implicit ``<source>-static`` split. This mapping is read
    from the pinned upstream checkout, never inferred from the archives under
    validation, so a tampered archive cannot assert its own provenance parent.
    """
    if not termux_packages_dir.is_dir():
        raise SystemExit(f"termux-packages directory is missing: {termux_packages_dir}")
    sources: dict[str, str] = {}
    for source in package_logs:
        if not PACKAGE_NAME_RE.fullmatch(source):
            raise SystemExit(f"Unsafe package name in build log: {source!r}")
        builder_dir = None
        for parent in ("packages", "disabled-packages"):
            candidate = termux_packages_dir / parent / source
            if candidate.is_dir():
                builder_dir = candidate
                break
        if builder_dir is None:
            continue
        for script in sorted(builder_dir.glob(f"*{SUBPACKAGE_SUFFIX}")):
            subpackage = script.name[: -len(SUBPACKAGE_SUFFIX)]
            if not PACKAGE_NAME_RE.fullmatch(subpackage):
                raise SystemExit(
                    f"Unsafe subpackage name for {source!r}: {subpackage!r}"
                )
            sources.setdefault(subpackage, source)
        sources.setdefault(f"{source}-static", source)
    return sources


def package_log_name(
    binary_package: str,
    source_package: str,
    package_logs: dict[str, Path],
    subpackage_sources: dict[str, str] | None = None,
) -> str:
    if binary_package in package_logs:
        return binary_package
    if source_package in package_logs:
        return source_package
    if subpackage_sources and binary_package in subpackage_sources:
        return subpackage_sources[binary_package]
    if binary_package.endswith("-static") and binary_package[:-7] in package_logs:
        return binary_package[:-7]
    raise SystemExit(
        f"No build log for binary package {binary_package!r}, "
        f"source package {source_package!r}, or declared subpackage mapping"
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


def validate_cached_record(
    record: dict,
    *,
    deb: Path,
    package: str,
    version: str,
    architecture: str,
    source_ref: str,
    builder_digest: str,
    package_set_hash: str,
    workflow_hash: str,
    prefix: str,
    verified_sha256: str | None = None,
) -> Path:
    expected = {
        "deb": deb.name,
        "package": package,
        "version": version,
        "architecture": architecture,
        "sha256": verified_sha256 or sha256_file(deb),
        "source_ref": source_ref,
        "builder_digest": builder_digest,
        "package_set_hash": package_set_hash,
        "workflow_hash": workflow_hash,
        "prefix": prefix,
    }
    for key, value in expected.items():
        if record.get(key) != value:
            raise SystemExit(
                f"Cached provenance mismatch for {package} field {key!r}: "
                f"got {record.get(key)!r}, expected {value!r}"
            )
    if record.get("build_origin") not in {"built", "cached"}:
        raise SystemExit(f"Invalid cached build_origin for {package}")
    for key in ("commit", "run_id", "run_attempt"):
        value = record.get(key)
        if value is None or not str(value).strip():
            raise SystemExit(f"Cached provenance for {package} is missing original {key}")
    if not re.fullmatch(r"[0-9]+", str(record["run_id"])):
        raise SystemExit(f"Cached provenance for {package} has invalid original run_id")
    if not re.fullmatch(r"[0-9]+", str(record["run_attempt"])):
        raise SystemExit(f"Cached provenance for {package} has invalid original run_attempt")
    return Path(record.get("package_log", ""))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--debs", type=Path, required=True)
    parser.add_argument("--audits", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--build-log", type=Path, required=True)
    parser.add_argument("--termux-packages-dir", type=Path)
    parser.add_argument("--cached-provenance", type=Path)
    parser.add_argument("--cached-checksums", type=Path)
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
    package_logs = split_log(args.build_log, args.out / "logs", allow_empty=True)
    subpackage_sources = (
        discover_subpackage_sources(args.termux_packages_dir, package_logs)
        if args.termux_packages_dir
        else {}
    )
    cached_checksums: dict[str, str] = {}
    if args.cached_checksums:
        try:
            cached_checksums = json.loads(
                args.cached_checksums.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as error:
            raise SystemExit(f"Could not read verified cached checksums: {error}") from error
        if not isinstance(cached_checksums, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in cached_checksums.items()
        ):
            raise SystemExit("Verified cached checksum manifest is malformed")
    created_at = datetime.now(timezone.utc).isoformat()
    provenance_count = 0
    for deb in sorted(args.debs.glob("*.deb")):
        package = deb_field(deb, "Package")
        version = deb_field(deb, "Version")
        architecture = deb_field(deb, "Architecture")
        source_package = source_package_name(deb_field(deb, "Source", required=False), package)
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
            version=version,
            architecture=architecture,
            prefix=args.prefix,
        )

        cached_path = args.cached_provenance / f"{package}.json" if args.cached_provenance else None
        if cached_path and cached_path.is_file():
            try:
                cached_record = json.loads(cached_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as error:
                raise SystemExit(f"Invalid cached provenance for {package}: {error}") from error
            on_disk_sha256 = sha256_file(deb)
            verified_deb_sha256 = (
                cached_checksums.get(deb.name) if args.cached_checksums else None
            )
            if args.cached_checksums and not verified_deb_sha256:
                raise SystemExit(f"Verified cached archive checksum is missing for {package}")
            if verified_deb_sha256 and on_disk_sha256 != verified_deb_sha256:
                raise SystemExit(
                    f"On-disk archive checksum does not match the verified cache manifest "
                    f"for {package}"
                )
            verified_deb_sha256 = on_disk_sha256
            relative_log = validate_cached_record(
                cached_record,
                deb=deb,
                package=package,
                version=version,
                architecture=architecture,
                source_ref=args.source_ref,
                builder_digest=args.builder_digest,
                package_set_hash=args.package_set_hash,
                workflow_hash=args.workflow_hash,
                prefix=args.prefix,
                verified_sha256=verified_deb_sha256,
            )
            if relative_log.is_absolute() or ".." in relative_log.parts:
                raise SystemExit(f"Unsafe cached package log path for {package}")
            cached_root = args.cached_provenance.resolve(strict=True)
            cached_log = cached_root / relative_log
            try:
                resolved_cached_log = cached_log.resolve(strict=True)
            except FileNotFoundError as error:
                raise SystemExit(f"Cached package log is missing for {package}: {relative_log}") from error
            except OSError as error:
                raise SystemExit(f"Could not resolve cached package log for {package}: {relative_log}") from error
            try:
                resolved_cached_log.relative_to(cached_root)
            except ValueError as error:
                raise SystemExit(f"Cached package log escapes provenance directory for {package}") from error
            if not resolved_cached_log.is_file():
                raise SystemExit(f"Cached package log is missing for {package}: {relative_log}")
            expected_log_hash = cached_record.get("package_log_sha256")
            if args.cached_checksums:
                checksum_key = "provenance/" + resolved_cached_log.relative_to(cached_root).as_posix()
                if cached_checksums.get(checksum_key) != expected_log_hash:
                    raise SystemExit(f"Cached package log checksum mismatch for {package}")
            elif not expected_log_hash or sha256_file(resolved_cached_log) != expected_log_hash:
                raise SystemExit(f"Cached package log checksum mismatch for {package}")
            cached_log = resolved_cached_log
            log_dir = args.out / "logs" / "cache"
            log_dir.mkdir(parents=True, exist_ok=True)
            preserved_log = log_dir / f"{package}.log"
            shutil.copy2(cached_log, preserved_log)
            reused_record = dict(cached_record)
            reused_record["build_origin"] = "cached"
            reused_record["package_log"] = str(preserved_log.relative_to(args.out))
            reused_record["package_log_sha256"] = expected_log_hash
            reused_record["audit_report"] = audit_path.name
            reused_record["audit_result"] = audit["result"]
            reused_record["cache_reuse"] = {
                "run_id": args.run_id,
                "run_attempt": args.run_attempt,
                "commit": args.commit,
                "reused_at": created_at,
                "current_audit_report": audit_path.name,
                "current_audit_result": audit["result"],
            }
            (args.out / f"{package}.json").write_text(
                json.dumps(reused_record, indent=2) + "\n", encoding="utf-8"
            )
            provenance_count += 1
            continue

        log_package = package_log_name(
            package, source_package, package_logs, subpackage_sources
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
            "build_origin": "built",
            "package_log_package": log_package,
            "package_log": str(package_logs[log_package].relative_to(args.out)),
            "package_log_sha256": sha256_file(package_logs[log_package]),
        }
        (args.out / f"{package}.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
        provenance_count += 1
    print(f"Wrote {provenance_count} provenance records and {len(package_logs)} package logs")


if __name__ == "__main__":
    main()
