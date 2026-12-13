#!/usr/bin/env python3
"""Validate and seed a custom-prefix .deb cache into a package-builder container."""
from __future__ import annotations

import argparse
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


def validate_checksum_coverage(cache: Path, debs: list[Path]) -> None:
    listed: dict[str, str] = {}
    for line in (cache / "sha256sums").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2:
            raise SystemExit(f"Malformed deb cache checksum line: {line!r}")
        digest, name = parts
        name = name.lstrip("*")
        if name in listed:
            raise SystemExit(f"Duplicate deb cache checksum entry: {name}")
        listed[name] = digest
    actual = {deb.name for deb in debs}
    if set(listed) != actual:
        missing = sorted(actual - set(listed))
        unexpected = sorted(set(listed) - actual)
        raise SystemExit(
            "Deb cache checksum coverage mismatch: "
            f"missing={missing}, unexpected={unexpected}"
        )


def validate_cache(cache: Path, expected: dict) -> list[Path]:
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
    try:
        run("sha256sum", "-c", "sha256sums", cwd=cache)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip()
        raise SystemExit(
            f"Deb cache checksum verification failed: {detail or error}"
        ) from error
    debs = sorted(cache.glob("*.deb"))
    if not debs:
        raise SystemExit(f"Deb cache contains no .deb files: {cache}")
    validate_package_count(manifest, debs)
    validate_checksum_coverage(cache, debs)
    return debs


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
    debs = validate_cache(cache, expected)
    args.output.mkdir(parents=True, exist_ok=True)
    args.built_packages.mkdir(parents=True, exist_ok=True)

    for deb in debs:
        seed_deb(deb, args.output, args.built_packages, args.architecture)

    prefix_path = Path("/") / args.prefix.lstrip("/")
    if not prefix_path.is_dir():
        raise SystemExit(f"Custom prefix was not populated by the cache: {prefix_path}")

    total = sum(deb.stat().st_size for deb in debs)
    print(f"Seeded {len(debs)} cached debs ({total} bytes) into {prefix_path}")
    print(f"Wrote {len(debs)} built-package markers to {args.built_packages}")


if __name__ == "__main__":
    main()
