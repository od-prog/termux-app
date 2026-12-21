#!/usr/bin/env python3
"""Release gate for a custom-prefix APK, bootstrap, APT repository, and device proof.

This is the workstation-ready gate: it rejects an APK with the wrong package
identity or a bootstrap that points at the official repository, repository
metadata that is unsigned or inconsistent, missing provenance, and a device run
that did not exercise installation and upgrade on a clean ARM64 environment.
"""
from __future__ import annotations

import argparse
import json
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from apt_repository import (  # noqa: E402
    parse_packages_index,
    parse_release,
    pool_filename,
    verify_checksums,
)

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


def gpg_decrypt(keyring: Path, inrelease: Path) -> tuple[bytes | None, str | None]:
    command = [
        "gpg",
        "--batch",
        "--no-tty",
        "--no-default-keyring",
        "--keyring",
        str(keyring),
        "--decrypt",
        str(inrelease),
    ]
    try:
        result = subprocess.run(command, capture_output=True)
    except FileNotFoundError:
        return None, "gpg is required to verify InRelease signatures"
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or result.stdout.decode(
            "utf-8", "replace"
        ).strip()
        return None, f"Signature verification failed for {inrelease}: {detail}"
    return result.stdout, None


def bootstrap_errors(
    bootstrap: Path, *, keyring: Path, repo_url: str, prefix: str = CUSTOM_PREFIX
) -> list[str]:
    errors: list[str] = []
    if not bootstrap.is_file():
        return [f"Bootstrap archive is missing: {bootstrap}"]
    if not keyring.is_file():
        return [f"Trusted keyring is missing: {keyring}"]
    expected_key = keyring.read_bytes()
    repo_url = repo_url.rstrip("/")
    key_member = "share/termux-keyring/custom-prefix-archive.gpg"
    key_target = f"{prefix}/{key_member}"
    key_link = "etc/apt/trusted.gpg.d/custom-prefix-archive.gpg"
    expected_source = (
        f"deb [signed-by={prefix}/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg] "
        f"{repo_url} stable main"
    )
    with zipfile.ZipFile(bootstrap) as archive:
        names = set(archive.namelist())
        source_members = {"etc/apt/sources.list"} | {
            name
            for name in names
            if name.startswith("etc/apt/sources.list.d/") and not name.endswith("/")
        }
        if "etc/apt/sources.list" not in names:
            errors.append("Bootstrap has no etc/apt/sources.list")
        active_entries: list[tuple[str, str]] = []
        for member in sorted(source_members):
            if member not in names:
                continue
            try:
                text = archive.read(member).decode("utf-8")
            except UnicodeDecodeError:
                errors.append(f"Bootstrap {member} is not valid UTF-8")
                continue
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                active_entries.append((member, stripped))
        if len(active_entries) != 1:
            errors.append(
                "Bootstrap apt configuration must have exactly one active entry, "
                f"found {len(active_entries)}"
            )
        for member, line in active_entries:
            if OFFICIAL_REPO_RE.search(line):
                errors.append(f"Bootstrap {member} references the official repository: {line}")
                continue
            normalized = " ".join(line.split())
            if normalized != expected_source:
                errors.append(
                    f"Bootstrap {member} source does not exactly match the signed "
                    f"custom repository entry: {line}"
                )
        if key_member not in names:
            errors.append(f"Bootstrap does not contain {key_member}")
        elif archive.read(key_member) != expected_key:
            errors.append("Bootstrap keyring does not match the committed public keyring")
        if key_link in names:
            info = archive.getinfo(key_link)
            link_target = archive.read(key_link).decode("utf-8", "replace").strip()
            is_symlink = stat.S_ISLNK((info.external_attr >> 16) & 0o170000)
            if is_symlink:
                if link_target != key_target:
                    errors.append(
                        f"Bootstrap keyring symlink points to {link_target!r}, "
                        f"expected {key_target!r}"
                    )
            elif archive.read(key_link) != expected_key:
                errors.append(
                    "Bootstrap trusted keyring file does not match the committed public keyring"
                )
        elif "SYMLINKS.txt" in names:
            try:
                symlinks = archive.read("SYMLINKS.txt").decode("utf-8")
            except UnicodeDecodeError:
                errors.append("Bootstrap SYMLINKS.txt is not valid UTF-8")
            else:
                link_target = None
                for line in symlinks.splitlines():
                    if "\u2190" not in line:
                        continue
                    target, link = line.split("\u2190", 1)
                    normalized_link = link.strip()
                    while normalized_link.startswith("./"):
                        normalized_link = normalized_link[2:]
                    if normalized_link == key_link:
                        link_target = target.strip()
                        break
                if link_target is None:
                    errors.append(f"Bootstrap does not install {key_link}")
                elif link_target != key_target:
                    errors.append(
                        f"Bootstrap keyring symlink points to {link_target!r}, "
                        f"expected {key_target!r}"
                    )
        else:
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
            manager_forms = (
                'export TERMUX_PACKAGE_MANAGER="apt"',
                'export TERMUX_PACKAGE_MANAGER="${TERMUX_PACKAGE_MANAGER:-apt}"',
            )
            if not any(form in text for form in manager_forms):
                errors.append(f"{name} does not initialize TERMUX_PACKAGE_MANAGER=apt")
            arch_forms = (
                'export TERMUX_PACKAGE_ARCH="aarch64"',
                'export TERMUX_PACKAGE_ARCH="${TERMUX_PACKAGE_ARCH:-aarch64}"',
            )
            if not any(form in text for form in arch_forms):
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
            identities = (
                expected_package.encode("utf-8"),
                expected_package.encode("utf-16le"),
            )
            if not any(identity in manifest for identity in identities):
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
    manifest_archives: dict[str, dict] = {}
    for archive in archives:
        if not isinstance(archive, dict):
            errors.append("APT manifest has a non-object archive entry")
            continue
        filename = archive.get("archive")
        digest = archive.get("sha256", "")
        pool_path = str(archive.get("pool_path", ""))
        if not filename or filename in seen:
            errors.append(f"APT manifest has a missing or duplicate archive: {filename!r}")
        seen.add(filename)
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            errors.append(f"APT manifest has an invalid SHA256 for {filename!r}")
        if not pool_path.startswith("pool/main/") or ".." in Path(pool_path).parts:
            errors.append(f"APT manifest pool path is invalid for {filename!r}")
        if pool_path in manifest_archives:
            errors.append(f"APT manifest has duplicate pool path: {pool_path}")
        if not isinstance(archive.get("size"), int) or archive.get("size", 0) <= 0:
            errors.append(f"APT manifest has an invalid size for {filename!r}")
        manifest_archives[pool_path] = archive

    inrelease = evidence / "InRelease"
    if not inrelease.is_file():
        matches = sorted(evidence.rglob("InRelease"))
        inrelease = matches[0] if len(matches) == 1 else None
    if inrelease is None or not inrelease.is_file():
        errors.append("APT evidence is missing signed InRelease metadata")
        return errors

    signed_release, gpg_error = gpg_decrypt(keyring, inrelease)
    if gpg_error:
        errors.append(gpg_error)
        return errors
    assert signed_release is not None

    dists_root = inrelease.parent
    release_path = dists_root / "Release"
    if release_path.is_file() and release_path.read_bytes() != signed_release:
        errors.append("APT Release file does not match the signed InRelease cleartext")
    try:
        release_fields, checksums = parse_release(signed_release)
    except SystemExit as error:
        errors.append(f"Invalid signed InRelease metadata: {error}")
        return errors
    expected_release = {
        "Suite": "stable",
        "Codename": "stable",
        "Architectures": "aarch64",
        "Components": "main",
    }
    for field, value in expected_release.items():
        if release_fields.get(field) != value:
            errors.append(
                f"APT Release {field} is {release_fields.get(field)!r}, expected {value!r}"
            )
    packages_relative = "main/binary-aarch64/Packages"
    packages_gz_relative = packages_relative + ".gz"
    for relative in (packages_relative, packages_gz_relative):
        if relative not in checksums:
            errors.append(f"APT Release does not checksum {relative}")
    errors.extend(
        f"APT Release index: {error}" for error in verify_checksums(dists_root, checksums)
    )

    packages_path = dists_root / packages_relative
    if not packages_path.is_file():
        errors.append(f"APT evidence is missing {packages_relative}")
        return errors
    try:
        stanzas = parse_packages_index(packages_path.read_bytes())
    except SystemExit as error:
        errors.append(f"Invalid Packages index: {error}")
        return errors
    if not stanzas:
        errors.append("APT Packages index is empty")
    index_archives: dict[str, tuple[str, int, str]] = {}
    indexed_packages: set[str] = set()
    for stanza in stanzas:
        filename = stanza.get("Filename")
        digest = stanza.get("SHA256")
        size_text = stanza.get("Size")
        package = stanza.get("Package")
        if not filename or not digest or not size_text or not package:
            errors.append(f"APT Packages stanza is missing required fields: {stanza.get('Package')!r}")
            continue
        try:
            size = int(size_text)
        except ValueError:
            errors.append(f"APT Packages stanza has non-numeric Size for {filename}")
            continue
        if filename in index_archives:
            errors.append(f"APT Packages has duplicate Filename: {filename}")
            continue
        index_archives[filename] = (digest, size, package)
        indexed_packages.add(package)
    for required_package in REQUIRED_PACKAGES:
        if required_package not in indexed_packages:
            errors.append(
                f"APT repository does not provide required package: {required_package}"
            )
    for pool_path in sorted(set(manifest_archives) - set(index_archives)):
        errors.append(f"APT manifest archive is not in the signed Packages index: {pool_path}")
    for pool_path in sorted(set(index_archives) - set(manifest_archives)):
        errors.append(f"Signed Packages index has an archive missing from the manifest: {pool_path}")
    for pool_path in sorted(set(index_archives) & set(manifest_archives)):
        digest, size, _ = index_archives[pool_path]
        archive = manifest_archives[pool_path]
        if archive.get("sha256") != digest:
            errors.append(f"APT manifest SHA256 disagrees with signed Packages for {pool_path}")
        if archive.get("size") != size:
            errors.append(f"APT manifest size disagrees with signed Packages for {pool_path}")
        try:
            expected_pool_name = pool_filename(str(archive.get("archive", "")))
        except SystemExit as error:
            errors.append(f"APT manifest archive name is invalid for {pool_path}: {error}")
        else:
            if Path(pool_path).name != expected_pool_name:
                errors.append(f"APT manifest archive name disagrees with pool path {pool_path}")
    return errors


