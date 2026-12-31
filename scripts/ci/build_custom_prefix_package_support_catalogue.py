#!/usr/bin/env python3
"""Build a conservative CZ package-support catalogue from signed index and device evidence."""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apt_repository import parse_packages_index

PREFIX = "/data/data/com.termux.dev/files/usr"
APP_PACKAGE = "com.termux.dev"
REQUIRED_CHECKS = ("install", "execute", "upgrade", "remove", "rollback", "repair")

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def build_catalogue(packages_index: bytes, evidence: dict | None, *, target_arch: str) -> dict:
    if target_arch != "aarch64":
        raise ValueError("CZ device support catalogue currently accepts only aarch64")
    stanzas = parse_packages_index(packages_index)
    if not stanzas:
        raise ValueError("signed Packages index is empty")
    evidence = evidence or {}
    target = evidence.get("target") or {}
    repo = evidence.get("repository") or {}
    package_evidence = evidence.get("packages") or {}
    target_valid = (
        target.get("app_package") == APP_PACKAGE
        and target.get("prefix") == PREFIX
        and target.get("architecture") == target_arch
        and target.get("abi") == "arm64-v8a"
        and repo.get("signature_verified") is True
        and bool(re.fullmatch(r"[0-9a-f]{40}", str(repo.get("source_commit", ""))))
    )
    entries = []
    seen = set()
    for stanza in stanzas:
        name = stanza.get("Package", "").strip()
        if not name or name in seen:
            raise ValueError(f"missing or duplicate Package stanza: {name!r}")
        seen.add(name)
        architecture = stanza.get("Architecture", "").strip()
        version = stanza.get("Version", "").strip()
        filename = stanza.get("Filename", "").strip()
        item = package_evidence.get(name)
        status = "experimental"
        reason = "No package-specific device acceptance evidence"
        evidence_hash = None
        test_run = None
        if architecture not in ("all", target_arch):
            status = "unavailable"
            reason = f"Package architecture {architecture!r} does not match {target_arch!r}"
        elif item is not None:
            checks = item.get("checks") or {}
            checks_pass = all(checks.get(check) is True for check in REQUIRED_CHECKS)
            report = item.get("device_report") or {}
            canonical_report = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
            report_hash = hashlib.sha256(canonical_report).hexdigest()
            supplied_hash = str(item.get("device_report_sha256", "")).lower()
            device = report.get("device") or {}
            abis = {value.strip().lower() for value in str(device.get("ro.product.cpu.abilist", "")).split(",") if value.strip()}
            report_checks = report.get("checks") or {}
            required_report_checks = ("apt_update", "apt_check", "installed_packages",
                "binaries_executed", "upgrade_attempted", "paths_in_custom_prefix",
                "no_official_repository", "device_test_pass")
            report_valid = (
                report.get("result") == "PASS"
                and report.get("app_package") == APP_PACKAGE
                and report.get("prefix") == PREFIX
                and report.get("commit") == repo.get("source_commit")
                and bool(abis.intersection({"arm64-v8a", "arm64", "aarch64"}))
                and all(report_checks.get(check) is True for check in required_report_checks)
            )
            run_url = str(item.get("test_run", ""))
            run_valid = run_url.startswith("https://github.com/od-prog/termux-app/actions/runs/")
            if target_valid and report_valid and checks_pass and supplied_hash == report_hash and run_valid:
                status = "supported"
                reason = "Package lifecycle checks and the referenced CZ device report passed validation"
                evidence_hash = report_hash
                test_run = run_url
            else:
                status = "unverified"
                reason = "Device report, package checks, provenance, or CZ target validation is incomplete"
        entries.append({
            "package": name,
            "version": version,
            "architecture": architecture,
            "filename": filename,
            "status": status,
            "reason": reason,
            "device_report_sha256": evidence_hash,
            "test_run": test_run,
        })
    unknown = sorted(set(package_evidence) - seen)
    if unknown:
        raise ValueError("Evidence references packages absent from signed index: " + ", ".join(unknown))
    counts = {status: sum(entry["status"] == status for entry in entries)
              for status in ("supported", "experimental", "unavailable", "unverified")}
    return {
        "schema": 1,
        "application_id": APP_PACKAGE,
        "prefix": PREFIX,
        "architecture": target_arch,
        "source_commit": repo.get("source_commit") if target_valid else None,
        "package_count": len(entries),
        "counts": counts,
        "packages": entries,
        "policy": "Only package-specific, complete device evidence can produce supported status.",
    }

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages-index", type=Path, required=True,
                        help="Packages index extracted from signature-verified InRelease evidence")
    parser.add_argument("--evidence", type=Path,
                        help="Optional JSON containing package-specific device acceptance evidence")
    parser.add_argument("--architecture", default="aarch64")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8")) if args.evidence else None
        result = build_catalogue(args.packages_index.read_bytes(), evidence, target_arch=args.architecture)
    except (OSError, json.JSONDecodeError, ValueError, SystemExit) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"result": "PASS", "package_count": result["package_count"],
                      "counts": result["counts"], "output": str(args.output)}, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
