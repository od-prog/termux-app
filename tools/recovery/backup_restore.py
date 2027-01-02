#!/usr/bin/env python3
"""Create and safely stage/verify a CZ custom-prefix backup without touching a device."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import shutil
import stat
import sys
import tarfile

APP_ID = "com.termux.dev"
PREFIX = "/data/data/com.termux.dev/files/usr"
MANIFEST = "backup-manifest.json"
REQUIRED = ("usr/bin/dpkg", "usr/var/lib/dpkg/status", "home", "metadata.json")

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def metadata_for(root: Path) -> dict:
    data = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
    if data.get("application_id") != APP_ID or data.get("prefix") != PREFIX:
        raise ValueError("snapshot metadata does not identify the CZ custom application and prefix")
    return data

def inventory(root: Path) -> list[dict]:
    entries = []
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        if rel == MANIFEST:
            continue
        mode = stat.S_IMODE(path.lstat().st_mode)
        if path.is_symlink():
            target = os.readlink(path)
            validate_link(rel, target)
            entries.append({"path": rel, "type": "symlink", "target": target})
        elif path.is_dir():
            entries.append({"path": rel, "type": "directory", "mode": mode})
        elif path.is_file():
            entries.append({"path": rel, "type": "file", "mode": mode, "size": path.stat().st_size, "sha256": sha256(path)})
        else:
            raise ValueError(f"unsupported special file in backup: {rel}")
    return entries

def validate_link(name: str, target: str) -> None:
    if not target or target.startswith("/"):
        raise ValueError(f"absolute or empty symlink target is not allowed: {name}")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
    if resolved == ".." or resolved.startswith("../") or not (resolved == "usr" or resolved.startswith("usr/") or resolved == "home" or resolved.startswith("home/")):
        raise ValueError(f"symlink escapes the backup root: {name} -> {target}")

def validate_snapshot(root: Path) -> dict:
    if not root.is_dir():
        raise ValueError("snapshot source must be a directory")
    for rel in REQUIRED:
        if not (root / rel).exists():
            raise ValueError(f"snapshot is missing required path: {rel}")
    if not (root / "usr/bin/dpkg").is_file():
        raise ValueError("snapshot is missing usr/bin/dpkg")
    if not (root / "usr/var/lib/dpkg/status").is_file():
        raise ValueError("snapshot is missing dpkg status database")
    metadata = metadata_for(root)
    return metadata

def create_backup(source: Path, archive: Path) -> dict:
    source = source.resolve()
    archive = archive.resolve()
    if archive == source or source in archive.parents:
        raise ValueError("backup archive must be outside the snapshot source directory")
    metadata = validate_snapshot(source)
    entries = inventory(source)
    manifest = {"schema": 1, "application_id": APP_ID, "prefix": PREFIX, "entries": entries}
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as tar:
        for name in ("usr", "home", "metadata.json"):
            tar.add(source / name, arcname=name, recursive=True)
        payload = json.dumps(manifest, sort_keys=True, indent=2).encode() + b"\n"
        import io
        info = tarfile.TarInfo(MANIFEST)
        info.size = len(payload)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(payload))
    return {"result": "PASS", "application_id": APP_ID, "prefix": PREFIX,
            "entries": len(entries), "archive": str(archive), "archive_sha256": sha256(archive),
            "device_touched": False, "metadata": metadata}

def safe_members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = tar.getmembers()
    names = set()
    types = {}
    for member in members:
        name = member.name.rstrip("/")
        path = PurePosixPath(name)
        raw_parts = name.split("/")
        if not name or path.is_absolute() or any(part in ("", ".", "..") for part in raw_parts):
            raise ValueError(f"unsafe archive path: {member.name!r}")
        if path.parts[0] not in ("usr", "home", "metadata.json", MANIFEST):
            raise ValueError(f"unexpected top-level archive path: {member.name!r}")
        if name in names:
            raise ValueError(f"duplicate archive path: {name}")
        names.add(name)
        if member.isdir():
            types[name] = "directory"
        elif member.isfile():
            types[name] = "file"
        elif member.issym():
            types[name] = "symlink"
            validate_link(name, member.linkname)
        else:
            raise ValueError(f"unsupported archive entry type: {name}")
    for name in names:
        parts = PurePosixPath(name).parts
        for index in range(1, len(parts)):
            parent = PurePosixPath(*parts[:index]).as_posix()
            if types.get(parent) == "symlink":
                raise ValueError(f"archive path descends through symlink: {name}")
    if "usr" not in types or types["usr"] != "directory" or "home" not in types or types["home"] != "directory":
        raise ValueError("archive must contain usr/ and home/ directories")
    if types.get("metadata.json") != "file" or types.get(MANIFEST) != "file":
        raise ValueError("archive must contain metadata.json and backup manifest")
    return members

def restore_backup(archive: Path, destination: Path, expected_sha256: str | None = None) -> dict:
    if not archive.is_file():
        raise ValueError("backup archive does not exist")
    archive_hash = sha256(archive)
    if expected_sha256 and archive_hash.lower() != expected_sha256.replace(":", "").lower():
        raise ValueError("backup archive SHA-256 does not match expected value")
    destination = destination.resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("restore destination must be absent or empty")
    destination.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = safe_members(tar)
            meta_member = tar.extractfile("metadata.json")
            manifest_member = tar.extractfile(MANIFEST)
            if meta_member is None or manifest_member is None:
                raise ValueError("backup metadata or manifest cannot be read")
            metadata = json.loads(meta_member.read())
            manifest = json.loads(manifest_member.read())
            if metadata.get("application_id") != APP_ID or metadata.get("prefix") != PREFIX:
                raise ValueError("backup belongs to a different application or prefix")
            if manifest.get("schema") != 1 or manifest.get("application_id") != APP_ID or manifest.get("prefix") != PREFIX:
                raise ValueError("backup manifest identity or schema is invalid")
            for member in sorted(members, key=lambda m: (len(PurePosixPath(m.name.rstrip("/")).parts), m.name)):
                name = member.name.rstrip("/")
                target = destination / name
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    os.chmod(target, member.mode & 0o777)
                elif member.issym():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(member.linkname, target)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    stream = tar.extractfile(member)
                    if stream is None:
                        raise ValueError(f"cannot read archive member: {name}")
                    with target.open("xb") as output:
                        shutil.copyfileobj(stream, output)
                    os.chmod(target, member.mode & 0o777)
        expected_entries = manifest.get("entries")
        actual_entries = inventory(destination)
        if actual_entries != expected_entries:
            shutil.rmtree(destination, ignore_errors=True)
            raise ValueError("restored snapshot does not match its backup manifest")
        validate_snapshot(destination)
        return {"result": "PASS", "application_id": APP_ID, "prefix": PREFIX,
                "archive_sha256": archive_hash, "restored_entries": len(actual_entries),
                "destination": str(destination), "device_touched": False}
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup")
    backup.add_argument("--source", type=Path, required=True)
    backup.add_argument("--archive", type=Path, required=True)
    restore = sub.add_parser("restore")
    restore.add_argument("--archive", type=Path, required=True)
    restore.add_argument("--destination", type=Path, required=True)
    restore.add_argument("--expected-sha256")
    args = parser.parse_args()
    try:
        result = (create_backup(args.source, args.archive) if args.command == "backup"
                  else restore_backup(args.archive, args.destination, args.expected_sha256))
    except (OSError, ValueError, tarfile.TarError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
