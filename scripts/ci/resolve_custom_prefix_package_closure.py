#!/usr/bin/env python3
"""Resolve the runtime and installation closure for a custom-prefix package.

The package-set audit follows the control-file dependency graph.  That is not
enough to install a package: an ELF may need a shared library that is not
declared in Depends, and a maintainer script may need an interpreter from the
custom prefix.  This resolver starts from one or more targets, follows control
dependencies, inspects ELF DT_NEEDED entries, and inspects maintainer-script
shebangs.  It then copies and verifies the selected archives.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import posixpath
import re
import struct
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate_custom_prefix_package_set import (  # noqa: E402
    parse_dependency_field,
    parse_provides,
    version_satisfies,
)

CUSTOM_PREFIX = "data/data/com.termux.dev/files/usr"
CUSTOM_PREFIX_SLASH = "/" + CUSTOM_PREFIX
SYSTEM_SONAMES = {
    "libc.so",
    "libdl.so",
    "libm.so",
    "liblog.so",
    "libandroid.so",
    "libnativehelper.so",
    "libutils.so",
    "libcutils.so",
    "libhardware.so",
}
MAINTAINER_SCRIPT_NAMES = {"config", "preinst", "postinst", "prerm", "postrm"}


@dataclass
class Package:
    name: str
    deb: str
    version: str
    path: Path
    architecture: str = "aarch64"
    multi_arch: str = ""
    depends: list[list[tuple[str, str | None, str | None, str | None]]] = field(default_factory=list)
    pre_depends: list[list[tuple[str, str | None, str | None, str | None]]] = field(default_factory=list)
    provides: list[tuple[str, str | None]] = field(default_factory=list)
    symlinks: list[dict] = field(default_factory=list)
    maintainer_scripts: list[str] = field(default_factory=list)


def _control_value(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value or "")


def load_package_set(audits: Path) -> dict[str, Package]:
    packages: dict[str, Package] = {}
    for audit_path in sorted(audits.glob("*.json")):
        try:
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise SystemExit(f"Invalid audit report {audit_path}: {error}") from error
        name = str(audit.get("package", "")).lower()
        deb = str(audit.get("deb", ""))
        if not name or not deb:
            raise SystemExit(f"Audit report lacks package/deb fields: {audit_path}")
        if (
            posixpath.basename(deb) != deb
            or not deb.endswith(".deb")
            or deb in {".", ".."}
        ):
            raise SystemExit(f"Unsafe archive filename in {audit_path}: {deb!r}")
        if audit.get("result") != "PASS":
            raise SystemExit(f"Audit report is not a PASS result: {audit_path}")
        if audit.get("payload_root") != CUSTOM_PREFIX:
            raise SystemExit(
                f"Audit report has an unexpected payload root in {audit_path}: "
                f"{audit.get('payload_root')!r}"
            )
        if str(audit.get("package", "")).lower() != name or not audit.get("version"):
            raise SystemExit(f"Audit package identity/version mismatch: {audit_path}")
        if audit.get("architecture") not in {"aarch64", "all"}:
            raise SystemExit(f"Unexpected package architecture in {audit_path}")
        if audit.get("multi_arch", "") not in {"", "same", "foreign", "allowed"}:
            raise SystemExit(f"Invalid Multi-Arch value in {audit_path}")
        if name in packages:
            raise SystemExit(f"Duplicate package in audit set: {name}")
        packages[name] = Package(
            name=name,
            deb=deb,
            version=str(audit.get("version", "")),
            path=audits.parent / deb,
            architecture=str(audit.get("architecture", "")),
            multi_arch=str(audit.get("multi_arch", "")),
            depends=parse_dependency_field(_control_value(audit.get("depends"))),
            pre_depends=parse_dependency_field(_control_value(audit.get("pre_depends"))),
            provides=parse_provides(_control_value(audit.get("provides"))),
            symlinks=list(audit.get("symlinks") or []),
            maintainer_scripts=list(audit.get("maintainer_scripts") or []),
        )
    return packages


def ar_members(deb: Path) -> list[tuple[str, bytes]]:
    data = deb.read_bytes()
    if data[:8] != b"!<arch>\n":
        raise SystemExit(f"Not a Debian archive: {deb}")
    members: list[tuple[str, bytes]] = []
    offset = 8
    while offset < len(data):
        header = data[offset : offset + 60]
        if len(header) != 60:
            raise SystemExit(f"Truncated ar member header in {deb}")
        name = header[:16].decode("ascii", "replace").strip()
        try:
            size = int(header[48:58].decode("ascii").strip())
        except ValueError as error:
            raise SystemExit(f"Invalid ar member size in {deb}") from error
        start = offset + 60
        end = start + size
        members.append((name.rstrip("/"), data[start:end]))
        offset = end + (size & 1)
    return members


def deb_member(deb: Path, prefix: str) -> bytes:
    for name, data in ar_members(deb):
        if name.startswith(prefix):
            return data
    raise SystemExit(f"{deb} does not contain {prefix}")


def data_tar(deb: Path) -> tarfile.TarFile:
    return tarfile.open(fileobj=io.BytesIO(deb_member(deb, "data.tar")), mode="r:*")


def control_tar(deb: Path) -> tarfile.TarFile:
    return tarfile.open(fileobj=io.BytesIO(deb_member(deb, "control.tar")), mode="r:*")


def _tar_member_basename(name: str) -> str:
    return posixpath.basename(name.rstrip("/"))


def _normalized_payload_path(name: str) -> str:
    normalized = posixpath.normpath(name.removeprefix("./"))
    if normalized.startswith("/"):
        normalized = normalized.lstrip("/")
    return normalized


def _symlink_target_path(link_path: str, target: str) -> str | None:
    if not target or "\x00" in target:
        return None
    if target.startswith("/"):
        resolved = _normalized_payload_path(target)
    else:
        resolved = posixpath.normpath(
            posixpath.join(posixpath.dirname(link_path), target)
        )
    if resolved != CUSTOM_PREFIX and not resolved.startswith(CUSTOM_PREFIX + "/"):
        return None
    return resolved


def _valid_payload_symlink(
    link_path: str,
    target: str,
    members: dict[str, tarfile.TarInfo],
) -> bool:
    current = _symlink_target_path(link_path, target)
    visited = {link_path}
    while current is not None and current not in visited:
        visited.add(current)
        member = members.get(current)
        if member is None:
            return False
        if member.isfile():
            return True
        if not member.issym():
            return False
        current = _symlink_target_path(current, member.linkname)
    return False


def _valid_payload_hardlink(
    link_path: str,
    target: str,
    members: dict[str, tarfile.TarInfo],
) -> bool:
    current = _normalized_payload_path(target)
    visited = {link_path}
    while current not in visited:
        if current != CUSTOM_PREFIX and not current.startswith(CUSTOM_PREFIX + "/"):
            return False
        visited.add(current)
        member = members.get(current)
        if member is None:
            return False
        if member.isfile():
            return True
        if not member.islnk():
            return False
        current = _normalized_payload_path(member.linkname)
    return False


def payload_paths(package: Package) -> set[str]:
    paths: set[str] = set()
    with data_tar(package.path) as archive:
        entries = archive.getmembers()
        members = {
            _normalized_payload_path(member.name): member
            for member in entries
            if member.name
        }
        for member in entries:
            path = _normalized_payload_path(member.name)
            if member.isfile():
                paths.add(path)
            elif member.issym() and _valid_payload_symlink(path, member.linkname, members):
                paths.add(path)
            elif member.islnk() and _valid_payload_hardlink(path, member.linkname, members):
                paths.add(path)
    return paths


def payload_names(package: Package) -> set[str]:
    return {_tar_member_basename(path) for path in payload_paths(package)}


def payload_executable_paths(package: Package) -> set[str]:
    executable = set()
    with data_tar(package.path) as archive:
        entries = archive.getmembers()
        members = {
            _normalized_payload_path(member.name): member
            for member in entries
            if member.name
        }
        for path, member in members.items():
            if path != CUSTOM_PREFIX and not path.startswith(CUSTOM_PREFIX + "/"):
                continue
            current = path
            visited = set()
            target_member = None
            while current not in visited:
                visited.add(current)
                target_member = members.get(current)
                if target_member is None:
                    break
                if target_member.isfile():
                    break
                if target_member.issym():
                    current = _symlink_target_path(current, target_member.linkname) or ""
                elif target_member.islnk():
                    current = _normalized_payload_path(target_member.linkname)
                else:
                    break
                if not current:
                    target_member = None
                    break
            if (
                target_member is not None
                and target_member.isfile()
                and target_member.mode & 0o111
            ):
                executable.add(path)
    return executable


def payload_library_names(package: Package) -> set[str]:
    names = set()
    for path in payload_paths(package):
        relative = path[len(CUSTOM_PREFIX) + 1:] if path.startswith(CUSTOM_PREFIX + "/") else ""
        parts = relative.split("/")
        if len(parts) >= 2 and (parts[0] in {"lib", "lib64"} or (parts[0] == "usr" and len(parts) >= 3 and parts[1] in {"lib", "lib64"})):
            names.add(parts[-1])
    return names


def maintainer_script_interpreters(package: Package) -> set[str]:
    interpreters: set[str] = set()
    with control_tar(package.path) as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            if _tar_member_basename(member.name) not in MAINTAINER_SCRIPT_NAMES:
                continue
            extracted = archive.extractfile(member)
            if extracted is None:
                continue
            first_line = extracted.readline().decode("utf-8", "replace").strip()
            if not first_line.startswith("#!"):
                continue
            fields = first_line[2:].strip().split()
            if not fields:
                raise SystemExit(f"Empty interpreter in {package.name} maintainer script")
            interpreter = fields[0]
            if interpreter.startswith(CUSTOM_PREFIX_SLASH + "/"):
                relative = interpreter[len(CUSTOM_PREFIX_SLASH) + 1:]
                if (
                    not relative
                    or relative.startswith("/")
                    or posixpath.normpath(relative) != relative
                    or any(part in {"", ".", ".."} for part in relative.split("/"))
                ):
                    raise SystemExit(
                        f"Invalid custom-prefix interpreter path in {package.name}: {interpreter}"
                    )
                interpreters.add(relative)
    return interpreters


def _cstring(data: bytes, offset: int) -> str:
    end = data.find(b"\0", offset)
    if end < 0:
        end = len(data)
    return data[offset:end].decode("utf-8", "replace")


def _elf_file_offset(
    virtual_address: int,
    size: int,
    load_segments: list[tuple[int, int, int]],
) -> int:
    for virtual_start, file_start, file_size in load_segments:
        if virtual_start <= virtual_address and virtual_address + size <= virtual_start + file_size:
            return file_start + (virtual_address - virtual_start)
    raise SystemExit("ELF dynamic string table is not backed by a PT_LOAD segment")


def elf_needed(data: bytes) -> set[str]:
    if data[:4] != b"\x7fELF":
        return set()
    if len(data) < 0x40:
        raise SystemExit("Truncated ELF header")
    if data[4] != 2 or data[5] != 1 or data[6] != 1:
        raise SystemExit("Expected 64-bit little-endian ELF with current ELF version")
    elf_type = struct.unpack_from("<H", data, 0x10)[0]
    machine = struct.unpack_from("<H", data, 0x12)[0]
    if machine != 183:  # EM_AARCH64
        raise SystemExit(f"Expected AArch64 ELF (e_machine=183), found {machine}")
    if struct.unpack_from("<I", data, 0x14)[0] != 1:
        raise SystemExit("Unsupported ELF header version")
    header_size = struct.unpack_from("<H", data, 0x34)[0]
    if header_size < 64:
        raise SystemExit("Invalid ELF header size")

    phoff = struct.unpack_from("<Q", data, 0x20)[0]
    phentsize = struct.unpack_from("<H", data, 0x36)[0]
    phnum = struct.unpack_from("<H", data, 0x38)[0]
    if phnum == 0:
        if elf_type == 1:  # ET_REL object files have no program-header table.
            return set()
        raise SystemExit("Executable ELF has no program-header table")
    if phentsize < 56 or phoff < header_size or phoff + phentsize * phnum > len(data):
        raise SystemExit("Invalid or truncated ELF program-header table")

    load_segments: list[tuple[int, int, int]] = []
    dynamic_segment: tuple[int, int] | None = None
    for index in range(phnum):
        offset = phoff + index * phentsize
        p_type, _flags, p_offset, p_vaddr, _p_paddr, p_filesz, _p_memsz, _align = (
            struct.unpack_from("<IIQQQQQQ", data, offset)
        )
        if p_offset + p_filesz > len(data):
            raise SystemExit("ELF program segment extends beyond the file")
        if p_type == 1:  # PT_LOAD
            load_segments.append((p_vaddr, p_offset, p_filesz))
        elif p_type == 2:  # PT_DYNAMIC
            dynamic_segment = (p_offset, p_filesz)

    if dynamic_segment is None:
        return set()

    dynamic_offset, dynamic_size = dynamic_segment
    if dynamic_size == 0 or dynamic_size % 16:
        raise SystemExit("Malformed ELF PT_DYNAMIC segment")
    string_table_address: int | None = None
    string_table_size: int | None = None
    needed_offsets: list[int] = []
    terminated = False
    for offset in range(dynamic_offset, dynamic_offset + dynamic_size, 16):
        tag, value = struct.unpack_from("<QQ", data, offset)
        if tag == 0:  # DT_NULL
            terminated = True
            break
        if tag == 1:  # DT_NEEDED
            needed_offsets.append(value)
        elif tag == 5:  # DT_STRTAB
            if string_table_address is not None and string_table_address != value:
                raise SystemExit("ELF has conflicting DT_STRTAB entries")
            string_table_address = value
        elif tag == 10:  # DT_STRSZ
            if string_table_size is not None and string_table_size != value:
                raise SystemExit("ELF has conflicting DT_STRSZ entries")
            string_table_size = value

    if not terminated:
        raise SystemExit("ELF PT_DYNAMIC segment lacks DT_NULL terminator")
    if not needed_offsets:
        return set()
    if string_table_address is None or string_table_size is None:
        raise SystemExit("ELF DT_NEEDED entries lack DT_STRTAB/DT_STRSZ")
    string_offset = _elf_file_offset(string_table_address, string_table_size, load_segments)
    strings = data[string_offset : string_offset + string_table_size]
    needed: set[str] = set()
    for name_offset in needed_offsets:
        if name_offset >= len(strings):
            raise SystemExit("ELF DT_NEEDED string offset is out of bounds")
        name_end = strings.find(b"\0", name_offset)
        if name_end < 0:
            raise SystemExit("ELF DT_NEEDED string is not NUL-terminated")
        name = strings[name_offset:name_end].decode("utf-8", "replace")
        if not name:
            raise SystemExit("ELF contains an empty DT_NEEDED entry")
        if "/" in name:
            raise SystemExit(f"Unsupported path-valued ELF DT_NEEDED entry: {name}")
        needed.add(name)
    return needed


def elf_dependencies(package: Package) -> set[str]:
    needed: set[str] = set()
    with data_tar(package.path) as archive:
        for member in archive.getmembers():
            if not member.isfile() or member.size == 0:
                continue
            extracted = archive.extractfile(member)
            if extracted is None:
                continue
            data = extracted.read()
            if data[:4] == b"\x7fELF":
                needed.update(elf_needed(data))
    return needed


def _format_dependency_clause(
    clause: list[tuple[str, str | None, str | None, str | None]],
) -> str:
    formatted = []
    for name, architecture, operator, version in clause:
        item = f"{name}:{architecture}" if architecture else name
        if operator:
            item += f" ({operator} {version})"
        formatted.append(item)
    return " | ".join(formatted)


def _alternative_packages(
    alternative: tuple[str, str | None, str | None, str | None],
    packages: dict[str, Package],
    virtual: dict[str, list[tuple[Package, str | None]]],
    native_architecture: str = "aarch64",
) -> list[Package]:
    name, architecture, operator, required = alternative
    candidates = (
        [(packages[name], packages[name].version)] if name in packages else []
    ) + virtual.get(name, [])
    resolved = []
    seen = set()
    for candidate, provided_version in candidates:
        if candidate.name in seen:
            continue
        if architecture == "any" and candidate.multi_arch != "allowed":
            continue
        if architecture == "native" and candidate.architecture not in {
            native_architecture, "all"
        }:
            continue
        if architecture not in {None, "any", "native"} and candidate.architecture not in {
            architecture, "all"
        }:
            continue
        if operator is not None:
            if required is None or provided_version is None:
                continue
            if not version_satisfies(provided_version, operator, required):
                continue
        seen.add(candidate.name)
        resolved.append(candidate)
    return resolved


def _alternative_package(
    alternative: tuple[str, str | None, str | None, str | None],
    packages: dict[str, Package],
    virtual: dict[str, list[tuple[Package, str | None]]],
    native_architecture: str = "aarch64",
) -> Package | None:
    candidates = _alternative_packages(
        alternative, packages, virtual, native_architecture
    )
    return candidates[0] if candidates else None


def control_closure(
    targets: list[str],
    packages: dict[str, Package],
    virtual: dict[str, list[tuple[Package, str | None]]],
) -> tuple[dict[str, Package], dict[str, set[str]], list[str]]:
    selected: dict[str, Package] = {}
    reasons: dict[str, set[str]] = {}
    missing: list[str] = []

    def expand(
        package: Package,
        current: dict[str, Package],
        current_reasons: dict[str, set[str]],
    ) -> tuple[dict[str, Package], dict[str, set[str]], bool]:
        if package.name in current:
            return current, current_reasons, True
        current = dict(current)
        current_reasons = {
            name: set(values) for name, values in current_reasons.items()
        }
        current[package.name] = package
        current_reasons.setdefault(package.name, set()).add("control")
        for clause in package.pre_depends + package.depends:
            satisfied = False
            for alternative in clause:
                for candidate in _alternative_packages(
                    alternative, packages, virtual
                ):
                    trial, trial_reasons, valid = expand(
                        candidate, current, current_reasons
                    )
                    if valid:
                        trial_reasons.setdefault(candidate.name, set()).add(
                            f"control:{package.name}"
                        )
                        current, current_reasons = trial, trial_reasons
                        satisfied = True
                        break
                if satisfied:
                    break
            if not satisfied:
                return current, current_reasons, False
        return current, current_reasons, True

    for target in targets:
        direct = packages.get(target)
        candidates = [direct] if direct is not None else [
            candidate for candidate, _ in virtual.get(target, [])
        ]
        resolved = None
        for candidate in candidates:
            trial, trial_reasons, valid = expand(candidate, selected, reasons)
            if valid:
                selected, reasons = trial, trial_reasons
                reasons.setdefault(candidate.name, set()).add("requested")
                resolved = candidate
                break
        if resolved is None:
            missing.append(target)
    # Preserve actionable dependency diagnostics for roots whose closure cannot
    # be satisfied; alternatives are deliberately tried before reporting a miss.
    for target in targets:
        if target not in selected and not any(
            target == provided for package in selected.values()
            for provided, _ in package.provides
        ):
            continue
        root = packages.get(target)
        if root is None:
            continue
        for clause in root.pre_depends + root.depends:
            if not any(
                candidate.name in selected
                for alternative in clause
                for candidate in _alternative_packages(alternative, packages, virtual)
            ):
                missing.append(_format_dependency_clause(clause))
    return selected, reasons, missing


def _provider_from_payload(
    soname: str,
    packages: dict[str, Package],
    cache: dict[str, set[str]],
) -> Package | None:
    for name in sorted(packages):
        package = packages[name]
        if name not in cache:
            cache[name] = payload_library_names(package)
        if soname in cache[name]:
            return package
    return None


def provider_for_soname(
    soname: str,
    packages: dict[str, Package],
    payload_cache: dict[str, set[str]],
) -> Package | None:
    return _provider_from_payload(soname, packages, payload_cache)


def _merge_control_closure(
    package_names: list[str],
    packages: dict[str, Package],
    virtual: dict[str, list[tuple[Package, str | None]]],
    selected: dict[str, Package],
    reasons: dict[str, set[str]],
    missing: list[str],
) -> bool:
    resolved, resolved_reasons, resolved_missing = control_closure(
        package_names, packages, virtual
    )
    missing.extend(resolved_missing)
    added = False
    for name, package in resolved.items():
        if name not in selected:
            selected[name] = package
            added = True
        reasons.setdefault(name, set()).update(resolved_reasons.get(name, set()))
    return added


def resolve_installation_closure(
    targets: list[str],
    includes: list[str],
    packages: dict[str, Package],
    *,
    allow_system_sonames: set[str] | None = None,
) -> tuple[dict[str, Package], dict[str, set[str]], list[str], list[str]]:
    allow_system_sonames = SYSTEM_SONAMES if allow_system_sonames is None else allow_system_sonames
    virtual: dict[str, list[tuple[Package, str | None]]] = {}
    for package in packages.values():
        for provided, provided_version in package.provides:
            virtual.setdefault(provided, []).append((package, provided_version))

    selected, reasons, missing = control_closure(targets, packages, virtual)
    for include in includes:
        resolved = packages.get(include)
        if resolved is None:
            candidates = virtual.get(include, [])
            resolved = candidates[0][0] if candidates else None
        if resolved is None:
            missing.append(include)
            continue
        reasons.setdefault(resolved.name, set()).add("explicit")
        _merge_control_closure(
            [resolved.name], packages, virtual, selected, reasons, missing
        )
        reasons.setdefault(resolved.name, set()).discard("requested")

    payload_cache: dict[str, set[str]] = {}
    payload_path_cache: dict[str, set[str]] = {}
    payload_executable_cache: dict[str, set[str]] = {}
    elf_cache: dict[str, set[str]] = {}
    while True:
        progress = False
        provided_sonames: dict[str, str] = {}
        for package in selected.values():
            if package.name not in payload_cache:
                payload_cache[package.name] = payload_library_names(package)
            for name in payload_cache[package.name]:
                provided_sonames.setdefault(name, package.name)

        needed_by: dict[str, set[str]] = {}
        for package in selected.values():
            if package.name not in elf_cache:
                elf_cache[package.name] = elf_dependencies(package)
            for soname in elf_cache[package.name]:
                if soname in provided_sonames or soname in allow_system_sonames:
                    continue
                needed_by.setdefault(soname, set()).add(package.name)

        for soname, dependants in sorted(needed_by.items()):
            provider = provider_for_soname(soname, packages, payload_cache)
            if provider is None:
                missing.append(soname)
                continue
            reasons.setdefault(provider.name, set()).add(f"elf:{soname}")
            for dependant in dependants:
                reasons.setdefault(dependant, set()).add(f"elf-needer:{soname}")
            if _merge_control_closure(
                [provider.name], packages, virtual, selected, reasons, missing
            ):
                progress = True
            reasons.setdefault(provider.name, set()).discard("requested")
            if provider.name not in selected:
                missing.append(soname)

        script_interpreters: dict[str, set[str]] = {}
        for package in selected.values():
            for interpreter in maintainer_script_interpreters(package):
                script_interpreters.setdefault(interpreter, set()).add(package.name)
        for package in selected.values():
            if package.name not in payload_path_cache:
                payload_path_cache[package.name] = payload_paths(package)
            if package.name not in payload_executable_cache:
                payload_executable_cache[package.name] = payload_executable_paths(package)
        for interpreter, scripts in sorted(script_interpreters.items()):
            interpreter_path = f"{CUSTOM_PREFIX}/{interpreter}"
            if any(
                interpreter_path in payload_executable_cache.get(name, set())
                for name in selected
            ):
                continue
            provider = None
            for candidate in sorted(packages.values(), key=lambda item: item.name):
                if candidate.name not in payload_path_cache:
                    payload_path_cache[candidate.name] = payload_paths(candidate)
                if candidate.name not in payload_executable_cache:
                    payload_executable_cache[candidate.name] = payload_executable_paths(candidate)
                if interpreter_path in payload_executable_cache[candidate.name]:
                    provider = candidate
                    break
            if provider is None:
                missing.append(interpreter_path)
                continue
            reasons.setdefault(provider.name, set()).add(f"script:{interpreter}")
            for script in scripts:
                reasons.setdefault(script, set()).add(f"script-needer:{interpreter}")
            if _merge_control_closure(
                [provider.name], packages, virtual, selected, reasons, missing
            ):
                progress = True
            reasons.setdefault(provider.name, set()).discard("requested")
            if provider.name not in selected:
                missing.append(interpreter_path)

        if missing or not progress:
            break

    return selected, reasons, missing, sorted(allow_system_sonames)


def read_sha256sums(path: Path) -> dict[str, str]:
    checksums: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, separator, filename = line.partition("  ")
        if (
            not separator
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not filename
            or filename.startswith("/")
            or "\\" in filename
            or posixpath.normpath(filename) != filename
            or any(part in {"", ".", ".."} for part in filename.split("/"))
            or not filename.endswith(".deb")
        ):
            raise SystemExit(f"Invalid SHA256SUMS line: {line!r}")
        name = posixpath.basename(filename)
        if name in checksums:
            raise SystemExit(f"Duplicate SHA256SUMS entry for {name}")
        checksums[name] = digest
    if not checksums:
        raise SystemExit(f"SHA256SUMS contains no archive checksums: {path}")
    return checksums


def copy_selected_debs(
    selected: dict[str, Package],
    output: Path,
    sha256sums: Path,
) -> dict[str, dict]:
    checksums = read_sha256sums(sha256sums)
    output.mkdir(parents=True, exist_ok=True)
    expected_debs = {package.deb for package in selected.values()}
    unexpected_debs = {
        path.name for path in output.glob("*.deb") if path.name not in expected_debs
    }
    if unexpected_debs:
        raise SystemExit(
            f"Output directory contains unselected archives: {sorted(unexpected_debs)}"
        )
    records: dict[str, dict] = {}
    for package in selected.values():
        expected = checksums.get(package.deb)
        if expected is None:
            raise SystemExit(f"Missing checksum for {package.deb} in {sha256sums}")
        source = package.path
        data = source.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise SystemExit(
                f"Checksum mismatch for {package.deb}: got {actual}, expected {expected}"
            )
        destination = output / package.deb
        if destination.is_symlink():
            raise SystemExit(f"Refusing to overwrite symlink destination: {destination}")
        destination.write_bytes(data)
        records[package.name] = {
            "deb": package.deb,
            "sha256": actual,
            "size_bytes": len(data),
        }
    with (output / "SHA256SUMS.selected").open("w", encoding="utf-8", newline="\n") as handle:
        for package in sorted(selected.values(), key=lambda item: item.deb):
            handle.write(f"{records[package.name]['sha256']}  {package.deb}\n")
    return records


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--debs", type=Path, required=True)
    parser.add_argument("--audits", type=Path, required=True)
    parser.add_argument("--sha256sums", type=Path, required=True)
    parser.add_argument("--target", action="append", required=True)
    parser.add_argument("--include", action="append", default=[])
    parser.add_argument("--allow-system-soname", action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()

    packages = load_package_set(args.audits)
    for package in packages.values():
        package.path = args.debs / package.deb
        if not package.path.is_file():
            raise SystemExit(f"Missing archive: {package.path}")

    allowed = set(SYSTEM_SONAMES)
    allowed.update(args.allow_system_soname)
    selected, reasons, missing, allowed_system = resolve_installation_closure(
        args.target,
        args.include,
        packages,
        allow_system_sonames=allowed,
    )
    if missing:
        raise SystemExit("Unresolved installation requirements: " + ", ".join(sorted(set(missing))))

    records = copy_selected_debs(selected, args.output, args.sha256sums)
    manifest = {
        "schema": 1,
        "prefix": "/" + CUSTOM_PREFIX,
        "targets": args.target,
        "includes": args.include,
        "package_count": len(selected),
        "total_bytes": sum(record["size_bytes"] for record in records.values()),
        "system_sonames": allowed_system,
        "packages": [
            {
                "package": package.name,
                "version": package.version,
                "deb": package.deb,
                "sha256": records[package.name]["sha256"],
                "size_bytes": records[package.name]["size_bytes"],
                "reasons": sorted(reasons.get(package.name, set())),
            }
            for package in sorted(selected.values(), key=lambda item: item.name)
        ],
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(
        f"Selected {manifest['package_count']} packages "
        f"({manifest['total_bytes']} bytes) for {', '.join(args.target)}"
    )
    for package in manifest["packages"]:
        reasons = ",".join(package["reasons"])
        print(f"  {package['package']:24} {package['deb']:55} {reasons}")


if __name__ == "__main__":
    main()
