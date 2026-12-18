import io
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from custom_prefix_runtime_dependencies import (
    _parse_elf_stream,
    compute_overrides,
)


def build_elf(needed, soname=None):
    strtab = bytearray(b"\0")
    offsets = {}

    def add_string(value):
        if value not in offsets:
            offsets[value] = len(strtab)
            strtab.extend(value.encode("utf-8") + b"\0")

    for value in ([soname] if soname else []) + list(needed):
        add_string(value)
    entries = [(1, offsets[value]) for value in needed]
    if soname:
        entries.append((14, offsets[soname]))
    entries.append((10, len(strtab)))
    entries.append((5, 0))
    entries.append((0, 0))
    dynamic_offset = 64 + 2 * 56
    dynamic_size = len(entries) * 16
    strtab_offset = dynamic_offset + dynamic_size
    entries[-2] = (5, strtab_offset)
    dynamic = b"".join(struct.pack("<qQ", tag, value) for tag, value in entries)
    total_size = strtab_offset + len(strtab)
    ident = b"\x7fELF\x02\x01\x01" + b"\0" * 9
    header = ident + struct.pack(
        "<HHIQQQIHHHHHH", 3, 183, 1, 0, 64, 0, 0, 64, 56, 2, 0, 0, 0
    )
    load = struct.pack("<IIQQQQQQ", 1, 0, 0, 0, 0, total_size, total_size, 0x1000)
    dynamic_header = struct.pack(
        "<IIQQQQQQ", 2, 0, dynamic_offset, 0, 0, dynamic_size, dynamic_size, 8
    )
    return header + load + dynamic_header + dynamic + bytes(strtab)


def package(name, depends=(), provides=()):
    return {
        "name": name,
        "pre_depends": [],
        "depends": [
            [(alternative, None, None, None)] for alternative in depends
        ],
        "provides": [(provided, None) for provided in provides],
    }


class ElfDynamicTests(unittest.TestCase):
    def test_reads_needed_and_soname(self):
        data = build_elf(["libfoo.so", "libc.so"], soname="libapp.so")
        soname, needed = _parse_elf_stream(io.BytesIO(data))
        self.assertEqual(soname, "libapp.so")
        self.assertEqual(needed, ["libc.so", "libfoo.so"])

    def test_ignores_non_elf_and_truncated_payloads(self):
        self.assertEqual(_parse_elf_stream(io.BytesIO(b"not an elf")), (None, []))
        self.assertEqual(
            _parse_elf_stream(io.BytesIO(build_elf(["libfoo.so"])[:80])),
            (None, []),
        )


class OverrideComputationTests(unittest.TestCase):
    def test_adds_missing_dependency_for_needed_library(self):
        packages = {
            "cmake": package("cmake"),
            "libandroid-execinfo": package("libandroid-execinfo"),
        }
        provided = {
            "cmake": set(),
            "libandroid-execinfo": {"libandroid-execinfo.so"},
        }
        needed = {
            "cmake": {"libandroid-execinfo.so": {"bin/cmake"}},
            "libandroid-execinfo": {},
        }
        self.assertEqual(
            compute_overrides(packages, provided, needed),
            [
                {
                    "package": "cmake",
                    "dependency": "libandroid-execinfo",
                    "sonames": ["libandroid-execinfo.so"],
                    "referenced_by": ["bin/cmake"],
                }
            ],
        )

    def test_accepts_transitively_declared_provider(self):
        packages = {
            "app": package("app", depends=["middle"]),
            "middle": package("middle", depends=["provider"]),
            "provider": package("provider"),
        }
        provided = {"app": set(), "middle": set(), "provider": {"libfoo.so"}}
        needed = {
            "app": {"libfoo.so": {"bin/app"}},
            "middle": {},
            "provider": {},
        }
        self.assertEqual(compute_overrides(packages, provided, needed), [])

    def test_accepts_virtual_transitive_provider(self):
        packages = {
            "app": package("app", depends=["middle"]),
            "middle": package("middle", depends=["virt"]),
            "provider": package("provider", provides=["virt"]),
        }
        provided = {"app": set(), "middle": set(), "provider": {"libfoo.so"}}
        needed = {
            "app": {"libfoo.so": {"bin/app"}},
            "middle": {},
            "provider": {},
        }
        self.assertEqual(compute_overrides(packages, provided, needed), [])

    def test_ignores_system_sonames_without_repository_provider(self):
        packages = {"app": package("app")}
        provided = {"app": set()}
        needed = {"app": {"libc.so": {"bin/app"}}}
        self.assertEqual(compute_overrides(packages, provided, needed), [])

    def test_ignores_same_package_and_groups_sonames(self):
        packages = {
            "app": package("app"),
            "libfoo": package("libfoo"),
            "libbar": package("libbar"),
        }
        provided = {
            "app": {"libself.so"},
            "libfoo": {"libfoo.so", "libfoo-extra.so"},
            "libbar": {"libbar.so"},
        }
        needed = {
            "app": {
                "libself.so": {"bin/app"},
                "libfoo.so": {"bin/app"},
                "libfoo-extra.so": {"bin/app", "lib/libapp.so"},
            },
            "libfoo": {},
            "libbar": {},
        }
        self.assertEqual(
            compute_overrides(packages, provided, needed),
            [
                {
                    "package": "app",
                    "dependency": "libfoo",
                    "sonames": ["libfoo-extra.so", "libfoo.so"],
                    "referenced_by": ["bin/app", "lib/libapp.so"],
                }
            ],
        )

    def test_uses_sorted_alternative_providers(self):
        packages = {
            "app": package("app"),
            "zeta": package("zeta"),
            "alpha": package("alpha"),
        }
        provided = {
            "app": set(),
            "zeta": {"libfoo.so"},
            "alpha": {"libfoo.so"},
        }
        needed = {"app": {"libfoo.so": {"bin/app"}}, "zeta": {}, "alpha": {}}
        overrides = compute_overrides(packages, provided, needed)
        self.assertEqual(overrides[0]["dependency"], "alpha | zeta")


if __name__ == "__main__":
    unittest.main()
