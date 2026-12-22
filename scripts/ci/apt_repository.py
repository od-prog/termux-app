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
import zlib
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
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise SystemExit(f"Malformed Release SHA256 digest for {relative}")
            try:
                size_value = int(size)
            except ValueError as error:
                raise SystemExit(f"Malformed Release size for {relative}") from error
            if size_value < 0:
                raise SystemExit(f"Negative Release size for {relative}")
            checksums[relative] = (digest, size_value)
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


def _relative_path_parts(relative: object, label: str) -> tuple[list[str] | None, list[str]]:
    if not isinstance(relative, str) or not relative:
        return None, [f"{label} path is empty or not a string"]
    if "\x00" in relative:
        return None, [f"{label} path contains a NUL character"]
    if "\\" in relative:
        return None, [f"{label} path contains a backslash: {relative!r}"]
    if relative.startswith("/") or re.match(r"^[A-Za-z]:", relative):
        return None, [f"{label} path is absolute: {relative!r}"]
    parts = relative.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None, [f"{label} path contains an unsafe component: {relative!r}"]
    return parts, []


def _validate_pool_relative(
    relative: object, component: str, label: str
) -> tuple[list[str] | None, list[str]]:
    parts, errors = _relative_path_parts(relative, label)
    if parts is None:
        return None, errors
    if len(parts) < 3 or parts[0] != "pool" or parts[1] != component:
        errors.append(f"{label} path is outside pool/{component}/: {relative!r}")
        return None, errors
    return parts, errors


def _safe_repo_file(
    repo_dir: Path,
    relative: str,
    *,
    label: str,
    required_root: str | None = None,
) -> tuple[Path | None, list[str]]:
    parts, errors = _relative_path_parts(relative, label)
    if parts is None:
        return None, errors
    root = repo_dir.resolve()
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            return None, [f"{label} path uses a symlink component: {relative!r}"]
    current = root
    for part in parts:
        current = current / part
        if not current.exists():
            return None, [f"{label}: {relative}"]
    if required_root is not None:
        required = (root / required_root).resolve()
        try:
            current.resolve().relative_to(required)
        except ValueError:
            return None, [f"{label} escapes the expected directory: {relative!r}"]
    if not current.is_file():
        return None, [f"{label} is not a regular file: {relative!r}"]
    return current, []


def verify_checksums(
    repo_dir: Path, checksums: dict[str, tuple[str, int]]
) -> list[str]:
    errors: list[str] = []
    for relative, (digest, size) in sorted(checksums.items()):
        path, path_errors = _safe_repo_file(
            repo_dir,
            relative,
            label="Release references missing file",
        )
        if path is None:
            errors.extend(path_errors)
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
        DependencyValidationError,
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
        parsed_fields: dict[str, list] = {}
        for field_name, parser in (
            ("Depends", parse_dependency_field),
            ("Pre-Depends", parse_dependency_field),
            ("Provides", parse_provides),
        ):
            try:
                parsed_fields[field_name] = parser(stanza.get(field_name, ""))
            except DependencyValidationError as error:
                return [
                    f"Invalid dependency metadata for {name} ({field_name}): {error}"
                ]
        package = {
            "name": name,
            "version": stanza.get("Version", ""),
            "architecture": stanza.get("Architecture", ""),
            "multi_arch": stanza.get("Multi-Arch", ""),
            "depends": parsed_fields["Depends"],
            "pre_depends": parsed_fields["Pre-Depends"],
            "provides": parsed_fields["Provides"],
        }
        packages[name] = package
        for provided_name, provided_version in package["provides"]:
            virtual.setdefault(provided_name, []).append((package, provided_version))

    errors: list[str] = []
    for name, package in sorted(packages.items()):
        for clause in package["pre_depends"] + package["depends"]:
            readable = " | ".join(
                alternative[0] + (f" ({alternative[2]} {alternative[3]})" if alternative[2] else "")
                for alternative in clause
            )
            try:
                satisfied = any(
                    alternative_satisfied(alternative, packages, virtual)
                    for alternative in clause
                )
            except DependencyValidationError as error:
                return [
                    f"Unable to validate dependency for {name} ({readable}): {error}"
                ]
            if not satisfied:
                errors.append(f"Unresolved dependency for {name}: {readable}")
    return errors


