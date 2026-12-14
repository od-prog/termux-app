#!/usr/bin/env python3
"""Validate archive identities against a pinned, independently sourced package allowlist."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")


def deb_field(deb: Path, field: str) -> str:
    result = subprocess.run(
        ["dpkg-deb", "--field", str(deb), field],
        check=True, text=True, capture_output=True,
    )
    return result.stdout.strip()


def load_allowlist_document(path: Path) -> tuple[dict[str, str], dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"Could not read package allowlist {path}: {error}") from error
    if data.get("schema") != 1:
        raise SystemExit("Unsupported package allowlist schema")
    evidence = data.get("evidence", {})
    for key in ("workflow_run_id", "build_commit", "artifact_sha256"):
        if not evidence.get(key):
            raise SystemExit(f"Package allowlist is missing evidence.{key}")
    default_arch = data.get("default_architecture")
    if not isinstance(default_arch, str) or not default_arch:
        raise SystemExit("Package allowlist has no default architecture")
    packages = data.get("packages")
    overrides = data.get("architecture_overrides", {})
    if not isinstance(packages, list) or not packages:
        raise SystemExit("Package allowlist has no package names")
    if len(packages) != len(set(packages)):
        raise SystemExit("Package allowlist contains duplicate package names")
    expected: dict[str, str] = {}
    for package in packages:
        if not isinstance(package, str) or not PACKAGE_RE.fullmatch(package):
            raise SystemExit(f"Invalid package name in allowlist: {package!r}")
        architecture = overrides.get(package, default_arch)
        if not isinstance(architecture, str) or not architecture:
            raise SystemExit(f"Invalid architecture for allowlisted package {package}")
        expected[package] = architecture
    unexpected_overrides = set(overrides) - set(expected)
    if unexpected_overrides:
        raise SystemExit(
            f"Architecture overrides reference unknown packages: {sorted(unexpected_overrides)}"
        )
    if len(expected) != evidence.get("audited_package_count"):
        raise SystemExit("Package allowlist count does not match its build evidence")
    return expected, evidence


def load_allowlist(path: Path) -> dict[str, str]:
    return load_allowlist_document(path)[0]


def validate_debs(debs_dir: Path, allowlist_path: Path) -> dict:
    expected, declared_metadata = load_allowlist_document(allowlist_path)
    debs = sorted(debs_dir.glob("*.deb"))
    if not debs:
        raise SystemExit(f"No .deb files found in {debs_dir}")
    actual: dict[str, dict[str, str]] = {}
    for deb in debs:
        package = deb_field(deb, "Package")
        architecture = deb_field(deb, "Architecture")
        if package in actual:
            raise SystemExit(f"Duplicate package archive for {package}")
        actual[package] = {"architecture": architecture, "deb": deb.name}
        if package not in expected:
            raise SystemExit(f"Unexpected package archive: {package}:{architecture}")
        if architecture != expected[package]:
            raise SystemExit(
                f"Unexpected identity for {deb.name}: got {package}:{architecture}, "
                f"expected {package}:{expected[package]}"
            )
    missing = sorted(set(expected) - set(actual))
    if missing:
        raise SystemExit(f"Missing allowlisted package archives: {missing}")
    return {
        "result": "PASS",
        "package_count": len(actual),
        "declared_allowlist_metadata": declared_metadata,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--debs", type=Path, required=True)
    parser.add_argument("--allowlist", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(validate_debs(args.debs, args.allowlist), indent=2))


if __name__ == "__main__":
    main()
