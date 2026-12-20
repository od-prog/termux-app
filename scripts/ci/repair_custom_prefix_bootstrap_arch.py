#!/usr/bin/env python3
"""Repair the bootstrap second-stage architecture in generated archives."""
from __future__ import annotations

import argparse
import hashlib
import os
import zipfile
from pathlib import Path

DEFAULT_ARCH = "aarch64"
SECOND_STAGE_SUFFIX = "termux-bootstrap-second-stage.sh"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def repair_bootstrap(path: Path, arch: str = DEFAULT_ARCH) -> bool:
    if not path.is_file():
        return False
    bad = 'export TERMUX_PACKAGE_ARCH=""'
    good = f'export TERMUX_PACKAGE_ARCH="{arch}"'
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        contents = {info.filename: archive.read(info.filename) for info in infos}

    targets = [name for name in contents if name.endswith(SECOND_STAGE_SUFFIX)]
    if not targets:
        raise SystemExit(f"Bootstrap has no {SECOND_STAGE_SUFFIX}: {path}")

    changed = False
    for name in targets:
        text = contents[name].decode("utf-8")
        if good in text:
            continue
        if bad not in text:
            raise SystemExit(
                f"Bootstrap {name} does not contain the expected empty architecture assignment"
            )
        contents[name] = text.replace(bad, good, 1).encode("utf-8")
        changed = True

    if not changed:
        return False

    temporary = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(temporary, "w") as archive:
            for info in infos:
                archive.writestr(info, contents[info.filename])
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def update_sha256_file(path: Path, digest: str) -> None:
    if not path.is_file():
        return
    fields = path.read_text(encoding="utf-8").split()
    name = fields[1] if len(fields) > 1 else "output/bootstrap-aarch64.zip"
    path.write_text(f"{digest}  {name}\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bootstrap", type=Path, nargs="+")
    parser.add_argument("--arch", default=DEFAULT_ARCH)
    parser.add_argument("--sha256-file", type=Path, action="append", default=[])
    args = parser.parse_args()

    repaired = [path for path in args.bootstrap if repair_bootstrap(path, args.arch)]
    if not repaired:
        print("Bootstrap architecture is already initialized")
        return

    digest = sha256_file(repaired[0])
    for path in args.sha256_file:
        update_sha256_file(path, digest)
    for path in repaired:
        print(f"Repaired bootstrap architecture: {path}")
    print(f"SHA256: {digest}")


if __name__ == "__main__":
    main()
