#!/usr/bin/env python3
"""Validate the downloaded custom-prefix archive artifact before publishing.

This gate re-establishes the evidence chain between the build run and the APT
repository: every archive is checksummed, every audit/provenance record agrees
with its archive, and the records still describe the requested upstream ref,
builder image, app commit, and custom prefix.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

CUSTOM_PREFIX = "/data/data/com.termux.dev/files/usr"
APP_PACKAGE = "com.termux.dev"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_sha256sums(text: str) -> dict[str, str]:
    sums: dict[str, str] = {}
    for raw in text.splitlines():
        if not raw.strip():
            continue
        parts = raw.split()
        if len(parts) != 2:
            raise SystemExit(f"Malformed SHA256SUMS line: {raw!r}")
        digest, name = parts
        if len(digest) != 64:
            raise SystemExit(f"Malformed SHA256SUMS digest: {raw!r}")
        if name in sums:
            raise SystemExit(f"Duplicate SHA256SUMS entry: {name}")
        sums[name] = digest
    return sums


def verify_archive_checksums(debs: list[Path], sums: dict[str, str]) -> list[str]:
    errors: list[str] = []
    by_name = {deb.name: deb for deb in debs}
    for name in sorted(set(by_name) - set(sums)):
        errors.append(f"Archive missing from SHA256SUMS: {name}")
    for name in sorted(set(sums) - set(by_name)):
        errors.append(f"SHA256SUMS entry has no archive: {name}")
    for name, deb in sorted(by_name.items()):
        expected = sums.get(name)
        if expected is None:
            continue
        actual = sha256_file(deb)
        if actual != expected:
            errors.append(f"SHA256 mismatch for {name}: {actual} != {expected}")
    return errors


def load_records(directory: Path) -> list[dict]:
    records: list[dict] = []
    for path in sorted(directory.glob("*.json")):
        try:
            records.append(json.loads(path.read_text(encoding="utf-8")))
        except json.JSONDecodeError as error:
            raise SystemExit(f"Invalid JSON record {path}: {error}") from error
    return records


def verify_records(
    artifact: Path,
    *,
    expected: dict[str, str],
    sums: dict[str, str],
) -> list[str]:
    errors: list[str] = []
    debs = sorted(artifact.glob("*.deb"))
    audits = {record.get("deb"): record for record in load_records(artifact / "audits")}
    provenance: dict[str, dict] = {}
    for record in load_records(artifact / "provenance"):
        package = record.get("package")
        if not package:
            errors.append("Provenance record has no package name")
            continue
        if package in provenance:
            errors.append(f"Duplicate provenance record for {package}")
        provenance[package] = record

    packages: dict[str, dict] = {}
    for deb in debs:
        audit = audits.get(deb.name)
        if audit is None:
            errors.append(f"Missing audit report for {deb.name}")
            continue
        if audit.get("result") != "PASS":
            errors.append(f"Audit report for {deb.name} did not pass")
        if audit.get("deb") != deb.name:
            errors.append(f"Audit report {deb.name} names a different archive")
        instance = {
            "deb": deb,
            "audit": audit,
            "provenance": None,
        }
        package = audit.get("package")
        if not package:
            errors.append(f"Audit report for {deb.name} has no package name")
            continue
        if package in packages:
            errors.append(f"Duplicate audited package name: {package}")
        packages[package] = instance

    provenance_packages = provenance

    for package in sorted(set(packages) - set(provenance_packages)):
        errors.append(f"Missing provenance record for {package}")
    for package in sorted(set(provenance_packages) - set(packages)):
        errors.append(f"Provenance record has no audited archive: {package}")

    for package, instance in sorted(packages.items()):
        record = provenance_packages.get(package)
        if record is None:
            continue
        instance["provenance"] = record
        deb = instance["deb"]
        audit = instance["audit"]
        expected_fields = {
            "package": package,
            "prefix": expected["prefix"],
            "source_ref": expected["source_ref"],
            "builder_digest": expected["builder_digest"],
            "commit": expected["commit"],
        }
        for field, value in expected_fields.items():
            if record.get(field) != value:
                errors.append(
                    f"Provenance {package} field {field} is {record.get(field)!r}, expected {value!r}"
                )
        if record.get("audit_result") != "PASS":
            errors.append(f"Provenance {package} audit result is not PASS")
        if record.get("deb") != deb.name:
            errors.append(f"Provenance {package} names archive {record.get('deb')!r}, not {deb.name!r}")
        if record.get("sha256") != sums.get(deb.name):
            errors.append(f"Provenance {package} SHA256 does not match SHA256SUMS")
        if record.get("size_bytes") != deb.stat().st_size:
            errors.append(f"Provenance {package} size does not match archive")
        if record.get("architecture") not in {"aarch64", "all"}:
            errors.append(f"Provenance {package} has unsupported architecture")
        if audit.get("package") != record.get("package"):
            errors.append(f"Audit/provenance package name mismatch for {package}")
        if audit.get("architecture") != record.get("architecture"):
            errors.append(f"Audit/provenance architecture mismatch for {package}")
        if audit.get("version") != record.get("version"):
            errors.append(f"Audit/provenance version mismatch for {package}")
        log_relative = record.get("package_log")
        if not log_relative:
            errors.append(f"Provenance {package} has no build log")
        else:
            log_path = artifact / "provenance" / log_relative
            if not log_path.is_file():
                errors.append(f"Provenance {package} build log is missing: {log_relative}")
            elif record.get("package_log_sha256") != sha256_file(log_path):
                errors.append(f"Provenance {package} build log checksum mismatch")

    package_set = artifact / "package-set-audit.json"
    if not package_set.is_file():
        errors.append("Missing package-set-audit.json")
    else:
        try:
            report = json.loads(package_set.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            errors.append(f"Invalid package-set-audit.json: {error}")
        else:
            if report.get("result") != "PASS":
                errors.append("Package-set audit did not pass")

    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--allowlist", type=Path, required=True)
    parser.add_argument("--expected-source-ref", required=True)
    parser.add_argument("--expected-builder-digest", required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()

    sums_path = args.artifact / "SHA256SUMS"
    if not sums_path.is_file():
        raise SystemExit(f"Missing SHA256SUMS in {args.artifact}")
    debs = sorted(args.artifact.glob("*.deb"))
    if not debs:
        raise SystemExit(f"No .deb archives found in {args.artifact}")
    sums = parse_sha256sums(sums_path.read_text(encoding="utf-8"))
    errors = verify_archive_checksums(debs, sums)
    errors.extend(verify_records(
        args.artifact,
        expected={
            "prefix": CUSTOM_PREFIX,
            "app_package": APP_PACKAGE,
            "source_ref": args.expected_source_ref,
            "builder_digest": args.expected_builder_digest,
            "commit": args.expected_commit,
        },
        sums=sums,
    ))

    from validate_custom_prefix_package_allowlist import validate_debs

    allowlist_result = validate_debs(args.artifact, args.allowlist)
    if allowlist_result.get("result") != "PASS":
        errors.append("Allowlist validation did not pass")

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(f"Artifact validation failed with {len(errors)} error(s)")

    report = {
        "schema": 1,
        "result": "PASS",
        "artifact": str(args.artifact),
        "package_count": len(debs),
        "source_ref": args.expected_source_ref,
        "builder_digest": args.expected_builder_digest,
        "commit": args.expected_commit,
        "total_bytes": sum(deb.stat().st_size for deb in debs),
        "allowlist": allowlist_result,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
