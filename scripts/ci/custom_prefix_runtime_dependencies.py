#!/usr/bin/env python3
"""Detect undeclared ELF runtime dependencies in custom-prefix packages."""
from __future__ import annotations

import os
import struct
import subprocess
import tempfile
from pathlib import Path

from validate_custom_prefix_package_set import load_package

CUSTOM_PREFIX = "data/data/com.termux.dev/files/usr"


def _parse_elf_stream(handle) -> tuple[str | None, list[str]]:
    ident = handle.read(16)
    if len(ident) < 16 or ident[:4] != b"\x7fELF" or ident[4] != 2 or ident[5] != 1:
        return None, []
    handle.seek(0)
    header = handle.read(64)
    if len(header) < 64:
        return None, []
    phoff = struct.unpack_from("<Q", header, 32)[0]
    phentsize = struct.unpack_from("<H", header, 54)[0]
    phnum = struct.unpack_from("<H", header, 56)[0]
    if phentsize < 56 or phnum == 0:
        return None, []

    loads: list[tuple[int, int, int]] = []
    dynamic: tuple[int, int] | None = None
    for index in range(phnum):
        handle.seek(phoff + index * phentsize)
        program = handle.read(56)
        if len(program) < 56:
            return None, []
        p_type = struct.unpack_from("<I", program, 0)[0]
        p_offset = struct.unpack_from("<Q", program, 8)[0]
        p_vaddr = struct.unpack_from("<Q", program, 16)[0]
        p_filesz = struct.unpack_from("<Q", program, 32)[0]
        if p_type == 1:
            loads.append((p_vaddr, p_offset, p_filesz))
        elif p_type == 2:
            dynamic = (p_offset, p_filesz)
    if dynamic is None:
        return None, []

    handle.seek(dynamic[0])
    dynamic_data = handle.read(dynamic[1])
    needed_offsets: list[int] = []
    strtab_vaddr: int | None = None
    strtab_size = 0
    soname_offset: int | None = None
    for offset in range(0, len(dynamic_data) - 15, 16):
        tag, value = struct.unpack_from("<qQ", dynamic_data, offset)
        if tag == 0:
            break
        if tag == 1:
            needed_offsets.append(value)
        elif tag == 5:
            strtab_vaddr = value
        elif tag == 10:
            strtab_size = value
        elif tag == 14:
            soname_offset = value
    if strtab_vaddr is None:
        return None, []

    strtab_file_offset = None
    for vaddr, file_offset, filesz in loads:
        if vaddr <= strtab_vaddr < vaddr + filesz:
            strtab_file_offset = file_offset + (strtab_vaddr - vaddr)
            break
    if strtab_file_offset is None:
        return None, []

    read_size = strtab_size if 0 < strtab_size <= 16 * 1024 * 1024 else 1024 * 1024
    handle.seek(strtab_file_offset)
    strtab = handle.read(read_size)

    def c_string(offset: int) -> str:
        if offset < 0 or offset >= len(strtab):
            return ""
        end = strtab.find(b"\0", offset)
        if end < 0:
            end = len(strtab)
        return strtab[offset:end].decode("utf-8", "replace")

    soname = c_string(soname_offset) if soname_offset is not None else None
    needed = sorted({name for offset in needed_offsets if (name := c_string(offset))})
    return soname or None, needed


def elf_dynamic_info(path: Path) -> tuple[str | None, list[str]]:
    try:
        with path.open("rb") as handle:
            return _parse_elf_stream(handle)
    except (OSError, struct.error, ValueError):
        return None, []


def compute_overrides(
    packages: dict[str, dict],
    provided: dict[str, set[str]],
    needed: dict[str, dict[str, set[str]]],
) -> list[dict]:
    providers_by_soname: dict[str, set[str]] = {}
    for package, names in provided.items():
        for name in names:
            providers_by_soname.setdefault(name, set()).add(package)

    virtual: dict[str, list[str]] = {}
    for name, package in packages.items():
        for provided_name, _version in package["provides"]:
            virtual.setdefault(provided_name, []).append(name)

    reachable_cache: dict[str, set[str]] = {}

    def reachable(start: str) -> set[str]:
        cached = reachable_cache.get(start)
        if cached is not None:
            return cached
        seen = {start}
        stack = [start]
        while stack:
            current = stack.pop()
            package = packages.get(current)
            if package is None:
                continue
            for clause in package["pre_depends"] + package["depends"]:
                for alternative in clause:
                    name = alternative[0]
                    candidates: set[str] = set()
                    if name in packages:
                        candidates.add(name)
                    candidates.update(virtual.get(name, []))
                    for candidate in candidates:
                        if candidate not in seen:
                            seen.add(candidate)
                            stack.append(candidate)
        reachable_cache[start] = seen
        return seen

    grouped: dict[tuple[str, str], dict[str, set[str]]] = {}
    for package_name in sorted(needed):
        if package_name not in packages:
            continue
        declared = reachable(package_name)
        for soname in sorted(needed[package_name]):
            providers = sorted(
                provider
                for provider in providers_by_soname.get(soname, set())
                if provider in packages and provider != package_name
            )
            if not providers or any(provider in declared for provider in providers):
                continue
            dependency = " | ".join(providers)
            record = grouped.setdefault(
                (package_name, dependency),
                {"sonames": set(), "references": set()},
            )
            record["sonames"].add(soname)
            record["references"].update(needed[package_name][soname])

    overrides: list[dict] = []
    for (package_name, dependency), record in sorted(grouped.items()):
        overrides.append(
            {
                "package": package_name,
                "dependency": dependency,
                "sonames": sorted(record["sonames"]),
                "referenced_by": sorted(record["references"]),
            }
        )
    return overrides


def discover_runtime_dependencies(debs: list[Path]) -> list[dict]:
    packages: dict[str, dict] = {}
    provided: dict[str, set[str]] = {}
    needed: dict[str, dict[str, set[str]]] = {}

    for deb in debs:
        package = load_package(deb)
        name = package["name"]
        if name in packages:
            raise SystemExit(f"Duplicate package while scanning runtime dependencies: {name}")
        packages[name] = package
        package_provided: set[str] = set()
        package_needed: dict[str, set[str]] = {}
        with tempfile.TemporaryDirectory(prefix="termux-runtime-deps-") as temp:
            root = Path(temp)
            result = subprocess.run(
                ["dpkg-deb", "-x", str(deb), str(root)],
                text=True,
                capture_output=True,
            )
            if result.returncode != 0:
                raise SystemExit(
                    f"Failed to extract {deb} for runtime dependency analysis:\n{result.stderr}"
                )
            prefix_root = root / CUSTOM_PREFIX
            if not prefix_root.is_dir():
                raise SystemExit(f"Extracted archive has no custom prefix: {deb}")
            lib_dir = prefix_root / "lib"
            if lib_dir.is_dir():
                for child in lib_dir.iterdir():
                    if child.is_symlink() or child.is_file():
                        package_provided.add(child.name)
            for dirpath, _dirnames, filenames in os.walk(prefix_root, followlinks=False):
                for filename in filenames:
                    path = Path(dirpath) / filename
                    if path.is_symlink():
                        continue
                    try:
                        with path.open("rb") as handle:
                            if handle.read(4) != b"\x7fELF":
                                continue
                    except OSError:
                        continue
                    _soname, sonames = elf_dynamic_info(path)
                    if not sonames:
                        continue
                    relative = path.relative_to(prefix_root).as_posix()
                    for soname in sonames:
                        package_needed.setdefault(soname, set()).add(relative)
        provided[name] = package_provided
        needed[name] = package_needed

    return compute_overrides(packages, provided, needed)
