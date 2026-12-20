#!/usr/bin/env python3
"""Generate and validate the custom-prefix APT repository.

The generator is intentionally independent of any signing tool. It copies
validated archives into a stable pool layout, writes deterministic Packages and
Release metadata, and records a manifest tying the repository to the build run.
Signing is performed afterwards by sign_apt_repository.sh so private key
material never enters this process.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

from custom_prefix_runtime_dependencies import discover_runtime_dependencies

CUSTOM_PREFIX = "/data/data/com.termux.dev/files/usr"
DEFAULT_REPO_URL = "https://od-prog.github.io/termux-app/apt"
DEFAULT_SUITE = "stable"
DEFAULT_COMPONENT = "main"
DEFAULT_ARCHITECTURE = "aarch64"
PACKAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
POOL_NAME_UNSAFE_RE = re.compile(r"[:%]")
EPOCH_ENCODING_RE = re.compile(r"%3a", re.IGNORECASE)
REQUIRED_RELEASE_FIELDS = (
    "Origin",
    "Label",
    "Suite",
    "Codename",
    "Architectures",
    "Components",
    "Date",
)
APPENDED_INDEX_FIELDS = ("Filename", "Size", "SHA256")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(*args: str) -> str:
    result = subprocess.run(args, text=True, capture_output=True)
    if result.returncode != 0:
        raise SystemExit(
            f"Command failed ({result.returncode}): {' '.join(args)}\n{result.stderr}"
        )
    return result.stdout


def deb_field(deb: Path, field: str) -> str:
    return run("dpkg-deb", "--field", str(deb), field).strip()


def deb_control(deb: Path) -> str:
    return run("dpkg-deb", "--field", str(deb))


def pool_filename(archive_name: str) -> str:
    normalized = EPOCH_ENCODING_RE.sub("_", archive_name)
    normalized = POOL_NAME_UNSAFE_RE.sub("_", normalized)
    if "/" in normalized or normalized in {"", ".", ".."}:
        raise SystemExit(f"Unsafe archive filename for the repository pool: {archive_name!r}")
    return normalized


def pool_relative_path(package: str, filename: str, component: str = DEFAULT_COMPONENT) -> str:
    return f"pool/{component}/{package}/{filename}"


def add_runtime_dependencies(control: str, dependencies: list[str]) -> str:
    dependencies = [dependency.strip() for dependency in dependencies if dependency.strip()]
    if not dependencies:
        return control
    lines = control.rstrip("\n").splitlines()
    for index, line in enumerate(lines):
        if not line.lower().startswith("depends:"):
            continue
        values = [line.split(":", 1)[1].strip()]
        end = index + 1
        while end < len(lines) and (lines[end].startswith(" ") or lines[end].startswith("\t")):
            values.append(lines[end].strip())
            end += 1
        existing = " ".join(value for value in values if value).rstrip(",")
        addition = ", ".join(dependencies)
        combined = f"{existing}, {addition}" if existing else addition
        lines[index:end] = [f"Depends: {combined}"]
        return "\n".join(lines) + "\n"
    addition = ", ".join(dependencies)
    for index, line in enumerate(lines):
        if line.lower().startswith("description:"):
            lines.insert(index, f"Depends: {addition}")
            break
    else:
        lines.append(f"Depends: {addition}")
    return "\n".join(lines) + "\n"


def render_packages_index(entries: list[dict]) -> str:
    """Render Packages stanzas from entries with control text and pool metadata."""
    seen: dict[tuple[str, str, str], str] = {}
    stanzas: list[str] = []
    for entry in sorted(
        entries,
        key=lambda item: (
            item["package"].lower(),
            item["version"],
            item["filename"],
        ),
    ):
        package = entry["package"].lower()
        if not PACKAGE_NAME_RE.fullmatch(package):
            raise SystemExit(f"Invalid package name in index entry: {entry['package']!r}")
        if package in seen:
            raise SystemExit(
                f"Duplicate package index entry for {package} {entry['version']} "
                f"{entry['architecture']} (already provided by {seen[package]})"
            )
        seen[package] = entry["filename"]
        control = entry["control"].rstrip("\n")
        for field in APPENDED_INDEX_FIELDS:
            if re.search(rf"(?im)^{field}:", control):
                raise SystemExit(f"Control metadata already contains field {field}")
        stanza = (
            control
            + "\n"
            + f"Filename: {entry['filename']}\n"
            + f"Size: {entry['size']}\n"
            + f"SHA256: {entry['sha256']}\n"
        )
        stanzas.append(stanza)
    if not stanzas:
        raise SystemExit("No package entries to render")
    return "\n".join(stanzas)


def build_release(
    indexes: dict[str, bytes],
    *,
    origin: str,
    label: str,
    suite: str,
    component: str,
    architecture: str,
    description: str,
    date: str,
) -> bytes:
    lines = [
        f"Origin: {origin}",
        f"Label: {label}",
        f"Suite: {suite}",
        f"Codename: {suite}",
        f"Architectures: {architecture}",
        f"Components: {component}",
        f"Description: {description}",
        f"Date: {date}",
        "Acquire-By-Hash: yes",
        "SHA256:",
    ]
    for relative in sorted(indexes):
        data = indexes[relative]
        lines.append(f" {sha256_bytes(data)} {len(data)} {relative}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_release(data: bytes) -> tuple[dict[str, str], dict[str, tuple[str, int]]]:
    fields: dict[str, str] = {}
    checksums: dict[str, tuple[str, int]] = {}
    in_sha256 = False
    for raw in data.decode("utf-8").splitlines():
        if raw.startswith(" "):
            if not in_sha256:
                raise SystemExit("Unexpected continuation line in Release metadata")
            parts = raw.strip().split()
            if len(parts) != 3:
                raise SystemExit(f"Malformed Release checksum line: {raw!r}")
            digest, size, relative = parts
            if relative in checksums:
                raise SystemExit(f"Duplicate Release checksum path: {relative}")
            checksums[relative] = (digest, int(size))
            continue
        if ":" not in raw:
            raise SystemExit(f"Malformed Release field: {raw!r}")
        key, value = raw.split(":", 1)
        value = value.strip()
        if key == "SHA256":
            if value:
                raise SystemExit("Inline SHA256 value is not supported")
            in_sha256 = True
            fields[key] = ""
            continue
        in_sha256 = False
        fields[key] = value
    for required in REQUIRED_RELEASE_FIELDS:
        if not fields.get(required):
            raise SystemExit(f"Release metadata is missing {required}")
    if not checksums:
        raise SystemExit("Release metadata has no SHA256 checksums")
    return fields, checksums


def parse_packages_index(data: bytes) -> list[dict[str, str]]:
    stanzas: list[dict[str, str]] = []
    current: dict[str, str] = {}
    last_field: str | None = None
    for raw in data.decode("utf-8").splitlines():
        if not raw.strip():
            if current:
                stanzas.append(current)
                current = {}
                last_field = None
            continue
        if raw.startswith(" ") or raw.startswith("\t"):
            if last_field is None:
                raise SystemExit("Packages metadata has an orphan continuation line")
            current[last_field] += "\n" + raw.strip()
            continue
        if ":" not in raw:
            raise SystemExit(f"Malformed Packages field: {raw!r}")
        key, value = raw.split(":", 1)
        current[key] = value.strip()
        last_field = key
    if current:
        stanzas.append(current)
    return stanzas


def utc_date() -> str:
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    when = (
        datetime.fromtimestamp(int(epoch), timezone.utc)
        if epoch
        else datetime.now(timezone.utc)
    )
    return format_datetime(when, usegmt=True)


def generate_repository(
    debs_dir: Path,
    out_dir: Path,
    *,
    repo_url: str,
    suite: str,
    component: str,
    architecture: str,
    source_ref: str,
    builder_digest: str,
    workflow_hash: str,
    commit: str,
    run_id: str,
    run_attempt: str,
    public_key: Path | None = None,
    metadata_repair_report: Path | None = None,
    require_declared_runtime_dependencies: bool = False,
) -> dict:
    debs = sorted(debs_dir.glob("*.deb"))
    if not debs:
        raise SystemExit(f"No .deb archives found in {debs_dir}")
    if out_dir.exists():
        shutil.rmtree(out_dir)
    dists_dir = out_dir / "dists" / suite
    binary_dir = dists_dir / component / f"binary-{architecture}"
    pool_dir = out_dir / "pool" / component
    binary_dir.mkdir(parents=True)
    pool_dir.mkdir(parents=True)

    entries: list[dict] = []
    archives: list[dict] = []
    for deb in debs:
        package = deb_field(deb, "Package")
        if not PACKAGE_NAME_RE.fullmatch(package.lower()):
            raise SystemExit(f"Invalid package name in {deb.name}: {package!r}")
        version = deb_field(deb, "Version")
        deb_architecture = deb_field(deb, "Architecture")
        if deb_architecture not in {architecture, "all"}:
            raise SystemExit(
                f"Archive {deb.name} has unsupported architecture {deb_architecture!r}"
            )
        control = deb_control(deb)
        for field in ("Package", "Version", "Architecture"):
            if not re.search(rf"(?im)^{field}:", control):
                raise SystemExit(f"Control metadata for {deb.name} is missing {field}")
        filename = pool_filename(deb.name)
        relative = pool_relative_path(package.lower(), filename, component)
        destination = out_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(deb, destination)
        digest = sha256_file(destination)
        size = destination.stat().st_size
        entries.append(
            {
                "package": package,
                "version": version,
                "architecture": deb_architecture,
                "control": control,
                "filename": relative,
                "size": size,
                "sha256": digest,
            }
        )
        archives.append(
            {
                "archive": deb.name,
                "package": package,
                "version": version,
                "architecture": deb_architecture,
                "pool_path": relative,
                "size": size,
                "sha256": digest,
            }
        )

    runtime_overrides = discover_runtime_dependencies(debs)
    if require_declared_runtime_dependencies and runtime_overrides:
        details = ", ".join(
            f"{item['package']}->{item['dependency']}" for item in runtime_overrides
        )
        raise SystemExit(
            "Undeclared runtime dependencies remain in package metadata: " + details
        )
    runtime_dependencies: dict[str, list[str]] = {}
    for override in runtime_overrides:
        runtime_dependencies.setdefault(override["package"], []).append(override["dependency"])
    for entry in entries:
        dependencies = runtime_dependencies.get(entry["package"].lower())
        if dependencies:
            entry["control"] = add_runtime_dependencies(entry["control"], dependencies)

    packages = render_packages_index(entries)
    packages_bytes = packages.encode("utf-8")
    packages_gz = gzip.compress(packages_bytes, mtime=0)
    index_relatives = {
        f"{component}/binary-{architecture}/Packages": packages_bytes,
        f"{component}/binary-{architecture}/Packages.gz": packages_gz,
    }
    for relative, data in index_relatives.items():
        path = dists_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        by_hash = path.parent / "by-hash" / "SHA256" / sha256_bytes(data)
        by_hash.parent.mkdir(parents=True, exist_ok=True)
        by_hash.write_bytes(data)

    release = build_release(
        index_relatives,
        origin="Termux Custom Prefix",
        label="Termux Custom Prefix (com.termux.dev)",
        suite=suite,
        component=component,
        architecture=architecture,
        description="Signed custom-prefix packages for the com.termux.dev application",
        date=utc_date(),
    )
    (dists_dir / "Release").write_bytes(release)
    if public_key is not None:
        if not public_key.is_file():
            raise SystemExit(f"Public keyring does not exist: {public_key}")
        shutil.copy2(public_key, out_dir / "custom-prefix-archive-keyring.gpg")

    metadata_repairs = None
    if metadata_repair_report is not None:
        if not metadata_repair_report.is_file():
            raise SystemExit(f"Metadata repair report does not exist: {metadata_repair_report}")
        metadata_repairs = json.loads(metadata_repair_report.read_text(encoding="utf-8"))
        if metadata_repairs.get("result") != "PASS":
            raise SystemExit("Metadata repair report did not pass")
        repaired_archives = metadata_repairs.get("repaired_archives")
        if not isinstance(repaired_archives, list) or metadata_repairs.get(
            "repaired_package_count"
        ) != len(repaired_archives):
            raise SystemExit("Metadata repair report package count is inconsistent")

    manifest = {
        "schema": 1,
        "repository_url": repo_url.rstrip("/"),
        "suite": suite,
        "component": component,
        "architecture": architecture,
        "prefix": CUSTOM_PREFIX,
        "source_ref": source_ref,
        "builder_digest": builder_digest,
        "workflow_hash": workflow_hash,
        "commit": commit,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "generated_at": utc_date(),
        "package_count": len(archives),
        "runtime_dependency_override_count": len(runtime_overrides),
        "runtime_dependency_overrides": runtime_overrides,
        "runtime_dependency_repairs": metadata_repairs,
        "archives": archives,
        "indexes": sorted(index_relatives),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def verify_checksums(
    repo_dir: Path, checksums: dict[str, tuple[str, int]]
) -> list[str]:
    errors: list[str] = []
    for relative, (digest, size) in sorted(checksums.items()):
        path = repo_dir / relative
        if not path.is_file():
            errors.append(f"Release references missing file: {relative}")
            continue
        actual_size = path.stat().st_size
        if actual_size != size:
            errors.append(
                f"Release size mismatch for {relative}: {actual_size} != {size}"
            )
            continue
        actual_digest = sha256_file(path)
        if actual_digest != digest:
            errors.append(
                f"Release SHA256 mismatch for {relative}: {actual_digest} != {digest}"
            )
    return errors


def verify_dependency_closure(stanzas: list[dict[str, str]]) -> list[str]:
    from validate_custom_prefix_package_set import (
        alternative_satisfied,
        parse_dependency_field,
        parse_provides,
    )

    packages: dict[str, dict] = {}
    virtual: dict[str, list[tuple[dict, str | None]]] = {}
    for stanza in stanzas:
        name = stanza.get("Package", "").lower()
        if not name:
            return ["Packages entry has no Package field"]
        if name in packages:
            return [f"Duplicate package index entry: {name}"]
        package = {
            "name": name,
            "version": stanza.get("Version", ""),
            "architecture": stanza.get("Architecture", ""),
            "multi_arch": stanza.get("Multi-Arch", ""),
            "depends": parse_dependency_field(stanza.get("Depends", "")),
            "pre_depends": parse_dependency_field(stanza.get("Pre-Depends", "")),
            "provides": parse_provides(stanza.get("Provides", "")),
        }
        packages[name] = package
        for provided_name, provided_version in package["provides"]:
            virtual.setdefault(provided_name, []).append((package, provided_version))

    errors: list[str] = []
    for name, package in sorted(packages.items()):
        for clause in package["pre_depends"] + package["depends"]:
            if not any(
                alternative_satisfied(alternative, packages, virtual)
                for alternative in clause
            ):
                readable = " | ".join(
                    alternative[0] + (f" ({alternative[2]} {alternative[3]})" if alternative[2] else "")
                    for alternative in clause
                )
                errors.append(f"Unresolved dependency for {name}: {readable}")
    return errors


def verify_repository(
    repo_dir: Path,
    *,
    suite: str,
    component: str,
    architecture: str,
    require_signature: bool,
    keyring: Path | None,
) -> list[str]:
    dists_dir = repo_dir / "dists" / suite
    release_path = dists_dir / "Release"
    if not release_path.is_file():
        return [f"Missing Release metadata: {release_path}"]
    fields, checksums = parse_release(release_path.read_bytes())
    if fields.get("Suite") != suite:
        return [f"Release suite mismatch: {fields.get('Suite')!r} != {suite!r}"]
    if fields.get("Codename") != suite:
        return [f"Release codename mismatch: {fields.get('Codename')!r} != {suite!r}"]
    if architecture not in fields.get("Architectures", "").split():
        return [f"Release does not declare architecture {architecture}"]
    if component not in fields.get("Components", "").split():
        return [f"Release does not declare component {component}"]

    errors = verify_checksums(dists_dir, checksums)
    packages_relative = f"{component}/binary-{architecture}/Packages"
    if packages_relative not in checksums:
        errors.append(f"Release does not checksum {packages_relative}")
    packages_path = dists_dir / packages_relative
    if not packages_path.is_file():
        return errors + [f"Missing Packages index: {packages_path}"]

    stanzas = parse_packages_index(packages_path.read_bytes())
    if not stanzas:
        errors.append("Packages index is empty")
    referenced: set[str] = set()
    for stanza in stanzas:
        filename = stanza.get("Filename")
        digest = stanza.get("SHA256")
        size = stanza.get("Size")
        if not filename or not digest or not size:
            errors.append(
                f"Package entry {stanza.get('Package')!r} is missing Filename/Size/SHA256"
            )
            continue
        if not filename.startswith(f"pool/{component}/") or ".." in Path(filename).parts:
            errors.append(f"Package Filename is outside the pool: {filename}")
            continue
        path = repo_dir / filename
        if filename in referenced:
            errors.append(f"Duplicate Packages Filename: {filename}")
            continue
        referenced.add(filename)
        if not path.is_file():
            errors.append(f"Packages index references missing archive: {filename}")
            continue
        if path.stat().st_size != int(size):
            errors.append(f"Packages size mismatch for {filename}")
        if sha256_file(path) != digest:
            errors.append(f"Packages SHA256 mismatch for {filename}")
        stanza_arch = stanza.get("Architecture")
        if stanza_arch not in {architecture, "all"}:
            errors.append(f"Unexpected package architecture in {filename}: {stanza_arch}")

    pool_archives = {
        path.relative_to(repo_dir).as_posix()
        for path in (repo_dir / "pool" / component).rglob("*.deb")
    }
    for extra in sorted(pool_archives - referenced):
        errors.append(f"Unindexed archive in the pool: {extra}")

    if stanzas:
        errors.extend(verify_dependency_closure(stanzas))

    if require_signature:
        inrelease = dists_dir / "InRelease"
        release_gpg = dists_dir / "Release.gpg"
        if keyring is None:
            errors.append("Signature verification requires an explicit keyring")
        elif not inrelease.is_file() and not release_gpg.is_file():
            errors.append("Repository is not signed (missing InRelease and Release.gpg)")
        else:
            command = [
                "gpg",
                "--batch",
                "--no-tty",
                "--no-default-keyring",
                "--keyring",
                str(keyring),
            ]
            if inrelease.is_file():
                # --decrypt both verifies the signature and yields the signed
                # cleartext, which must match the Release file in the tree.
                result = subprocess.run(
                    command + ["--decrypt", str(inrelease)],
                    capture_output=True,
                )
                if result.returncode != 0:
                    errors.append(
                        "InRelease signature verification failed: "
                        + (result.stderr.decode("utf-8", "replace").strip())
                    )
                elif result.stdout != release_path.read_bytes():
                    errors.append(
                        "InRelease signed cleartext does not match Release"
                    )
            else:
                result = subprocess.run(
                    command + ["--verify", str(release_gpg), str(release_path)],
                    text=True,
                    capture_output=True,
                )
                if result.returncode != 0:
                    errors.append(
                        "Release.gpg signature verification failed: "
                        + (result.stderr.strip() or result.stdout.strip())
                    )
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate = subparsers.add_parser("generate")
    generate.add_argument("--debs", type=Path, required=True)
    generate.add_argument("--out", type=Path, required=True)
    generate.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    generate.add_argument("--suite", default=DEFAULT_SUITE)
    generate.add_argument("--component", default=DEFAULT_COMPONENT)
    generate.add_argument("--architecture", default=DEFAULT_ARCHITECTURE)
    generate.add_argument("--source-ref", required=True)
    generate.add_argument("--builder-digest", required=True)
    generate.add_argument("--workflow-hash", required=True)
    generate.add_argument("--commit", required=True)
    generate.add_argument("--run-id", required=True)
    generate.add_argument("--run-attempt", required=True)
    generate.add_argument("--public-key", type=Path)
    generate.add_argument("--metadata-repair-report", type=Path)
    generate.add_argument("--require-declared-runtime-dependencies", action="store_true")

    verify = subparsers.add_parser("verify")
    verify.add_argument("--repo", type=Path, required=True)
    verify.add_argument("--suite", default=DEFAULT_SUITE)
    verify.add_argument("--component", default=DEFAULT_COMPONENT)
    verify.add_argument("--architecture", default=DEFAULT_ARCHITECTURE)
    verify.add_argument("--require-signature", action="store_true")
    verify.add_argument("--keyring", type=Path)

    args = parser.parse_args()
    if args.command == "generate":
        manifest = generate_repository(
            args.debs,
            args.out,
            repo_url=args.repo_url,
            suite=args.suite,
            component=args.component,
            architecture=args.architecture,
            source_ref=args.source_ref,
            builder_digest=args.builder_digest,
            workflow_hash=args.workflow_hash,
            commit=args.commit,
            run_id=args.run_id,
            run_attempt=args.run_attempt,
            public_key=args.public_key,
            metadata_repair_report=args.metadata_repair_report,
            require_declared_runtime_dependencies=args.require_declared_runtime_dependencies,
        )
        print(json.dumps({
            "result": "PASS",
            "repository_url": manifest["repository_url"],
            "package_count": manifest["package_count"],
            "runtime_dependency_override_count": manifest["runtime_dependency_override_count"],
            "suite": manifest["suite"],
            "component": manifest["component"],
            "architecture": manifest["architecture"],
        }, indent=2))
        return

    errors = verify_repository(
        args.repo,
        suite=args.suite,
        component=args.component,
        architecture=args.architecture,
        require_signature=args.require_signature,
        keyring=args.keyring,
    )
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(f"Repository validation failed with {len(errors)} error(s)")
    print("Repository validation passed")


if __name__ == "__main__":
    main()
