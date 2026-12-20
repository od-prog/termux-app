#!/usr/bin/env python3
"""Add bounded Git source-fetch retries and canonical package-source mirrors in pinned Termux builds."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

MIRROR_REWRITES = (
    ("http://mirrors.kernel.org/gnu/", "https://ftp.gnu.org/gnu/"),
    ("https://mirrors.kernel.org/gnu/", "https://ftp.gnu.org/gnu/"),
    ("http://mirrors.kernel.org/pub/software/", "https://www.kernel.org/pub/software/"),
    ("https://mirrors.kernel.org/pub/software/", "https://www.kernel.org/pub/software/"),
    ("http://mirrors.kernel.org/sourceware/", "https://mirrors.edge.kernel.org/sourceware/"),
    ("https://mirrors.kernel.org/sourceware/", "https://mirrors.edge.kernel.org/sourceware/"),
)
GIT_SOURCE_ANCHOR = 'TERMUX_PKG_SRCURL="https://mirrors.kernel.org/pub/software/scm/git/git-${TERMUX_PKG_VERSION}.tar.xz"'
GIT_SOURCE_REPLACEMENT = 'TERMUX_PKG_SRCURL="https://www.kernel.org/pub/software/scm/git/git-${TERMUX_PKG_VERSION}.tar.xz"'
ANCHOR = "termux_git_clone_src() {\n"
CLONE_ANCHOR = '''\t\trm -rf "$TMP_CHECKOUT"
\t\tgit clone \\
\t\t\t--depth 1 \\
\t\t\t"${termux_pkg_branch_flags[@]}" \\
\t\t\t"$termux_pkg_srcurl" \\
\t\t\t"$TMP_CHECKOUT"
'''

REPLACEMENT = '''\t\t# Retry only transient transport/server failures. Authentication,
\t\t# missing-ref, and other permanent Git errors fail immediately.
\t\tlocal clone_attempt=1
\t\tlocal clone_max_attempts=4
\t\tlocal clone_delay=2
\t\tlocal clone_status=0
\t\tlocal clone_log="$TERMUX_PKG_CACHEDIR/git-clone.log"
\t\twhile :; do
\t\t\trm -rf "$TMP_CHECKOUT"
\t\t\tif git clone \\
\t\t\t\t--depth 1 \\
\t\t\t\t"${termux_pkg_branch_flags[@]}" \\
\t\t\t\t"$termux_pkg_srcurl" \\
\t\t\t\t"$TMP_CHECKOUT" >"$clone_log" 2>&1; then
\t\t\t\tcat "$clone_log"
\t\t\t\tbreak
\t\t\telse
\t\t\t\tclone_status=$?
\t\t\t\tcat "$clone_log" >&2
\t\t\t\tif (( clone_attempt >= clone_max_attempts )) || ! grep -Eiq \
\t\t\t\t\t'HTTP (429|500|502|503|504)|returned error: (429|500|502|503|504)|remote end hung up unexpectedly|Connection (timed out|reset)|Operation timed out|Could not resolve host|Failed to connect|TLS connection was non-properly terminated|unexpected disconnect while reading sideband packet' \
\t\t\t\t\t"$clone_log"; then
\t\t\t\t\trm -f "$clone_log"
\t\t\t\t\treturn "$clone_status"
\t\t\t\tfi
\t\t\t\techo "[!] Transient Git source-fetch failure (attempt $clone_attempt/$clone_max_attempts); retrying in ${clone_delay}s." >&2
\t\t\t\tsleep "$clone_delay"
\t\t\t\tclone_delay=$((clone_delay * 2))
\t\t\t\tclone_attempt=$((clone_attempt + 1))
\t\t\tfi
\t\tdone
\t\trm -f "$clone_log"
'''

def patch_text(source: str) -> str:
    if source.count(ANCHOR) != 1:
        raise SystemExit("Expected exactly one termux_git_clone_src function; upstream source drift or an already-applied patch was detected.")
    if source.count(CLONE_ANCHOR) != 1:
        raise SystemExit("Expected exactly one pinned upstream git-clone command; upstream source drift or an already-applied patch was detected.")
    if "clone_max_attempts=4" in source or "Transient Git source-fetch failure" in source:
        raise SystemExit("The bounded Git source-fetch retry patch is already present; refusing to patch twice.")
    patched = source.replace(CLONE_ANCHOR, REPLACEMENT, 1)
    for marker in (
        "local clone_max_attempts=4",
        "local clone_delay=2",
        'git clone \\',
        'return "$clone_status"',
        "Transient Git source-fetch failure",
        "HTTP (429|500|502|503|504)",
    ):
        if patched.count(marker) != 1:
            raise SystemExit(f"Patched Git retry validation failed for: {marker}")
    return patched

def patch_package_source_text(source: str) -> str:
    patched = source
    for anchor, replacement in MIRROR_REWRITES:
        patched = patched.replace(anchor, replacement)
    return patched

def patch_git_source_text(source: str) -> str:
    if source.count(GIT_SOURCE_ANCHOR) != 1:
        if GIT_SOURCE_REPLACEMENT in source:
            raise SystemExit("The canonical Git source mirror patch is already present; refusing to patch twice.")
        raise SystemExit("Expected exactly one pinned upstream Git source URL; upstream source drift was detected.")
    patched = patch_package_source_text(source)
    for marker in (
        GIT_SOURCE_REPLACEMENT,
        'TERMUX_PKG_SHA256=f0b0bf89264b9bd2e1c640363e7529643989da76281600473c50745cd34a607f',
    ):
        if patched.count(marker) != 1:
            raise SystemExit(f"Patched Git source validation failed for: {marker}")
    return patched

def package_build_files(base: Path) -> list[Path]:
    files: list[Path] = []
    for root in sorted(base.iterdir()):
        if not root.is_dir() or (root.name != "packages" and not root.name.endswith("-packages")):
            continue
        files.extend(sorted(root.rglob("build.sh")))
    return files

def patch_package_tree(base: Path) -> list[Path]:
    patched_paths: list[Path] = []
    for build_script in package_build_files(base):
        source = build_script.read_text(encoding="utf-8")
        patched = patch_package_source_text(source)
        for line in patched.splitlines():
            if "TERMUX_PKG_SRCURL" in line and "mirrors.kernel.org" in line:
                raise SystemExit(f"Unsupported mirrors.kernel.org source URL remains in: {build_script}")
        if patched == source:
            continue
        build_script.write_text(patched, encoding="utf-8")
        patched_paths.append(build_script)
    return patched_paths

def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: patch_upstream_git_clone_retry.py <termux_git_clone_src.sh>")
    path = Path(sys.argv[1])
    source = path.read_text(encoding="utf-8")
    patched = patch_text(source)
    path.write_text(patched, encoding="utf-8")
    git_source = Path("packages/git/build.sh")
    if not git_source.is_file():
        raise SystemExit(f"Pinned upstream Git build script is missing: {git_source}")
    patched_packages = patch_package_tree(Path("."))
    git_source_text = git_source.read_text(encoding="utf-8")
    for line in git_source_text.splitlines():
        if "TERMUX_PKG_SRCURL" in line and "mirrors.kernel.org" in line:
            raise SystemExit("Pinned Git source mirror was not rewritten.")
    for marker in (
        GIT_SOURCE_REPLACEMENT,
        'TERMUX_PKG_SHA256=f0b0bf89264b9bd2e1c640363e7529643989da76281600473c50745cd34a607f',
    ):
        if git_source_text.count(marker) != 1:
            raise SystemExit(f"Patched Git source validation failed for: {marker}")
    print(f"Patched bounded transient Git source-fetch retries: {path}")
    print(f"SHA256: {hashlib.sha256(patched.encode('utf-8')).hexdigest()}")
    print(f"Patched pinned package source mirrors: {len(patched_packages)}")
    print(f"Pinned Git source mirror canonical: {git_source}")
    print(f"SHA256: {hashlib.sha256(git_source_text.encode('utf-8')).hexdigest()}")

if __name__ == "__main__":
    main()
