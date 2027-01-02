#!/usr/bin/env python3
"""Apply guarded compatibility fixes to pinned Termux bootstrap inputs."""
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

BOOTSTRAP_SUBPACKAGE_FILTER_ANCHOR = "\t\techo \"current_package_arch: '$current_package_arch'\"\n"
BOOTSTRAP_SUBPACKAGE_FILTER_PATCH = '''\t\t# The bootstrap package list does not request these optional dpkg
\t\t# tools. Their .deb files are emitted alongside dpkg and must not be
\t\t# registered as installed without their clang/make runtime dependencies.
\t\tif [[ "$current_package_name" == "dpkg-perl" || "$current_package_name" == "dpkg-scanpackages" ]]; then
\t\t\techo "[*] Skipping unrequested bootstrap subpackage '$current_package_name'..."
\t\t\tcontinue
\t\tfi

'''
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
NANO_SOURCE_REPLACEMENT = r'https://ftp.gnu.org/gnu/nano/\1'

TERMUX_TOOLS_PRE_CONFIGURE_ANCHOR = (
    "termux_step_pre_configure() {\n"
    "\tautoreconf -vfi\n"
    "}\n"
)
TERMUX_TOOLS_PRE_CONFIGURE_PATCH = (
    "termux_step_pre_configure() {\n"
    "\t# The pinned autotools helper passes --prefix but does not export the\n"
    "\t# Termux identity variables that termux-tools' configure.ac reads.\n"
    "\texport TERMUX_APP_PACKAGE=\"$TERMUX_APP__PACKAGE_NAME\"\n"
    "\texport TERMUX_BASE_DIR=\"$TERMUX__ROOTFS\"\n"
    "\texport TERMUX_CACHE_DIR=\"$TERMUX__CACHE_DIR\"\n"
    "\texport TERMUX_ANDROID_HOME=\"$TERMUX__HOME\"\n"
    "\texport TERMUX_PREFIX\n"
    "\tautoreconf -vfi\n"
    "}\n"
)

TERMUX_EXEC_INSTALL_LICENSE_ANCHOR = "termux_step_install_license() {\n"
TERMUX_EXEC_PREFIX_SOURCE_PATCH = (
    "termux_step_post_get_source() {\n"
    "\t# Installed headers and helper scripts contain production-prefix examples.\n"
    "\t# Rewrite them to the custom CI prefix so the bootstrap payload is consistent.\n"
    "\tfind \"$TERMUX_PKG_SRCDIR\" -type f \\( -name '*.h' -o -name '*.in' -o -name '*.c' \\) -print0 | \\\n"
    "\t\txargs -0 -r sed -i \"s|/data/data/com.termux/files/usr|$TERMUX_PREFIX|g\"\n"
    "}\n\n"
    "termux_step_install_license() {\n"
)


def patch_text(source: str) -> str:
    if source.count(ANCHOR) != 1:
        raise SystemExit("Expected exactly one unpatched forced-build cleanup block; upstream source drift or an already-applied patch was detected.")
    if source.count(ARCHIVE_MOVE_ANCHOR) != 1:
        raise SystemExit("Expected exactly one unpatched bootstrap archive move; upstream source drift or an already-applied patch was detected.")
    if "TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH=" in source:
        raise SystemExit("The target variable already has an assignment; refusing to patch.")
    if 'bootstrap-${1}.zip" "$TERMUX_BUILT_DEBS_DIRECTORY/"' in source:
        raise SystemExit("The bootstrap archive move already targets the output directory; refusing to patch.")
    if source.count(BOOTSTRAP_SUBPACKAGE_FILTER_ANCHOR) != 1:
        raise SystemExit("Expected exactly one package-name diagnostic before bootstrap extraction; upstream source drift detected.")
    if "Skipping unrequested bootstrap subpackage" in source:
        raise SystemExit("The optional dpkg bootstrap subpackage filter is already present; refusing to patch.")
    patched = source.replace(ANCHOR, PATCH, 1).replace(ARCHIVE_MOVE_ANCHOR, ARCHIVE_MOVE_PATCH, 1)
    patched = patched.replace(BOOTSTRAP_SUBPACKAGE_FILTER_ANCHOR, BOOTSTRAP_SUBPACKAGE_FILTER_ANCHOR + BOOTSTRAP_SUBPACKAGE_FILTER_PATCH, 1)
    if patched.count('TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="${TERMUX_BUILT_PACKAGES_DIRECTORY:-}"') != 1:
        raise SystemExit("Patched per-build directory assignment validation failed.")
    if patched.count(f'!= "{EXPECTED_BUILT_PACKAGES_DIRECTORY}"') != 1:
        raise SystemExit("Patched cleanup-path guard validation failed.")
    if patched.count('if [[ -L "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" ]]') != 1:
        raise SystemExit("Patched symlink guard validation failed.")
    if patched.count('TERMUX_BUILT_DEBS_DIRECTORY/bootstrap-${1}.zip') != 1:
        raise SystemExit("Patched bootstrap archive destination validation failed.")
    if patched.count('Skipping unrequested bootstrap subpackage') != 1:
        raise SystemExit("Patched optional dpkg subpackage filter validation failed.")
    return patched