def _verify_by_hash_indexes(
    repo_dir: Path,
    dists_dir: Path,
    checksums: dict[str, tuple[str, int]],
    expected_indexes: set[str],
) -> list[str]:
    errors: list[str] = []
    expected_names: set[str] = set()
    parents: set[Path] = set()
    for relative in sorted(expected_indexes):
        if relative not in checksums:
            continue
        index_path, index_errors = _safe_repo_file(
            dists_dir,
            relative,
            label="Release index",
        )
        if index_path is None:
            errors.extend(index_errors)
            continue
        try:
            index_data = index_path.read_bytes()
        except OSError as error:
            errors.append(f"Unable to read Release index {relative}: {error}")
            continue
        digest = sha256_bytes(index_data)
        expected_names.add(digest)
        by_hash_relative = relative.rsplit("/", 1)[0] + f"/by-hash/SHA256/{digest}"
        by_hash_path, by_hash_errors = _safe_repo_file(
            dists_dir,
            by_hash_relative,
            label="by-hash index",
        )
        if by_hash_path is None:
            errors.extend(by_hash_errors)
        else:
            try:
                by_hash_data = by_hash_path.read_bytes()
            except OSError as error:
                errors.append(f"Unable to read by-hash index {by_hash_relative}: {error}")
            else:
                if by_hash_data != index_data:
                    errors.append(f"by-hash content mismatch for {relative}")
        parents.add(index_path.parent / "by-hash" / "SHA256")
    for directory in sorted(parents):
        if directory.is_symlink():
            errors.append(f"by-hash directory is a symlink: {directory}")
            continue
        if not directory.is_dir():
            continue
        for entry in sorted(directory.iterdir()):
            if entry.is_symlink():
                errors.append(f"Unexpected symlink in by-hash directory: {entry.name}")
            elif entry.name not in expected_names:
                errors.append(f"Unexpected by-hash entry: {entry.name}")
    return errors


