#!/usr/bin/env python3
"""Declare missing ELF runtime dependencies in custom-prefix package metadata.

Only the Debian control archive is rewritten. The payload archive and all
unaffected members remain byte-for-byte identical, and every rewrite is
recorded with its original and repaired archive digests.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import lzma
import os
import tarfile
from pathlib import Path

from apt_repository import add_runtime_dependencies
from custom_prefix_runtime_dependencies import discover_runtime_dependencies
from validate_custom_prefix_package_set import load_package

AR_GLOBAL_HEADER = b"!<arch>\n"
AR_HEADER_SIZE = 60


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_ar(data: bytes) -> list[tuple[str, bytes, bytes]]:
    if not data.startswith(AR_GLOBAL_HEADER):
        raise SystemExit("Archive is not a Debian ar archive")
    members: list[tuple[str, bytes, bytes]] = []
    offset = len(AR_GLOBAL_HEADER)
    while offset < len(data):
        if offset + AR_HEADER_SIZE > len(data):
            raise SystemExit("Truncated ar member header")
        header = data[offset : offset + AR_HEADER_SIZE]
        if header[58:60] != b"`\n":
            raise SystemExit("Malformed ar member header trailer")
        name = header[:16].decode("ascii", "replace").strip()
        try:
            size = int(header[48:58].decode("ascii").strip())
        except ValueError as error:
            raise SystemExit(f"Malformed ar member size for {name!r}") from error
        start = offset + AR_HEADER_SIZE
        end = start + size
        if end > len(data):
            raise SystemExit(f"Truncated ar member: {name!r}")
        members.append((name, header, data[start:end]))
        offset = end + (size % 2)
    return members


def build_ar(members: list[tuple[bytes, bytes]]) -> bytes:
    chunks = [AR_GLOBAL_HEADER]
    for header, payload in members:
        if len(header) != AR_HEADER_SIZE or header[58:60] != b"`\n":
            raise SystemExit("Malformed ar member header while rebuilding")
        size_field = f"{len(payload):<10d}".encode("ascii")
        chunks.append(header[:48] + size_field + header[58:])
        chunks.append(payload)
        if len(payload) % 2:
            chunks.append(b"\n")
    return b"".join(chunks)


def update_control_tar(raw_tar: bytes, dependencies: list[str]) -> bytes:
    output = io.BytesIO()
    found = False
    with tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:") as source:
        with tarfile.open(fileobj=output, mode="w:", format=source.format) as target:
            for info in source.getmembers():
                payload = None
                if info.isfile():
                    extracted = source.extractfile(info)
                    if extracted is None:
                        raise SystemExit(f"Unable to read control tar member: {info.name}")
                    payload = extracted.read()
                if info.isfile() and info.name in {"control", "./control"}:
                    control = payload.decode("utf-8")
                    payload = add_runtime_dependencies(control, dependencies).encode("utf-8")
                    info.size = len(payload)
                    found = True
                target.addfile(info, io.BytesIO(payload) if payload is not None else None)
    if not found:
        raise SystemExit("Control archive does not contain a control file")
    return output.getvalue()


def rewrite_control_member(member_name: str, payload: bytes, dependencies: list[str]) -> bytes:
    name = member_name.rstrip("/")
    if not name.startswith("control.tar"):
        raise SystemExit(f"Unexpected control archive member: {member_name!r}")
    suffix = name[len("control.tar") :]
    if suffix == ".xz":
        raw = lzma.decompress(payload)
        updated = update_control_tar(raw, dependencies)
        return lzma.compress(updated, format=lzma.FORMAT_XZ, preset=6)
    if suffix == ".gz":
        raw = gzip.decompress(payload)
        updated = update_control_tar(raw, dependencies)
        return gzip.compress(updated, mtime=0)
    if suffix == "":
        return update_control_tar(payload, dependencies)
    raise SystemExit(
        f"Unsupported control archive compression {suffix!r}; expected none, .gz, or .xz"
    )


def rewrite_deb(data: bytes, dependencies: list[str]) -> tuple[bytes, bytes]:
    parsed = parse_ar(data)
    rebuilt: list[tuple[bytes, bytes]] = []
    original_data_members: dict[str, bytes] = {}
    rewritten_control = False
    for name, header, payload in parsed:
        stripped = name.rstrip("/")
        if stripped == "control.tar" or stripped.startswith("control.tar."):
            if rewritten_control:
                raise SystemExit("Debian archive has multiple control members")
            payload = rewrite_control_member(name, payload, dependencies)
            rewritten_control = True
        elif stripped.startswith("data.tar"):
            original_data_members[stripped] = payload
        rebuilt.append((header, payload))
    if not rewritten_control:
        raise SystemExit("Debian archive has no control.tar member")
    result = build_ar(rebuilt)
    reparsed = parse_ar(result)
    for name, _header, payload in reparsed:
        stripped = name.rstrip("/")
        if stripped in original_data_members and payload != original_data_members[stripped]:
            raise SystemExit(f"Payload archive changed unexpectedly: {stripped}")
        if stripped.startswith("data.tar") and original_data_members.get(stripped) != payload:
            raise SystemExit(f"Payload archive changed unexpectedly: {stripped}")
    return result, next(
        payload
        for name, _header, payload in reparsed
        if name.rstrip("/").startswith("control.tar")
    )


def repair_archives(debs_dir: Path, report_path: Path) -> dict:
    debs = sorted(debs_dir.glob("*.deb"))
    if not debs:
        raise SystemExit(f"No .deb archives found in {debs_dir}")
    overrides = discover_runtime_dependencies(debs)
    by_package: dict[str, dict] = {}
    for override in overrides:
        record = by_package.setdefault(
            override["package"],
            {"dependencies": set(), "sonames": set(), "referenced_by": set()},
        )
        record["dependencies"].add(override["dependency"])
        record["sonames"].update(override["sonames"])
        record["referenced_by"].update(override["referenced_by"])

    repaired: list[dict] = []
    for deb in debs:
        package_name = load_package(deb)["name"]
        record = by_package.get(package_name)
        if record is None:
            continue
        dependencies = sorted(record["dependencies"])
        original = deb.read_bytes()
        original_sha256 = sha256_bytes(original)
        original_size = len(original)
        repaired_bytes, _control_archive = rewrite_deb(original, dependencies)
        if repaired_bytes == original:
            raise SystemExit(f"Metadata repair made no change for {deb.name}")
        temp_path = deb.with_name(deb.name + ".repair-tmp")
        try:
            temp_path.write_bytes(repaired_bytes)
            os.replace(temp_path, deb)
        finally:
            temp_path.unlink(missing_ok=True)
        repaired.append(
            {
                "archive": deb.name,
                "package": package_name,
                "added_dependencies": dependencies,
                "sonames": sorted(record["sonames"]),
                "referenced_by": sorted(record["referenced_by"]),
                "original_sha256": original_sha256,
                "original_size": original_size,
                "repaired_sha256": sha256_bytes(repaired_bytes),
                "repaired_size": len(repaired_bytes),
            }
        )

    remaining = discover_runtime_dependencies(debs)
    if remaining:
        details = ", ".join(
            f"{item['package']}->{item['dependency']}" for item in remaining
        )
        raise SystemExit(f"Undeclared runtime dependencies remain after repair: {details}")

    report = {
        "schema": 1,
        "result": "PASS",
        "repaired_package_count": len(repaired),
        "repaired_archives": repaired,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debs", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = repair_archives(args.debs, args.report)
    print(
        json.dumps(
            {
                "result": report["result"],
                "repaired_package_count": report["repaired_package_count"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
