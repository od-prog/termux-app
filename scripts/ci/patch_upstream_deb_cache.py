#!/usr/bin/env python3
"""Add guarded opt-in reuse of custom-built debs to the pinned bootstrap script."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

TARGET = Path("scripts/build-bootstraps.sh")

ANCHOR = '\tlocal TERMUX_ARCH="$1"\n\tlocal package_name="$2"\n'

PATCH = '''\tlocal TERMUX_ARCH="$1"
\tlocal package_name="$2"

\t# Opt-in only: the workflow creates this marker after validating a cache
\t# produced by a successful build from the same pinned inputs.
\tif [[ -f "$TERMUX_BUILT_DEBS_DIRECTORY/.reuse-debs" && -d "$TERMUX_BUILT_DEBS_DIRECTORY" ]]; then
\t\tlocal cached_debs=()
\t\tlocal cached_deb
\t\tlocal reuse_valid="true"
\t\twhile IFS= read -r cached_deb; do
\t\t\tcached_debs+=("$cached_deb")
\t\tdone < <(find "$TERMUX_BUILT_DEBS_DIRECTORY" -maxdepth 1 -type f \\( -name "${package_name}_*_${TERMUX_ARCH}.deb" -o -name "${package_name}_*_all.deb" \\) -print)
\t\tif (( ${#cached_debs[@]} > 0 )); then
\t\t\tfor cached_deb in "${cached_debs[@]}"; do
\t\t\t\tif ! dpkg-deb --info "$cached_deb" >/dev/null 2>&1; then
\t\t\t\t\techo "[!] Cached deb is not valid; rebuilding '$package_name': $cached_deb" >&2
\t\t\t\t\treuse_valid="false"
\t\t\t\tfi
\t\t\tdone
\t\t\tif [[ "$reuse_valid" == "true" ]]; then
\t\t\t\techo "[*] Reusing cached deb(s) for '$package_name' ($TERMUX_ARCH): ${cached_debs[*]}"
\t\t\t\treturn 0
\t\t\tfi
\t\t\trm -f -- "${cached_debs[@]}"
\t\tfi
\tfi
'''


def patch_text(source: str) -> str:
    if source.count(ANCHOR) != 1:
        raise SystemExit(
            "Expected exactly one build_package arch/name anchor; upstream source drift or an already-applied patch was detected."
        )
    if ".reuse-debs" in source:
        raise SystemExit("The cached-deb reuse patch is already applied; refusing to patch again.")
    patched = source.replace(ANCHOR, PATCH, 1)
    if patched.count(".reuse-debs") != 1:
        raise SystemExit("Patched cached-deb marker validation failed.")
    if patched.count('Reusing cached deb(s) for') != 1:
        raise SystemExit("Patched cached-deb reuse message validation failed.")
    if patched.count("dpkg-deb --info") != 1:
        raise SystemExit("Patched cached-deb validation call is missing.")
    if patched.count('find "$TERMUX_BUILT_DEBS_DIRECTORY"') != 1:
        raise SystemExit("Patched cached-deb lookup is missing.")
    return patched


def main() -> None:
    if len(sys.argv) > 2:
        raise SystemExit("Usage: patch_upstream_deb_cache.py [path-to-build-bootstraps.sh]")
    path = Path(sys.argv[1]) if len(sys.argv) == 2 else TARGET
    source = path.read_text(encoding="utf-8")
    patched = patch_text(source)
    path.write_text(patched, encoding="utf-8")
    digest = hashlib.sha256(patched.encode("utf-8")).hexdigest()
    print(f"Patched {path}")
    print(f"SHA256: {digest}")


if __name__ == "__main__":
    main()
