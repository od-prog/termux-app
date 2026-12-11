#!/usr/bin/env python3
"""Audit a Termux .deb for the isolated com.termux.dev installation prefix."""
from __future__ import annotations

import argparse
import json
import subprocess
import tarfile
import tempfile
from pathlib import Path

CUSTOM_PREFIX = "data/data/com.termux.dev/files/usr"
OFFICIAL_PREFIX = b"/data/data/com.termux/files/usr"


def run(*args: str, stdout=None) -> str:
    result = subprocess.run(args, check=True, text=True, stdout=stdout, capture_output=stdout is None)
    return result.stdout if stdout is None else ""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("deb", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    deb = args.deb.resolve(strict=True)
    package = run("dpkg-deb", "--field", str(deb), "Package").strip()
    architecture = run("dpkg-deb", "--field", str(deb), "Architecture").strip()
    version = run("dpkg-deb", "--field", str(deb), "Version").strip()
    if package != "termux-licenses" or architecture != "all":
        raise SystemExit(f"Unexpected proof package identity: {package}:{architecture}")

    payload = subprocess.run(
        ["dpkg-deb", "--fsys-tarfile", str(deb)],
        check=True, stdout=subprocess.PIPE,
    ).stdout
    members = []
    offenders = []
    with tempfile.TemporaryDirectory(prefix="termux-deb-audit-") as temp:
        with tarfile.open(fileobj=__import__("io").BytesIO(payload), mode="r:*") as archive:
            for member in archive.getmembers():
                name = member.name.removeprefix("./").rstrip("/")
                if not name:
                    continue
                members.append(name)
                if name != CUSTOM_PREFIX and not name.startswith(CUSTOM_PREFIX + "/"):
                    offenders.append(f"payload path outside custom prefix: {member.name}")
                if member.issym() or member.islnk():
                    if OFFICIAL_PREFIX.decode() in member.linkname:
                        offenders.append(f"official-prefix link target: {member.name} -> {member.linkname}")
                if member.isfile():
                    stream = archive.extractfile(member)
                    if stream and OFFICIAL_PREFIX in stream.read():
                        offenders.append(f"official prefix embedded in payload file: {member.name}")

        control_dir = Path(temp) / "control"
        control_dir.mkdir()
        run("dpkg-deb", "--control", str(deb), str(control_dir))
        control_files = []
        for path in sorted(control_dir.rglob("*")):
            if not path.is_file():
                continue
            control_files.append(path.relative_to(control_dir).as_posix())
            if OFFICIAL_PREFIX in path.read_bytes():
                offenders.append(f"official prefix embedded in control file: {path.name}")

        conffiles = control_dir / "conffiles"
        conffile_paths = conffiles.read_text().splitlines() if conffiles.exists() else []
        for path in conffile_paths:
            if not path.startswith("/data/data/com.termux.dev/files/usr/"):
                offenders.append(f"conffile outside custom prefix: {path}")

    if not members:
        offenders.append("package payload is empty")
    if not any(name.startswith(CUSTOM_PREFIX + "/share/LICENSES/") for name in members):
        offenders.append("expected LICENSES payload was not found under custom prefix")
    if offenders:
        raise SystemExit("Custom-prefix .deb audit failed:\n- " + "\n- ".join(offenders))

    report = {
        "package": package,
        "architecture": architecture,
        "version": version,
        "deb": deb.name,
        "payload_member_count": len(members),
        "payload_root": CUSTOM_PREFIX,
        "control_files": control_files,
        "conffiles": conffile_paths,
        "official_prefix_occurrences": 0,
        "result": "PASS",
    }
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