def device_errors(
    report_path: Path | None,
    *,
    require: bool,
    expected_apk_sha256: str | None = None,
    expected_commit: str | None = None,
) -> list[str]:
    if report_path is None:
        return ["Device proof report is required"] if require else []
    if not report_path.is_file():
        return [f"Device proof report is missing: {report_path}"]
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        return [f"Device proof report is not valid JSON: {error}"]
    errors: list[str] = []
    if report.get("result") != "PASS":
        errors.append("Device proof did not pass")
    if report.get("app_package") != CUSTOM_PACKAGE:
        errors.append("Device proof used the wrong app package")
    if report.get("prefix") != CUSTOM_PREFIX:
        errors.append("Device proof used the wrong prefix")
    if expected_apk_sha256 is not None and report.get("apk_sha256") != expected_apk_sha256:
        errors.append("Device proof does not match the APK under test (apk_sha256)")
    if expected_commit is not None and report.get("commit") != expected_commit:
        errors.append("Device proof does not match the expected commit")
    device = report.get("device") or {}
    abis = {
        token.strip().lower()
        for token in str(device.get("ro.product.cpu.abilist", "")).split(",")
        if token.strip()
    }
    if not abis.intersection({"arm64-v8a", "arm64", "aarch64"}):
        errors.append("Device proof does not record an ARM64/aarch64 ABI")
    checks = report.get("checks") or {}
    required = {
        "apt_update",
        "apt_check",
        "installed_packages",
        "binaries_executed",
        "upgrade_attempted",
        "genuine_upgrade",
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
    apk_sha256 = sha256_file(args.apk) if args.apk.is_file() else None
    errors.extend(device_errors(
        args.device_report,
        require=args.require_device_evidence,
        expected_apk_sha256=apk_sha256,
        expected_commit=args.expected_commit,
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