def patch_nano_source(source: str) -> str:
    patched, count = NANO_SOURCE_RE.subn(NANO_SOURCE_REPLACEMENT, source)
    if count != 1:
        raise SystemExit(f"Expected exactly one nano latest-source URL; found {count}")
    if "nano-editor.org/dist/latest/" in patched:
        raise SystemExit("Nano latest-source URL remains after patch")
    if patched.count("https://ftp.gnu.org/gnu/nano/nano-") != 1:
        raise SystemExit("Patched nano source URL validation failed")
    return patched


def patch_termux_tools_env(source: str) -> str:
    if source.count(TERMUX_TOOLS_PRE_CONFIGURE_ANCHOR) != 1:
        raise SystemExit(
            "Expected exactly one unpatched termux-tools pre-configure block; "
            "upstream source drift or an already-applied patch was detected."
        )
    if 'export TERMUX_APP_PACKAGE="$TERMUX_APP__PACKAGE_NAME"' in source:
        raise SystemExit("The termux-tools custom-prefix environment is already exported; refusing to patch.")
    patched = source.replace(TERMUX_TOOLS_PRE_CONFIGURE_ANCHOR, TERMUX_TOOLS_PRE_CONFIGURE_PATCH, 1)
    for marker in (
        'export TERMUX_APP_PACKAGE="$TERMUX_APP__PACKAGE_NAME"',
        'export TERMUX_BASE_DIR="$TERMUX__ROOTFS"',
        'export TERMUX_CACHE_DIR="$TERMUX__CACHE_DIR"',
        'export TERMUX_ANDROID_HOME="$TERMUX__HOME"',
        "export TERMUX_PREFIX",
    ):
        if patched.count(marker) != 1:
            raise SystemExit(f"Patched termux-tools environment validation failed for: {marker}")
    return patched


def patch_termux_exec_prefix(source: str) -> str:
    if source.count(TERMUX_EXEC_INSTALL_LICENSE_ANCHOR) != 1:
        raise SystemExit(
            "Expected exactly one termux-exec install-license block; "
            "upstream source drift or an already-applied patch was detected."
        )
    if "termux_step_post_get_source() {" in source:
        raise SystemExit("The termux-exec source-prefix rewrite is already present; refusing to patch.")
    patched = source.replace(TERMUX_EXEC_INSTALL_LICENSE_ANCHOR, TERMUX_EXEC_PREFIX_SOURCE_PATCH, 1)
    if patched.count("termux_step_post_get_source() {") != 1:
        raise SystemExit("Patched termux-exec source-prefix function validation failed.")
    if patched.count('s|/data/data/com.termux/files/usr|$TERMUX_PREFIX|g') != 1:
        raise SystemExit("Patched termux-exec source-prefix substitution validation failed.")
    return patched



def patch_dash_source(source: str) -> str:
    old_url = 'TERMUX_PKG_SRCURL="https://git.kernel.org/pub/scm/utils/dash/dash.git/snapshot/dash-${TERMUX_PKG_VERSION}.tar.gz"'
    old_sha = "7cf031480d46e0dd45a42a7c951e482dc850ae63106dc39821350e133d9fe73e"
    new_url = 'TERMUX_PKG_SRCURL="http://gondor.apana.org.au/~herbert/dash/files/dash-${TERMUX_PKG_VERSION}.tar.gz"'
    new_sha = "26aac476f476cef391c600cb064417d82a5465d8fc7c4fd56158c276e86538c1"
    if source.count(old_url) != 1:
        raise SystemExit("Expected exactly one pinned Dash kernel.org snapshot URL; upstream drift or an already-applied source patch was detected.")
    if source.count(f"TERMUX_PKG_SHA256={old_sha}") != 1:
        raise SystemExit("Pinned Dash snapshot SHA256 changed; refusing to switch to the official release archive.")
    patched = source.replace(old_url, new_url, 1).replace(
        f"TERMUX_PKG_SHA256={old_sha}",
        f"TERMUX_PKG_SHA256={new_sha}",
        1,
    )
    if patched.count(new_url) != 1 or patched.count(f"TERMUX_PKG_SHA256={new_sha}") != 1:
        raise SystemExit("Official Dash release URL or pinned SHA256 validation failed.")
    return patched