def _verify_manifest(
    repo_dir: Path,
    *,
    suite: str,
    component: str,
    architecture: str,
    stanzas: list[dict[str, str]],
    expected_indexes: set[str],
) -> list[str]:
    errors: list[str] = []
    manifest_path = repo_dir / "manifest.json"
    if manifest_path.is_symlink():
        return [f"Repository manifest is a symlink: {manifest_path}"]
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [f"Missing repository manifest: {manifest_path}"]
    except (OSError, UnicodeDecodeError) as error:
        return [f"Unable to read repository manifest: {error}"]
    try:
        manifest = json.loads(raw)
    except json.JSONDecodeError as error:
        return [f"Invalid repository manifest JSON: {error}"]
    if not isinstance(manifest, dict):
        return ["Repository manifest is not a JSON object"]

    schema = manifest.get("schema")
    if not isinstance(schema, int) or isinstance(schema, bool) or schema != 1:
        errors.append(f"Unsupported repository manifest schema: {schema!r}")
    for field, expected in (
        ("suite", suite),
        ("component", component),
        ("architecture", architecture),
        ("prefix", CUSTOM_PREFIX),
    ):
        if manifest.get(field) != expected:
            errors.append(
                f"Repository manifest {field} is {manifest.get(field)!r}, expected {expected!r}"
            )

    archives = manifest.get("archives")
    if not isinstance(archives, list):
        errors.append("Repository manifest archives is not a list")
        archives = []
    package_count = manifest.get("package_count")
    if not isinstance(package_count, int) or isinstance(package_count, bool) or package_count < 0:
        errors.append(f"Repository manifest package_count is invalid: {package_count!r}")
    else:
        if package_count != len(archives):
            errors.append(
                f"Repository manifest package_count is {package_count}, "
                f"but archives has {len(archives)} entries"
            )
        if package_count != len(stanzas):
            errors.append(
                f"Repository manifest package_count is {package_count}, "
                f"but Packages has {len(stanzas)} stanzas"
            )

    indexes = manifest.get("indexes")
    expected_index_list = sorted(expected_indexes)
    if not isinstance(indexes, list) or not all(isinstance(item, str) for item in indexes):
        errors.append(f"Repository manifest indexes is invalid: {indexes!r}")
    else:
        if sorted(indexes) != expected_index_list:
            errors.append(
                f"Repository manifest indexes are {indexes!r}, "
                f"expected {expected_index_list!r}"
            )
        if len(set(indexes)) != len(indexes):
            errors.append("Repository manifest indexes contains duplicate entries")
        for index in indexes:
            _, index_errors = _relative_path_parts(index, "Repository manifest index")
            errors.extend(index_errors)

    manifest_entries: dict[str, dict] = {}
    seen_archives: set[str] = set()
    seen_packages: set[str] = set()
    for archive in archives:
        if not isinstance(archive, dict):
            errors.append("Repository manifest has a non-object archive entry")
            continue
        name = archive.get("archive")
        if not isinstance(name, str) or not name:
            errors.append("Repository manifest archive entry has no archive name")
            continue
        if name in seen_archives:
            errors.append(f"Repository manifest has duplicate archive name: {name}")
            continue
        seen_archives.add(name)
        try:
            normalized_name = pool_filename(name)
        except SystemExit as error:
            errors.append(f"Repository manifest archive {name!r} is unsafe: {error}")
            normalized_name = ""
        package = archive.get("package")
        if not isinstance(package, str) or not PACKAGE_NAME_RE.fullmatch(package.lower()):
            errors.append(f"Repository manifest has an invalid package for {name!r}")
            continue
        if package.lower() in seen_packages:
            errors.append(f"Repository manifest has a duplicate package identity: {package}")
        seen_packages.add(package.lower())
        version = archive.get("version")
        if not isinstance(version, str) or not version:
            errors.append(f"Repository manifest has an invalid version for {name!r}")
        package_architecture = archive.get("architecture")
        if package_architecture not in {architecture, "all"}:
            errors.append(
                f"Repository manifest has an invalid architecture for {name!r}: "
                f"{package_architecture!r}"
            )
        size = archive.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            errors.append(f"Repository manifest has an invalid size for {name!r}")
        digest = archive.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            errors.append(f"Repository manifest has an invalid SHA256 for {name!r}")
        pool_path = archive.get("pool_path")
        parts, path_errors = _validate_pool_relative(
            pool_path, component, "Repository manifest archive"
        )
        if parts is None:
            errors.extend(path_errors)
            continue
        if normalized_name and parts[-1] != normalized_name:
            errors.append(
                f"Repository manifest archive name for {pool_path!r} is "
                f"{parts[-1]!r}, expected {normalized_name!r}"
            )
        if pool_path in manifest_entries:
            errors.append(f"Repository manifest has duplicate pool_path: {pool_path}")
            continue
        manifest_entries[pool_path] = archive
        _, file_errors = _safe_repo_file(
            repo_dir,
            pool_path,
            label="Repository manifest archive",
            required_root=f"pool/{component}",
        )
        errors.extend(file_errors)

    index_entries: dict[str, dict[str, str]] = {}
    for stanza in stanzas:
        filename = stanza.get("Filename")
        if not filename or filename in index_entries:
            continue
        index_entries[filename] = stanza
    for filename in sorted(set(manifest_entries) - set(index_entries)):
        errors.append(f"Repository manifest archive is not in Packages: {filename}")
    for filename in sorted(set(index_entries) - set(manifest_entries)):
        errors.append(f"Packages entry is missing from repository manifest: {filename}")
    for filename in sorted(set(manifest_entries) & set(index_entries)):
        archive = manifest_entries[filename]
        stanza = index_entries[filename]
        if archive.get("package") != stanza.get("Package"):
            errors.append(f"Repository manifest package mismatch for {filename}")
        if archive.get("version") != stanza.get("Version"):
            errors.append(f"Repository manifest version mismatch for {filename}")
        if archive.get("architecture") != stanza.get("Architecture"):
            errors.append(f"Repository manifest architecture mismatch for {filename}")
        if archive.get("sha256") != stanza.get("SHA256"):
            errors.append(f"Repository manifest SHA256 mismatch for {filename}")
        try:
            stanza_size = int(stanza.get("Size", ""))
        except ValueError:
            stanza_size = -1
        if archive.get("size") != stanza_size:
            errors.append(f"Repository manifest size mismatch for {filename}")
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
    try:
        fields, checksums = parse_release(release_path.read_bytes())
    except (OSError, UnicodeDecodeError, SystemExit) as error:
        return [f"Invalid Release metadata: {error}"]
    if fields.get("Suite") != suite:
        return [f"Release suite mismatch: {fields.get('Suite')!r} != {suite!r}"]
    if fields.get("Codename") != suite:
        return [f"Release codename mismatch: {fields.get('Codename')!r} != {suite!r}"]
    if architecture not in fields.get("Architectures", "").split():
        return [f"Release does not declare architecture {architecture}"]
    if component not in fields.get("Components", "").split():
        return [f"Release does not declare component {component}"]

    packages_relative = f"{component}/binary-{architecture}/Packages"
    packages_gz_relative = packages_relative + ".gz"
    expected_indexes = {packages_relative, packages_gz_relative}
    errors: list[str] = []
    errors.extend(verify_checksums(dists_dir, checksums))
    for relative in sorted(expected_indexes - set(checksums)):
        errors.append(f"Release does not checksum {relative}")
    for relative in sorted(set(checksums) - expected_indexes):
        errors.append(f"Release checksums an unexpected index: {relative}")

    packages_path, packages_path_errors = _safe_repo_file(
        dists_dir,
        packages_relative,
        label="Packages index",
    )
    if packages_path is None:
        return errors + packages_path_errors
    packages_gz_path, packages_gz_path_errors = _safe_repo_file(
        dists_dir,
        packages_gz_relative,
        label="Packages.gz index",
    )
    if packages_gz_path is None:
        errors.extend(packages_gz_path_errors)

    try:
        packages_bytes = packages_path.read_bytes()
    except OSError as error:
        return errors + [f"Unable to read Packages index: {error}"]
    try:
        stanzas = parse_packages_index(packages_bytes)
    except (UnicodeDecodeError, SystemExit) as error:
        return errors + [f"Invalid Packages index: {error}"]
    if not stanzas:
        errors.append("Packages index is empty")

    if packages_gz_path is not None:
        try:
            packages_gz_bytes = packages_gz_path.read_bytes()
        except OSError as error:
            errors.append(f"Unable to read Packages.gz index: {error}")
        else:
            try:
                unpacked_packages = gzip.decompress(packages_gz_bytes)
            except (OSError, EOFError, zlib.error) as error:
                errors.append(f"Invalid Packages.gz index: {error}")
            else:
                if unpacked_packages != packages_bytes:
                    errors.append("Packages.gz does not decompress to the exact Packages index")

    package_names: dict[str, str] = {}
    referenced: set[str] = set()
    for stanza in stanzas:
        package = stanza.get("Package")
        if not package:
            errors.append("Packages entry has no Package field")
        else:
            package_name = package.lower()
            if not PACKAGE_NAME_RE.fullmatch(package_name):
                errors.append(f"Invalid package name in Packages: {package!r}")
            if package_name in package_names:
                errors.append(f"Duplicate package identity in Packages: {package}")
            else:
                package_names[package_name] = stanza.get("Filename", "")
        filename = stanza.get("Filename")
        digest = stanza.get("SHA256")
        size = stanza.get("Size")
        version = stanza.get("Version")
        stanza_architecture = stanza.get("Architecture")
        if not version:
            errors.append(f"Package entry {package!r} is missing Version")
        if not filename or not digest or not size:
            errors.append(
                f"Package entry {package!r} is missing Filename/Size/SHA256"
            )
            continue
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            errors.append(f"Package entry {package!r} has an invalid SHA256")
        try:
            size_value = int(size)
        except (TypeError, ValueError):
            errors.append(f"Package entry {package!r} has a non-numeric Size")
            size_value = -1
        if size_value < 0:
            errors.append(f"Package entry {package!r} has a negative Size")
        if stanza_architecture not in {architecture, "all"}:
            errors.append(
                f"Unexpected package architecture in {filename}: {stanza_architecture}"
            )
        parts, path_errors = _validate_pool_relative(filename, component, "Package Filename")
        if parts is None:
            errors.extend(path_errors)
            continue
        if filename in referenced:
            errors.append(f"Duplicate Packages Filename: {filename}")
            continue
        referenced.add(filename)
        path, file_errors = _safe_repo_file(
            repo_dir,
            filename,
            label="Packages index references missing archive",
            required_root=f"pool/{component}",
        )
        if path is None:
            errors.extend(file_errors)
            continue
        actual_size = path.stat().st_size
        if size_value >= 0 and actual_size != size_value:
            errors.append(f"Packages size mismatch for {filename}")
        actual_digest = sha256_file(path)
        if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) and actual_digest != digest:
            errors.append(f"Packages SHA256 mismatch for {filename}")

    pool_dir = repo_dir / "pool"
    pool_root = pool_dir / component
    pool_archives: set[str] = set()
    if pool_dir.is_symlink():
        errors.append(f"Pool directory is a symlink: {pool_dir}")
    elif pool_root.is_symlink():
        errors.append(f"Pool directory is a symlink: {pool_root}")
    elif pool_root.is_dir():
        for path in pool_root.rglob("*.deb"):
            relative = path.relative_to(repo_dir).as_posix()
            if path.is_symlink():
                errors.append(f"Symlink archive in the pool: {relative}")
            elif path.is_file():
                pool_archives.add(relative)
            else:
                errors.append(f"Non-regular archive in the pool: {relative}")
    for extra in sorted(pool_archives - referenced):
        errors.append(f"Unindexed archive in the pool: {extra}")

    errors.extend(
        _verify_manifest(
            repo_dir,
            suite=suite,
            component=component,
            architecture=architecture,
            stanzas=stanzas,
            expected_indexes=expected_indexes,
        )
    )
    errors.extend(
        _verify_by_hash_indexes(
            repo_dir,
            dists_dir,
            checksums,
            set(checksums),
        )
    )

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
