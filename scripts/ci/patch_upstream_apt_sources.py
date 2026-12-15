#!/usr/bin/env python3
"""Point the pinned upstream apt/keyring/bootstrap sources at the custom repo.

These edits are deliberately narrow and refuse to run if the upstream text they
target has changed, so a future upstream update cannot silently revert the
custom-prefix trust root.
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

DEFAULT_REPOSITORY_URL = "https://od-prog.github.io/termux-app/apt"
REPOSITORY_URL_RE = re.compile(
    r"^https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?"
    r"(?:/[A-Za-z0-9._~-]+)*$"
)
APT_SOURCES_BLOCK = """\
\t{
\t\techo "# The main termux repository, with cloudflare cache"
\t\techo "deb https://packages-cf.termux.dev/apt/termux-main/ stable main"
\t\techo "# The main termux repository, without cloudflare cache"
\t\techo "# deb https://packages.termux.dev/apt/termux-main/ stable main"
\t} > $TERMUX_PREFIX/etc/apt/sources.list
"""
CUSTOM_MARKER = "The custom com.termux.dev repository"
KEYRING_ANCHOR = "\t# Create symlinks under all GPG_DIRs to key files under GPG_SHARE_DIR\n"
PROPERTIES_ANCHOR = '. "${TERMUX_SCRIPTDIR}"/scripts/properties.sh\n'
PACKAGE_MANAGER_LINE = 'export TERMUX_PACKAGE_MANAGER="${TERMUX_PACKAGE_MANAGER:-apt}"\n'


def replace_once(source: str, old: str, new: str, *, description: str) -> str:
    count = source.count(old)
    if count != 1:
        raise SystemExit(
            f"Expected exactly one {description} anchor, found {count}. "
            "The pinned upstream text has changed; update the patch deliberately."
        )
    return source.replace(old, new)


def validate_repository_url(repo_url: str) -> str:
    normalized = repo_url.rstrip("/")
    if not REPOSITORY_URL_RE.fullmatch(normalized):
        raise SystemExit(
            f"Repository URL must be a plain HTTPS URL without spaces, quotes, or "
            f"shell metacharacters: {repo_url!r}"
        )
    return normalized


def patch_apt_sources(source: str, repo_url: str) -> str:
    expected_line = (
        "\t\techo \"deb [signed-by=$TERMUX_PREFIX/etc/apt/trusted.gpg.d/"
        f"custom-prefix-archive.gpg] {repo_url} stable main\"\n"
    )
    if CUSTOM_MARKER in source:
        if expected_line not in source:
            raise SystemExit(
                "Custom apt sources marker is present but the expected signed "
                "sources.list line is missing; refusing to treat the file as patched."
            )
        if APT_SOURCES_BLOCK in source:
            raise SystemExit(
                "Custom apt sources marker and the official sources block are both "
                "present; refusing to guess which repository should be active."
            )
        return source
    replacement = (
        "\t{\n"
        f'\t\techo "# {CUSTOM_MARKER}"\n'
        + expected_line
        + "\t} > $TERMUX_PREFIX/etc/apt/sources.list\n"
    )
    return replace_once(source, APT_SOURCES_BLOCK, replacement, description="apt sources.list")


def patch_keyring_install(source: str) -> str:
    install_line = (
        '\tinstall -Dm600 "$TERMUX_PKG_BUILDER_DIR/custom-prefix-archive.gpg" '
        '"$GPG_SHARE_DIR"\n'
    )
    if "custom-prefix-archive.gpg" in source:
        if install_line not in source:
            raise SystemExit(
                "Custom keyring filename is present without the expected install "
                "command; refusing to treat termux-keyring as patched."
            )
        return source
    insert = "\t# Key for the custom-prefix apt repository.\n" + install_line + "\n"
    return replace_once(source, KEYRING_ANCHOR, insert + KEYRING_ANCHOR, description="keyring")


def patch_package_manager(source: str) -> str:
    if "TERMUX_PACKAGE_MANAGER" in source:
        if PACKAGE_MANAGER_LINE not in source:
            raise SystemExit(
                "TERMUX_PACKAGE_MANAGER is already referenced with unexpected text; "
                "refusing to overwrite the pinned bootstrap script."
            )
        return source
    return replace_once(
        source,
        PROPERTIES_ANCHOR,
        PROPERTIES_ANCHOR + PACKAGE_MANAGER_LINE,
        description="bootstrap package manager",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--termux-packages", type=Path, required=True)
    parser.add_argument("--repo-url", default=DEFAULT_REPOSITORY_URL)
    parser.add_argument("--keyring", type=Path, required=True)
    args = parser.parse_args()

    packages = args.termux_packages
    apt_build = packages / "packages" / "apt" / "build.sh"
    keyring_build = packages / "packages" / "termux-keyring" / "build.sh"
    bootstrap = packages / "scripts" / "build-bootstraps.sh"
    for path in (apt_build, keyring_build, bootstrap, args.keyring):
        if not path.is_file():
            raise SystemExit(f"Required file is missing: {path}")

    repo_url = validate_repository_url(args.repo_url)
    apt_source = patch_apt_sources(apt_build.read_text(encoding="utf-8"), repo_url)
    keyring_source = patch_keyring_install(keyring_build.read_text(encoding="utf-8"))
    bootstrap_source = patch_package_manager(bootstrap.read_text(encoding="utf-8"))

    apt_build.write_text(apt_source, encoding="utf-8")
    keyring_build.write_text(keyring_source, encoding="utf-8")
    bootstrap.write_text(bootstrap_source, encoding="utf-8")
    destination = keyring_build.parent / "custom-prefix-archive.gpg"
    shutil.copyfile(args.keyring, destination)
    print(f"Patched {apt_build} for {repo_url}")
    print(f"Installed custom keyring as {destination}")
    print(f"Patched {bootstrap} to default TERMUX_PACKAGE_MANAGER=apt")


if __name__ == "__main__":
    main()
