#!/usr/bin/env python3
"""Apply guarded compatibility fixes to the pinned Termux bootstrap script and nano package."""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

TARGET = Path("scripts/build-bootstraps.sh")
EXPECTED_BUILT_PACKAGES_DIRECTORY = "/data/data/.built-packages"

ANCHOR = '''\t\tif [[ $FORCE_BUILD_PACKAGES == "1" ]]; then
\t\t\trm -f "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"/*
\t\t\trm -f "$TERMUX_BUILT_DEBS_DIRECTORY"/*
\t\tfi
'''

PATCH_TEMPLATE = '''\t\tif [[ $FORCE_BUILD_PACKAGES == "1" ]]; then
\t\t\t# The pinned revision references this variable without defining it.
\t\t\t# Build markers are stored in TERMUX_BUILT_PACKAGES_DIRECTORY.
\t\t\tTERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="${TERMUX_BUILT_PACKAGES_DIRECTORY:-}"
\t\t\tif [[ -z "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" ||
\t\t\t\t"$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" != "@EXPECTED_BUILT_PACKAGES_DIRECTORY@" ]]; then
\t\t\t\techo "[!] Refusing unsafe built-packages cleanup path: '$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH'" >&2
\t\t\t\texit 1
\t\t\tfi
\t\t\tif [[ -L "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" ]]; then
\t\t\t\techo "[!] Refusing symlinked built-packages cleanup directory." >&2
\t\t\t\texit 1
\t\t\tfi
\t\t\tmkdir -p -- "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"
\t\t\tif [[ ! -d "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" || -L "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" ]]; then
\t\t\t\techo "[!] Built-packages cleanup target is not a real directory." >&2
\t\t\t\texit 1
\t\t\tfi
\t\t\trm -f "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"/*
\t\t\trm -f "$TERMUX_BUILT_DEBS_DIRECTORY"/*
\t\tfi
'''

PATCH = PATCH_TEMPLATE.replace("@EXPECTED_BUILT_PACKAGES_DIRECTORY@", EXPECTED_BUILT_PACKAGES_DIRECTORY)

ARCHIVE_MOVE_ANCHOR = '\tmv -f "${BOOTSTRAP_TMPDIR}/bootstrap-${1}.zip" "$TERMUX_PACKAGES_DIRECTORY/"\n'
ARCHIVE_MOVE_PATCH = (
    '\t# run-docker.sh loads a restricted AppArmor profile that only allows writes\n'
    '\t# under the build output directory, so keep the archive on that writable path.\n'
    '\tmv -f "${BOOTSTRAP_TMPDIR}/bootstrap-${1}.zip" "$TERMUX_BUILT_DEBS_DIRECTORY/"\n'
    '\tif [[ ! -s "$TERMUX_BUILT_DEBS_DIRECTORY/bootstrap-${1}.zip" ]]; then\n'
    '\t\techo "[!] Failed to move bootstrap archive into the build output directory." >&2\n'
    '\t\treturn 1\n'
    '\tfi\n'
)

NANO_SOURCE_RE = re.compile(
    r'https://(?:www\.)?nano-editor\.org/dist/latest/(nano-(?:[^/\"\s]+\.tar\.xz))'
)
NANO_SOURCE_REPLACEMENT = r'https://ftpmirror.gnu.org/nano/\1'


def patch_text(source: str) -> str:
    if source.count(ANCHOR) != 1:
        raise SystemExit("Expected exactly one unpatched forced-build cleanup block; upstream source drift or an already-applied patch was detected.")
    if source.count(ARCHIVE_MOVE_ANCHOR) != 1:
        raise SystemExit("Expected exactly one unpatched bootstrap archive move; upstream source drift or an already-applied patch was detected.")
    if "TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH=" in source:
        raise SystemExit("The target variable already has an assignment; refusing to patch.")
    if 'bootstrap-${1}.zip" "$TERMUX_BUILT_DEBS_DIRECTORY/"' in source:
        raise SystemExit("The bootstrap archive move already targets the output directory; refusing to patch.")
    patched = source.replace(ANCHOR, PATCH, 1).replace(ARCHIVE_MOVE_ANCHOR, ARCHIVE_MOVE_PATCH, 1)
    if patched.count('TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="${TERMUX_BUILT_PACKAGES_DIRECTORY:-}"') != 1:
        raise SystemExit("Patched per-build directory assignment validation failed.")
    if patched.count(f'!= "{EXPECTED_BUILT_PACKAGES_DIRECTORY}"') != 1:
        raise SystemExit("Patched cleanup-path guard validation failed.")
    if patched.count('if [[ -L "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" ]]') != 1:
        raise SystemExit("Patched symlink guard validation failed.")
    if patched.count('TERMUX_BUILT_DEBS_DIRECTORY/bootstrap-${1}.zip') != 1:
        raise SystemExit("Patched bootstrap archive destination validation failed.")
    return patched


def patch_nano_source(source: str) -> str:
    patched, count = NANO_SOURCE_RE.subn(NANO_SOURCE_REPLACEMENT, source)
    if count != 1:
        raise SystemExit(f"Expected exactly one nano latest-source URL; found {count}")
    if "nano-editor.org/dist/latest/" in patched:
        raise SystemExit("Nano latest-source URL remains after patch")
    if patched.count("https://ftpmirror.gnu.org/nano/nano-") != 1:
        raise SystemExit("Patched nano source URL validation failed")
    return patched


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--nano-source":
        path = Path(sys.argv[2])
        source = path.read_text(encoding="utf-8")
        patched = patch_nano_source(source)
        path.write_text(patched, encoding="utf-8")
        print(f"Patched nano source mirror: {path}")
        print(f"SHA256: {hashlib.sha256(patched.encode('utf-8')).hexdigest()}")
        return

    if len(sys.argv) > 2:
        raise SystemExit("Usage: patch_upstream_bootstrap.py [path-to-build-bootstraps.sh] | --nano-source [path-to-nano/build.sh]")
    path = Path(sys.argv[1]) if len(sys.argv) == 2 else TARGET
    source = path.read_text(encoding="utf-8")
    patched = patch_text(source)
    path.write_text(patched, encoding="utf-8")
    digest = hashlib.sha256(patched.encode("utf-8")).hexdigest()
    print(f"Patched {path}")
    print(f"SHA256: {digest}")


if __name__ == "__main__":
    main()
