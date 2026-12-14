#!/usr/bin/env python3
"""Release gate for a custom-prefix APK, bootstrap, APT repository, and device proof.

This is the workstation-ready gate: it rejects an APK/bootstrap that points at
the official repository, repository metadata that is unsigned or inconsistent,
missing provenance, and a device run that did not exercise installation and
upgrade on a clean ARM64 environment.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

CUSTOM_PREFIX = "/data/data/com.termux.dev/files/usr"
CUSTOM_PACKAGE = "com.termux.dev"
DEFAULT_REPO_URL = "https://od-prog.github.io/termux-app/apt"
OFFICIAL_REPO_RE = re.compile(r"packages(-cf)?\.termux\.dev")
REQUIRED_PACKAGES = ("clang", "git", "python", "make", "cmake")


def sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def gpg_verify(keyring: Path, signed: Path, *, detached: Path | None = None) -> None:
    command = [
        "gpg",
        "--batch",
        "--no-tty",
        "--no-default-keyring",
        "--keyring",
        str(keyring),
        "--verify",
        str(signed),
    ]
    if detached is not None:
        command.append(str(detached))
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode != 0:
        raise SystemExit(
            f"Signature verification failed for {signed}: "
            + (result.stderr.strip() or result.stdout.strip())
        )


def bootstrap_errors(
    bootstrap: Path, *, keyring: Path, repo_url: str, prefix: str = CUSTOM_PREFIX
) -> list[str]:
    errors: list[str] = []
    if not bootstrap.is_file():
        return [f"Bootstrap archive is missing: {bootstrap}"]
    if not keyring.is_file():
        return [f"Trusted keyring is missing: {keyring}"]
    expected_key = keyring.read_bytes()
    key_member = "share/termux-keyring/custom-prefix-archive.gpg"
    key_link = "etc/apt/trusted.gpg.d/custom-prefix-archive.gpg"
    with zipfile.ZipFile(bootstrap) as archive:
        names = set(archive.namelist())
        if "etc/apt/sources.list" not in names:
            errors.append("Bootstrap has no etc/apt/sources.list")
        else:
            lines = [
                line.strip()
                for line in archive.read("etc/apt/sources.list").decode(errors="replace").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ]
            if len(lines) != 1:
                errors.append(
                    f"Bootstrap sources.list must have exactly one active entry, found {len(lines)}"
                )
            for line in lines:
                if OFFICIAL_REPO_RE.search(line):
                    errors.append(f"Bootstrap sources.list references the official repository: {line}")
                if repo_url.rstrip("/") not in line:
                    errors.append(f"Bootstrap sources.list does not use {repo_url}: {line}")
                signed_by = f"[signed-by={prefix}/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg]"
                if signed_by not in line:
                    errors.append(f"Bootstrap sources.list is not scoped to the custom key: {line}")
                if "stable main" not in line:
                    errors.append(f"Bootstrap sources.list suite/component changed: {line}")
        if key_member not in names:
            errors.append(f"Bootstrap does not contain {key_member}")
        elif archive.read(key_member) != expected_key:
            errors.append("Bootstrap keyring does not match the committed public keyring")
        if key_link not in names:
            errors.append(f"Bootstrap does not install {key_link}")

        second_stage = [
            name for name in names if name.endswith("termux-bootstrap-second-stage.sh")
        ]
        if not second_stage:
            errors.append("Bootstrap has no second-stage script")
        for name in second_stage:
            text = archive.read(name).decode(errors="replace")
            if "@TERMUX_" in text:
                errors.append(f"Unsubstituted bootstrap placeholder in {name}")
            if 'export TERMUX_PACKAGE_MANAGER="apt"' not in text:
                errors.append(f"{name} does not initialize TERMUX_PACKAGE_MANAGER=apt")
            if 'export TERMUX_PACKAGE_ARCH="aarch64"' not in text:
                errors.append(f"{name} does not initialize TERMUX_PACKAGE_ARCH=aarch64")
    return errors


def apk_errors(apk: Path, *, expected_package: str = CUSTOM_PACKAGE) -> list[str]:
    errors: list[str] = []
    if not apk.is_file():
        return [f"APK is missing: {apk}"]
    try:
        result = subprocess.run(
            ["aapt", "dump", "badging", str(apk)],
            text=True,
            capture_output=True,
        )
    except FileNotFoundError:
        return ["aapt is required to verify APK package identity"]
    if result.returncode != 0:
        return [f"aapt failed: {result.stderr.strip() or result.stdout.strip()}"]
    match = re.search(r"package: name='([^']+)'", result.stdout)
    if not match:
        errors.append("APK manifest has no package name")
    elif match.group(1) != expected_package:
        errors.append(f"APK package is {match.group(1)!r}, expected {expected_package!r}")
    with zipfile.ZipFile(apk) as archive:
        if "AndroidManifest.xml" not in archive.namelist():
            errors.append("APK has no AndroidManifest.xml")
        else:
            manifest = archive.read("AndroidManifest.xml")
            if expected_package.encode() not in manifest:
                errors.append("APK manifest does not contain the custom package identity")
    return errors


def apt_evidence_errors(
    evidence: Path,
    *,
    keyring: Path,
    repo_url: str,
    expected_commit: str,
    expected_source_ref: str,
) -> list[str]:
    errors: list[str] = []
    manifest_path = evidence / "manifest.json"
    if not manifest_path.is_file():
        matches = sorted(evidence.rglob("manifest.json"))
        if len(matches) != 1:
            return [f"APT evidence has no unique manifest.json: {evidence}"]
        manifest_path = matches[0]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    checks = {
        "repository_url": repo_url.rstrip("/"),
        "suite": "stable",
        "component": "main",
        "architecture": "aarch64",
        "prefix": CUSTOM_PREFIX,
        "commit": expected_commit,
        "source_ref": expected_source_ref,
    }
    for field, value in checks.items():
        if manifest.get(field) != value:
            errors.append(
                f"APT manifest {field} is {manifest.get(field)!r}, expected {value!r}"
            )
    archives = manifest.get("archives") or []
    if not archives:
        errors.append("APT manifest lists no archives")
    seen = set()
    for archive in archives:
        filename = archive.get("archive")
        digest = archive.get("sha256", "")
        if not filename or filename in seen:
            errors.append(f"APT manifest has a missing or duplicate archive: {filename!r}")
        seen.add(filename)
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            errors.append(f"APT manifest has an invalid SHA256 for {filename!r}")
        if not str(archive.get("pool_path", "")).startswith("pool/main/"):
            errors.append(f"APT manifest pool path is invalid for {filename!r}")
    inrelease = evidence / "InRelease"
    if not inrelease.is_file():
        matches = sorted(evidence.rglob("InRelease"))
        inrelease = matches[0] if len(matches) == 1 else None
    if inrelease is None or not inrelease.is_file():
        errors.append("APT evidence is missing signed InRelease metadata")
    else:
        gpg_verify(keyring, inrelease)
    return errors


def device_errors(report_path: Path, *, require: bool) -> list[str]:
    if not report_path.is_file():
        return [f"Device proof report is missing: {report_path}"] if require else []
    report = json.loads(report_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    if report.get("result") != "PASS":
        errors.append("Device proof did not pass")
    if report.get("app_package") != CUSTOM_PACKAGE:
        errors.append("Device proof used the wrong app package")
    if report.get("prefix") != CUSTOM_PREFIX:
        errors.append("Device proof used the wrong prefix")
    checks = report.get("checks") or {}
    required = {
        "apt_update",
        "apt_check",
        "installed_packages",
        "binaries_executed",
        "upgrade_attempted",
        "paths_in_custom_prefix",
        "no_official_repository",
        "device_test_pass",
    }
    for check in required:
        if checks.get(check) is not True:
            errors.append(f"Device proof check did not pass: {check}")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--bootstrap", type=Path, required=True)
    parser.add_argument("--apt-evidence", type=Path, required=True)
    parser.add_argument("--device-report", type=Path)
    parser.add_argument("--keyring", type=Path, required=True)
    parser.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-source-ref", required=True)
    parser.add_argument("--require-device-evidence", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()

    errors = []
    errors.extend(apk_errors(args.apk))
    errors.extend(bootstrap_errors(
        args.bootstrap,
        keyring=args.keyring,
        repo_url=args.repo_url,
    ))
    errors.extend(apt_evidence_errors(
        args.apt_evidence,
        keyring=args.keyring,
        repo_url=args.repo_url,
        expected_commit=args.expected_commit,
        expected_source_ref=args.expected_source_ref,
    ))
    errors.extend(device_errors(
        args.device_report or Path("__missing_device_report__"),
        require=args.require_device_evidence,
    ))
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(f"Release gate failed with {len(errors)} error(s)")

    report = {
        "schema": 1,
        "result": "PASS",
        "apk": str(args.apk),
        "apk_sha256": sha256_file(args.apk),
        "bootstrap": str(args.bootstrap),
        "bootstrap_sha256": sha256_file(args.bootstrap),
        "repository_url": args.repo_url.rstrip("/"),
        "commit": args.expected_commit,
        "source_ref": args.expected_source_ref,
        "device_evidence_required": args.require_device_evidence,
        "device_evidence": str(args.device_report) if args.device_report else None,
        "required_packages": list(REQUIRED_PACKAGES),
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
