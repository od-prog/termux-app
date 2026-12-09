#!/usr/bin/env python3
"""Apply a guarded compatibility fix to the pinned Termux bootstrap script."""
from __future__ import annotations

import hashlib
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

PATCH = PATCH_TEMPLATE.replace(
    "@EXPECTED_BUILT_PACKAGES_DIRECTORY@",
    EXPECTED_BUILT_PACKAGES_DIRECTORY,
)

def patch_text(source: str) -> str:
    if source.count(ANCHOR) != 1:
        raise SystemExit(
            "Expected exactly one unpatched forced-build cleanup block; "
            "upstream source drift or an already-applied patch was detected."
        )
    if "TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH=" in source:
        raise SystemExit("The target variable already has an assignment; refusing to patch.")
    patched = source.replace(ANCHOR, PATCH, 1)
    if patched.count('TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="${TERMUX_BUILT_PACKAGES_DIRECTORY:-}"') != 1:
        raise SystemExit("Patched per-build directory assignment validation failed.")
    if patched.count(f'!= "{EXPECTED_BUILT_PACKAGES_DIRECTORY}"') != 1:
        raise SystemExit("Patched cleanup-path guard validation failed.")
    if patched.count('if [[ -L "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" ]]') != 1:
        raise SystemExit("Patched symlink guard validation failed.")
    return patched

def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) == 2 else TARGET
    if len(sys.argv) > 2:
        raise SystemExit("Usage: patch_upstream_bootstrap.py [path-to-build-bootstraps.sh]")
    source = path.read_text(encoding="utf-8")
    patched = patch_text(source)
    path.write_text(patched, encoding="utf-8")
    digest = hashlib.sha256(patched.encode("utf-8")).hexdigest()
    print(f"Patched {path}")
    print(f"SHA256: {digest}")

if __name__ == "__main__":
    main()
