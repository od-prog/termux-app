#!/usr/bin/env python3
"""Apply a narrowly scoped compatibility fix to the pinned Termux bootstrap script."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

TARGET = Path("scripts/build-bootstraps.sh")
ANCHOR = '''\t\tif [[ $FORCE_BUILD_PACKAGES == "1" ]]; then
\t\t\trm -f "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"/*
'''
PATCH = '''\t\t# Compatibility fix for the pinned upstream revision:
\t\t# the cleanup target is otherwise referenced before it is initialized.
\t\t# Package build markers for this bootstrap invocation live in the
\t\t# configured built-packages directory.
\t\tTERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="$TERMUX_BUILT_PACKAGES_DIRECTORY"
\t\tif [[ -z "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" ||
\t\t\t"$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" != "/data/data/.built-packages" ]]; then
\t\t\techo "[!] Refusing unsafe built-packages cleanup path: '$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH'" >&2
\t\t\texit 1
\t\tfi
\t\tmkdir -p -- "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"

\t\tif [[ $FORCE_BUILD_PACKAGES == "1" ]]; then
\t\t\trm -f "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"/*
'''

def patch_text(source: str) -> str:
    if source.count(ANCHOR) != 1:
        raise SystemExit(
            "Expected exactly one unpatched forced-build cleanup block; "
            "upstream source drift or an already-applied patch was detected."
        )
    if "TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH=" in source:
        raise SystemExit("The target variable already has an assignment; refusing to patch.")
    patched = source.replace(ANCHOR, PATCH, 1)
    if patched.count('TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="$TERMUX_BUILT_PACKAGES_DIRECTORY"') != 1:
        raise SystemExit("Patched assignment validation failed.")
    if patched.count('!= "/data/data/.built-packages"') != 1:
        raise SystemExit("Patched cleanup-path guard validation failed.")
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
