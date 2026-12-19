#!/usr/bin/env python3
"""Validate and seed a custom-prefix .deb cache into a package-builder container."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path


def run(*args: str, cwd: Path | None = None) -> str:
    try:
        result = subprocess.run(
            args, cwd=cwd, check=True, text=True, capture_output=True
        )
    except subprocess.CalledProcessError as error:
        details = [
            part.strip()
            for part in (error.stdout, error.stderr)
            if part and part.strip()
        ]
        command = " ".join(str(part) for part in args)
        raise SystemExit(
            f"Command failed ({error.returncode}): {command}\n"
            + ("\n".join(details) if details else str(error))
        ) from error
    return result.stdout.strip()

def deb_field(deb: Path, field: str) -> str:
    return run("dpkg-deb", "--field", str(deb), field)


def validate_manifest(manifest: dict, expected: dict) -> None:
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise SystemExit(
                f"Deb cache manifest mismatch for {key!r}: "
                f"got {manifest.get(key)!r}, expected {value!r}"
            )


def validate_package_count(manifest: dict, debs: list[Path]) -> None:
    if manifest.get("package_count") != len(debs):
        raise SystemExit(
            f"Deb cache manifest package_count mismatch: "
            f"{manifest.get('package_count')!r} != {len(debs)}"
        )


def validate_checksum_coverage(cache: Path, debs: list[Path] | None = None) -> dict[str, str]:
    listed: dict[str, str] = {}
    for line in (cache / "sha256sums").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            raise SystemExit(f"Malformed deb cache checksum line: {line!r}")
        digest, name = parts
        name = name.lstrip("*")
        relative = Path(name)
        if relative.is_absolute() or not relative.parts or ".." in relative.parts:
            raise SystemExit(f"Unsafe deb cache checksum path: {name!r}")
        if name in listed:
            raise SystemExit(f"Duplicate deb cache checksum entry: {name}")
        listed[name] = digest
    if debs is not None:
        expected_debs = {deb.name for deb in debs}
        if set(listed) != expected_debs:
            raise SystemExit("Deb cache checksum coverage mismatch")
        return listed
    actual: set[str] = set()
    for path in cache.rglob("*"):
        if path.is_symlink():
            raise SystemExit(f"Symlinks are not permitted in deb cache: {path}")
        relative = path.relative_to(cache).as_posix()
        if path.is_file() and relative not in {"sha256sums", "DEB_CACHE_COMPLETE"}:
            actual.add(relative)
    if set(listed) != actual:
        raise SystemExit(
            "Deb cache checksum coverage mismatch: "
            f"missing={sorted(actual - set(listed))}, "
            f"unexpected={sorted(set(listed) - actual)}"
        )
    for name, expected_digest in listed.items():
        target = cache / name
        if not target.is_file() or sha256_file(target) != expected_digest:
            raise SystemExit(f"Deb cache checksum verification failed: {name}")
    return listed


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_cached_provenance(
    cache: Path, debs: list[Path], expected: dict, checksums: dict[str, str]
) -> Path:
    provenance = cache / "provenance"
    if not provenance.is_dir():
        raise SystemExit("Deb cache is missing its original provenance directory")
    expected_packages: set[str] = set()
    for deb in debs:
        package = deb_field(deb, "Package")
        version = deb_field(deb, "Version")
        architecture = deb_field(deb, "Architecture")
        if package in expected_packages:
            raise SystemExit(f"Duplicate package in deb cache provenance: {package}")
        expected_packages.add(package)
        record_path = provenance / f"{package}.json"
        if not record_path.is_file():
            raise SystemExit(f"Cached provenance is missing for {package}")
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise SystemExit(f"Invalid cached provenance for {package}: {error}") from error
        identity = {
            "deb": deb.name,
            "package": package,
            "version": version,
            "architecture": architecture,
            "sha256": checksums.get(deb.name),
            "prefix": expected["prefix"],
            "source_ref": expected["source_ref"],
            "builder_digest": expected["builder_digest"],
            "package_set_hash": expected["package_set_hash"],
            "workflow_hash": expected["workflow_hash"],
        }
        for key, value in identity.items():
            if record.get(key) != value:
                raise SystemExit(
                    f"Cached provenance mismatch for {package} field {key!r}: "
                    f"got {record.get(key)!r}, expected {value!r}"
                )
        log_relative = Path(record.get("package_log", ""))
        if log_relative.is_absolute() or ".." in log_relative.parts:
            raise SystemExit(f"Unsafe cached package log path for {package}")
        log_path = provenance / log_relative
        try:
            resolved_root = provenance.resolve(strict=True)
        except OSError as error:
            raise SystemExit(f"Cached provenance directory is unavailable: {provenance}") from error
        try:
            resolved_log = log_path.resolve(strict=True)
        except FileNotFoundError as error:
            raise SystemExit(f"Cached package log is missing for {package}: {log_path}") from error
        except OSError as error:
            raise SystemExit(f"Could not resolve cached package log for {package}: {log_path}") from error
        try:
            resolved_log.relative_to(resolved_root)
        except ValueError as error:
            raise SystemExit(f"Cached package log escapes provenance directory for {package}") from error
        if not resolved_log.is_file():
            raise SystemExit(f"Cached package log is missing for {package}: {log_path}")
        expected_log_hash = record.get("package_log_sha256")
        relative_log = resolved_log.relative_to(resolved_root).as_posix()
        if not expected_log_hash or checksums.get(f"provenance/{relative_log}") != expected_log_hash:
            raise SystemExit(f"Cached package log checksum mismatch for {package}")
    records = {path.stem for path in provenance.glob("*.json")}
    if records != expected_packages:
        raise SystemExit(
            "Cached provenance coverage mismatch: "
            f"missing={sorted(expected_packages - records)}, "
            f"unexpected={sorted(records - expected_packages)}"
        )
    return provenance


def validate_cache(cache: Path, expected: dict) -> tuple[list[Path], dict[str, str]]:
    if not (cache / "DEB_CACHE_COMPLETE").is_file():
        raise SystemExit(f"Deb cache is incomplete: {cache / 'DEB_CACHE_COMPLETE'} is missing")
    if not (cache / "sha256sums").is_file():
        raise SystemExit(f"Deb cache checksum file is missing: {cache / 'sha256sums'}")
    manifest_path = cache / "cache-manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"Deb cache manifest is missing: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise SystemExit(f"Deb cache manifest is not valid JSON: {error}") from error
    validate_manifest(manifest, expected)
    debs = sorted(cache.glob("*.deb"))
    if not debs:
        raise SystemExit(f"Deb cache contains no .deb files: {cache}")
    validate_package_count(manifest, debs)
    provenance_count = len(list((cache / "provenance").glob("*.json")))
    if manifest.get("provenance_count") != provenance_count:
        raise SystemExit(
            "Deb cache manifest provenance_count mismatch: "
            f"{manifest.get('provenance_count')!r} != {provenance_count}"
        )
    checksums = validate_checksum_coverage(cache)
    validate_cached_provenance(cache, debs, expected, checksums)
    return debs, checksums


def seed_deb(deb: Path, output: Path, built_packages: Path, architecture: str) -> None:
    package = deb_field(deb, "Package")
    version = deb_field(deb, "Version")
    deb_arch = deb_field(deb, "Architecture")
    if not package or "/" in package or package in {".", ".."}:
        raise SystemExit(f"Unsafe package name in {deb.name}: {package!r}")
    if deb_arch not in {architecture, "all"}:
        raise SystemExit(f"Unexpected architecture for {deb.name}: {deb_arch!r}")
    destination = output / deb.name
    if destination.exists():
        destination.unlink()
    shutil.copy2(deb, destination)
    run("dpkg-deb", "--extract", str(deb), "/")
    (built_packages / package).write_text(version + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cached-provenance", type=Path, required=True)
    parser.add_argument("--built-packages", type=Path, required=True)
    parser.add_argument("--prefix", default="/data/data/com.termux.dev/files/usr")
    parser.add_argument("--architecture", default="aarch64")
    parser.add_argument("--source-ref", required=True)
    parser.add_argument("--builder-digest", required=True)
    parser.add_argument("--package-set-hash", required=True)
    parser.add_argument("--workflow-hash", required=True)
    args = parser.parse_args()

    expected = {
        "schema": 1,
        "app_package": "com.termux.dev",
        "prefix": args.prefix,
        "architecture": args.architecture,
        "source_ref": args.source_ref,
        "builder_digest": args.builder_digest,
        "package_set_hash": args.package_set_hash,
        "workflow_hash": args.workflow_hash,
    }
    cache = args.cache.resolve(strict=True)
    debs, verified_checksums = validate_cache(cache, expected)
    args.output.mkdir(parents=True, exist_ok=True)
    args.built_packages.mkdir(parents=True, exist_ok=True)

    cached_provenance = cache / "provenance"
    for deb in debs:
        seed_deb(deb, args.output, args.built_packages, args.architecture)
    if args.cached_provenance.exists():
        shutil.rmtree(args.cached_provenance)
    shutil.copytree(cached_provenance, args.cached_provenance)
    (args.output / ".ci-cached-checksums.json").write_text(
        json.dumps(verified_checksums, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    prefix_path = Path("/") / args.prefix.lstrip("/")
    if not prefix_path.is_dir():
        raise SystemExit(f"Custom prefix was not populated by the cache: {prefix_path}")

    total = sum(deb.stat().st_size for deb in debs)
    print(f"Seeded {len(debs)} cached debs ({total} bytes) into {prefix_path}")
    print(f"Wrote {len(debs)} built-package markers to {args.built_packages}")
    print(f"Preserved {len(debs)} original provenance records and package logs")


if __name__ == "__main__":
    main()
