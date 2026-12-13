#!/usr/bin/env python3
"""Audit a Termux .deb for the isolated com.termux.dev installation prefix."""
from __future__ import annotations

import argparse
import io
import json
import posixpath
import subprocess
import tarfile
import tempfile
from pathlib import Path

CUSTOM_PREFIX = "data/data/com.termux.dev/files/usr"
CUSTOM_ABSOLUTE_PREFIX = "/" + CUSTOM_PREFIX
OFFICIAL_PREFIX = b"/data/data/com.termux/files/usr"
PARENT_DIRECTORIES = {".", "data", "data/data", "data/data/com.termux.dev",
                      "data/data/com.termux.dev/files"}
MAINTAINER_SCRIPTS = {"config", "postinst", "postrm", "preinst", "prerm"}


def split_control_list(value: str) -> list[str]:
    return [
        item.strip()
        for item in " ".join(value.split()).split(",")
        if item.strip()
    ]


def run(*args: str, stdout=None) -> str:
    result = subprocess.run(args, check=True, text=True, stdout=stdout, capture_output=stdout is None)
    return result.stdout if stdout is None else ""


def normalize_member(name: str) -> str:
    """Normalize tar member names without allowing traversal above archive root."""
    name = name.removeprefix("./")
    normalized = posixpath.normpath(name)
    if normalized == ".." or normalized.startswith("../") or normalized.startswith("/"):
        return normalized
    return normalized


def valid_payload_path(name: str, is_directory: bool = False) -> bool:
    normalized = normalize_member(name)
    if normalized == CUSTOM_PREFIX:
        return is_directory
    if normalized in PARENT_DIRECTORIES:
        return is_directory
    return normalized.startswith(CUSTOM_PREFIX + "/")


def link_target_stays_in_prefix(member_name: str, target: str, hardlink: bool = False) -> bool:
    if not target or "\x00" in target:
        return False
    if target.startswith("/"):
        normalized = posixpath.normpath(target)
        return normalized == CUSTOM_ABSOLUTE_PREFIX or normalized.startswith(CUSTOM_ABSOLUTE_PREFIX + "/")
    base = "" if hardlink else posixpath.dirname(normalize_member(member_name))
    resolved = posixpath.normpath(posixpath.join(base, target))
    return resolved == CUSTOM_PREFIX or resolved.startswith(CUSTOM_PREFIX + "/")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("deb", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--expected-package", default="termux-licenses")
    parser.add_argument("--expected-architecture", default="all")
    parser.add_argument("--skip-licenses-check", action="store_true")
    args = parser.parse_args()

    deb = args.deb.resolve(strict=True)
    package = run("dpkg-deb", "--field", str(deb), "Package").strip()
    architecture = run("dpkg-deb", "--field", str(deb), "Architecture").strip()
    version = run("dpkg-deb", "--field", str(deb), "Version").strip()
    depends = run("dpkg-deb", "--field", str(deb), "Depends").strip()
    pre_depends = run("dpkg-deb", "--field", str(deb), "Pre-Depends").strip()
    provides = run("dpkg-deb", "--field", str(deb), "Provides").strip()
    multi_arch = run("dpkg-deb", "--field", str(deb), "Multi-Arch").strip()
    if package != args.expected_package or architecture != args.expected_architecture:
        raise SystemExit(
            f"Unexpected package identity: {package}:{architecture} "
            f"(expected {args.expected_package}:{args.expected_architecture})"
        )

    payload = subprocess.run(
        ["dpkg-deb", "--fsys-tarfile", str(deb)],
        check=True, stdout=subprocess.PIPE,
    ).stdout
    members: list[str] = []
    symlinks: list[dict[str, str]] = []
    hardlinks: list[dict[str, str]] = []
    offenders: list[str] = []
    with tempfile.TemporaryDirectory(prefix="termux-deb-audit-") as temp:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:*") as archive:
            for member in archive.getmembers():
                normalized = normalize_member(member.name)
                if not normalized or normalized == ".":
                    continue
                members.append(normalized)
                if not valid_payload_path(member.name, member.isdir()):
                    offenders.append(f"payload path outside custom prefix: {member.name}")
                if member.issym() or member.islnk():
                    link = {"path": member.name, "target": member.linkname}
                    if member.issym():
                        symlinks.append(link)
                    else:
                        hardlinks.append(link)
                    if OFFICIAL_PREFIX.decode() in member.linkname:
                        offenders.append(f"official-prefix link target: {member.name} -> {member.linkname}")
                    if not link_target_stays_in_prefix(member.name, member.linkname, member.islnk()):
                        offenders.append(f"link target escapes custom prefix: {member.name} -> {member.linkname}")
                if member.isfile():
                    stream = archive.extractfile(member)
                    if stream and OFFICIAL_PREFIX in stream.read():
                        offenders.append(f"official prefix embedded in payload file: {member.name}")

        control_dir = Path(temp) / "control"
        run("dpkg-deb", "--control", str(deb), str(control_dir))
        control_files = []
        for path in sorted(control_dir.rglob("*")):
            if not path.is_file():
                continue
            control_files.append(path.relative_to(control_dir).as_posix())
            if OFFICIAL_PREFIX in path.read_bytes():
                offenders.append(f"official prefix embedded in control file: {path.name}")

        maintainer_scripts = sorted(
            name for name in control_files if name in MAINTAINER_SCRIPTS
        )
        conffiles = control_dir / "conffiles"
        conffile_paths = conffiles.read_text().splitlines() if conffiles.exists() else []
        for path in conffile_paths:
            if not path.startswith(CUSTOM_ABSOLUTE_PREFIX + "/"):
                offenders.append(f"conffile outside custom prefix: {path}")

    if not members:
        offenders.append("package payload is empty")
    if not args.skip_licenses_check and not any(
        name.startswith(CUSTOM_PREFIX + "/share/LICENSES/") for name in members
    ):
        offenders.append("expected LICENSES payload was not found under custom prefix")
    if offenders:
        raise SystemExit("Custom-prefix .deb audit failed:\n- " + "\n- ".join(offenders))

    report = {
        "package": package,
        "architecture": architecture,
        "multi_arch": multi_arch,
        "version": version,
        "deb": deb.name,
        "depends": split_control_list(depends),
        "pre_depends": split_control_list(pre_depends),
        "provides": split_control_list(provides),
        "payload_member_count": len(members),
        "payload_root": CUSTOM_PREFIX,
        "control_files": control_files,
        "maintainer_scripts": maintainer_scripts,
        "conffiles": conffile_paths,
        "symlinks": symlinks,
        "hardlinks": hardlinks,
        "licenses_check": not args.skip_licenses_check,
        "official_prefix_occurrences": 0,
        "result": "PASS",
    }
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
