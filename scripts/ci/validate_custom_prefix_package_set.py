#!/usr/bin/env python3
"""Validate a generated custom-prefix Debian package set and its audit reports."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

CUSTOM_PREFIX = "data/data/com.termux.dev/files/usr"
DEPENDENCY_ALTERNATIVE_RE = re.compile(
    r"^\s*([a-z0-9][a-z0-9+.-]*)"
    r"(?::([a-z0-9][a-z0-9-]*))?"
    r"\s*(?:\(\s*(<<|<=|=|>=|>>)\s*([^)]+?)\s*\))?\s*$",
    re.IGNORECASE,
)
ARCH_RESTRICTION_RE = re.compile(r"\[[^\]]*\]")
BUILD_PROFILE_RE = re.compile(r"<[^>]*>")


class DependencyValidationError(SystemExit):
    """Raised for dependency metadata or prerequisite failures."""


def run(*args: str) -> str:
    return subprocess.run(args, check=True, text=True, capture_output=True).stdout.strip()


def deb_field(deb: Path, field: str) -> str:
    return run("dpkg-deb", "--field", str(deb), field)


def parse_dependency_field(value: str) -> list[list[tuple[str, str | None, str | None, str | None]]]:
    clauses: list[list[tuple[str, str | None, str | None, str | None]]] = []
    for raw_clause in " ".join(value.split()).split(","):
        raw_clause = BUILD_PROFILE_RE.sub("", ARCH_RESTRICTION_RE.sub("", raw_clause)).strip()
        if not raw_clause:
            continue
        alternatives: list[tuple[str, str | None, str | None, str | None]] = []
        for raw_alternative in raw_clause.split("|"):
            match = DEPENDENCY_ALTERNATIVE_RE.match(raw_alternative)
            if not match:
                raise DependencyValidationError(
                    f"Unparseable dependency alternative: {raw_alternative!r}"
                )
            name, architecture, operator, version = match.groups()
            alternatives.append((name.lower(), architecture, operator, version))
        clauses.append(alternatives)
    return clauses


def parse_provides(value: str) -> list[tuple[str, str | None]]:
    provided: list[tuple[str, str | None]] = []
    for raw in " ".join(value.split()).split(","):
        raw = raw.strip()
        if not raw:
            continue
        match = DEPENDENCY_ALTERNATIVE_RE.match(raw)
        if not match:
            raise DependencyValidationError(f"Unparseable Provides entry: {raw!r}")
        name, architecture, operator, version = match.groups()
        if architecture is not None:
            raise DependencyValidationError(
                f"Architecture qualifier is not valid in Provides entry {raw!r}"
            )
        if operator not in {None, "="}:
            raise DependencyValidationError(
                f"Unsupported Provides version operator in {raw!r}"
            )
        provided.append((name.lower(), version))
    return provided


def version_satisfies(candidate: str, operator: str, required: str) -> bool:
    try:
        result = subprocess.run(
            ["dpkg", "--compare-versions", candidate, operator, required],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as error:
        raise DependencyValidationError(
            "Required prerequisite 'dpkg' is unavailable; cannot compare package "
            f"versions (is dpkg installed and on PATH?): {error}"
        ) from error
    return result.returncode == 0


def alternative_satisfied(
    alternative: tuple[str, str | None, str | None, str | None],
    packages: dict[str, dict],
    virtual: dict[str, list[tuple[dict, str | None]]],
    native_architecture: str = "aarch64",
) -> bool:
    name, architecture, operator, required = alternative
    candidates: list[tuple[dict, str | None]] = []
    if name in packages:
        candidate = packages[name]
        candidates.append((candidate, candidate["version"]))
    candidates.extend(virtual.get(name, []))
    for candidate, candidate_version in candidates:
        candidate_arch = candidate.get("architecture", "")
        multi_arch = candidate.get("multi_arch", "")
        if architecture == "any" and multi_arch != "allowed":
            continue
        if architecture == "native" and candidate_arch not in {native_architecture, "all"}:
            continue
        if architecture not in {None, "any", "native"} and candidate_arch not in {
            architecture, "all"
        }:
            continue
        if operator is None:
            return True
        if candidate_version is None:
            continue
        if required is not None and version_satisfies(candidate_version, operator, required):
            return True
    return False


def load_package(deb: Path) -> dict:
    return {
        "deb": deb.name,
        "name": deb_field(deb, "Package").lower(),
        "version": deb_field(deb, "Version"),
        "architecture": deb_field(deb, "Architecture"),
        "multi_arch": deb_field(deb, "Multi-Arch"),
        "depends": parse_dependency_field(deb_field(deb, "Depends")),
        "pre_depends": parse_dependency_field(deb_field(deb, "Pre-Depends")),
        "provides": parse_provides(deb_field(deb, "Provides")),
    }


def verify_audit(deb: Path, audits: Path, package: dict, expected_prefix: str) -> dict:
    audit_path = audits / f"{deb.name}.json"
    if not audit_path.is_file():
        raise SystemExit(f"Missing audit report for {deb.name}: {audit_path}")
    try:
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise SystemExit(f"Invalid audit report for {deb.name}: {error}") from error
    expected = {
        "deb": deb.name,
        "package": package["name"],
        "architecture": package["architecture"],
        "multi_arch": package["multi_arch"],
        "version": package["version"],
        "payload_root": expected_prefix,
        "result": "PASS",
        "official_prefix_occurrences": 0,
    }
    for key, value in expected.items():
        if audit.get(key) != value:
            raise SystemExit(
                f"Audit mismatch for {deb.name} field {key!r}: "
                f"got {audit.get(key)!r}, expected {value!r}"
            )
    return audit


def validate_audit_coverage(debs: list[Path], audits: Path) -> None:
    expected = {f"{deb.name}.json" for deb in debs}
    actual = {path.name for path in audits.glob("*.json")}
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing or extra:
        raise SystemExit(
            f"Audit report coverage mismatch: missing={missing}, extra={extra}"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--debs", type=Path, required=True)
    parser.add_argument("--audits", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--expected-architecture", default="aarch64")
    parser.add_argument("--prefix", default=CUSTOM_PREFIX)
    args = parser.parse_args()

    prefix = args.prefix.strip("/")
    if (
        not prefix
        or "\\" in prefix
        or any(part in {"", ".", ".."} for part in prefix.split("/"))
    ):
        raise SystemExit(f"Invalid custom prefix: {args.prefix!r}")
    if prefix != CUSTOM_PREFIX:
        raise SystemExit(
            f"Unsupported package prefix {args.prefix!r}; expected /{CUSTOM_PREFIX}"
        )

    debs = sorted(args.debs.glob("*.deb"))
    if not debs:
        raise SystemExit(f"No .deb files found in {args.debs}")
    validate_audit_coverage(debs, args.audits)

    packages: dict[str, dict] = {}
    virtual: dict[str, list[tuple[dict, str | None]]] = {}
    audits: dict[str, dict] = {}
    dependency_clauses = 0
    unresolved: list[dict] = []

    for deb in debs:
        package = load_package(deb)
        if package["architecture"] not in {args.expected_architecture, "all"}:
            raise SystemExit(
                f"Unexpected architecture for {deb.name}: {package['architecture']}"
            )
        if package["name"] in packages:
            raise SystemExit(
                f"Duplicate package in generated set: {package['name']} "
                f"({packages[package['name']]['deb']} and {deb.name})"
            )
        packages[package["name"]] = package
        audits[deb.name] = verify_audit(deb, args.audits, package, prefix)
        for provided_name, provided_version in package["provides"]:
            virtual.setdefault(provided_name, []).append((package, provided_version))

    for package in packages.values():
        for field_name in ("pre_depends", "depends"):
            for clause in package[field_name]:
                dependency_clauses += 1
                if not any(
                    alternative_satisfied(
                        alternative, packages, virtual, args.expected_architecture
                    )
                    for alternative in clause
                ):
                    unresolved.append({
                        "package": package["name"],
                        "field": field_name,
                        "dependency": " | ".join(
                            (
                                f"{name}:{architecture}" if architecture else name
                            ) + (
                                f" ({operator} {version})" if operator else ""
                            )
                            for name, architecture, operator, version in clause
                        ),
                    })

    if unresolved:
        details = "\n".join(
            f"- {item['package']} {item['field']}: {item['dependency']}"
            for item in unresolved
        )
        raise SystemExit(f"Unresolved generated-package dependencies:\n{details}")

    total_payload_members = sum(
        audit["payload_member_count"] for audit in audits.values()
    )
    report = {
        "schema": 1,
        "prefix": prefix,
        "expected_architecture": args.expected_architecture,
        "package_count": len(packages),
        "dependency_clause_count": dependency_clauses,
        "audited_package_count": len(audits),
        "payload_member_count": total_payload_members,
        "unresolved_dependencies": unresolved,
        "packages": sorted(packages),
        "result": "PASS",
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