def patch_libmd_source(source: str) -> str:
    old = 'TERMUX_PKG_SRCURL="https://archive.hadrons.org/software/libmd/libmd-${TERMUX_PKG_VERSION}.tar.xz"'
    new = 'TERMUX_PKG_SRCURL="https://deb.debian.org/debian/pool/main/libm/libmd/libmd_${TERMUX_PKG_VERSION}.orig.tar.xz"'
    if source.count(old) != 1:
        raise SystemExit("Expected exactly one pinned libmd 1.3.0 source URL; upstream drift or an already-applied mirror patch was detected.")
    if "TERMUX_PKG_SHA256=fc0f1eb6b6766470326f2c014693809190e67dba84274a6fbae9d4912d066706" not in source:
        raise SystemExit("Pinned libmd SHA256 changed; refusing to alter source mirror.")
    patched = source.replace(old, new, 1)
    if patched.count(new) != 1 or patched.count("TERMUX_PKG_SHA256=fc0f1eb6b6766470326f2c014693809190e67dba84274a6fbae9d4912d066706") != 1:
        raise SystemExit("Mirrored libmd source URL or pinned SHA256 validation failed.")
    return patched


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--dash-source":
        path = Path(sys.argv[2])
        source = path.read_text(encoding="utf-8")
        patched = patch_dash_source(source)
        path.write_text(patched, encoding="utf-8")
        print(f"Patched Dash source to official signed release archive: {path}")
        print(f"SHA256: {hashlib.sha256(patched.encode('utf-8')).hexdigest()}")
        return

    if len(sys.argv) == 3 and sys.argv[1] == "--libmd-source":
        path = Path(sys.argv[2])
        source = path.read_text(encoding="utf-8")
        patched = patch_libmd_source(source)
        path.write_text(patched, encoding="utf-8")
        print(f"Patched libmd source mirror: {path}")
        print(f"SHA256: {hashlib.sha256(patched.encode('utf-8')).hexdigest()}")
        return

    if len(sys.argv) == 3 and sys.argv[1] == "--nano-source":
        path = Path(sys.argv[2])
        source = path.read_text(encoding="utf-8")
        patched = patch_nano_source(source)
        path.write_text(patched, encoding="utf-8")
        print(f"Patched nano source mirror: {path}")
        print(f"SHA256: {hashlib.sha256(patched.encode('utf-8')).hexdigest()}")
        return

    if len(sys.argv) == 3 and sys.argv[1] == "--termux-tools-env":
        path = Path(sys.argv[2])
        source = path.read_text(encoding="utf-8")
        patched = patch_termux_tools_env(source)
        path.write_text(patched, encoding="utf-8")
        print(f"Patched termux-tools configure environment: {path}")
        print(f"SHA256: {hashlib.sha256(patched.encode('utf-8')).hexdigest()}")
        return

    if len(sys.argv) == 3 and sys.argv[1] == "--termux-exec-prefix":
        path = Path(sys.argv[2])
        source = path.read_text(encoding="utf-8")
        patched = patch_termux_exec_prefix(source)
        path.write_text(patched, encoding="utf-8")
        print(f"Patched termux-exec source prefix handling: {path}")
        print(f"SHA256: {hashlib.sha256(patched.encode('utf-8')).hexdigest()}")
        return

    if len(sys.argv) > 2:
        raise SystemExit(
            "Usage: patch_upstream_bootstrap.py [path-to-build-bootstraps.sh] | "
            "--nano-source <nano/build.sh> | --termux-tools-env <termux-tools/build.sh> | "
            "--termux-exec-prefix <termux-exec/build.sh> | --libmd-source <libmd/build.sh> | --dash-source <dash/build.sh>"
        )
    path = Path(sys.argv[1]) if len(sys.argv) == 2 else TARGET
    source = path.read_text(encoding="utf-8")
    patched = patch_text(source)
    path.write_text(patched, encoding="utf-8")
    digest = hashlib.sha256(patched.encode("utf-8")).hexdigest()
    print(f"Patched {path}")
    print(f"SHA256: {digest}")


if __name__ == "__main__":
    main()
