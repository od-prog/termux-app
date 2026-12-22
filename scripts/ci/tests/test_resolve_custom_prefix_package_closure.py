import hashlib
import io
import json
import sys
import struct
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import resolve_custom_prefix_package_closure as resolver


PREFIX = "./data/data/com.termux.dev/files/usr"
SHEBANG_PREFIX = "/data/data/com.termux.dev/files/usr"


def _tar_bytes(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            if isinstance(data, tuple) and data[0] == "symlink":
                info = tarfile.TarInfo(name)
                info.type = tarfile.SYMTYPE
                info.linkname = data[1]
                archive.addfile(info)
                continue
            if isinstance(data, tuple) and data[0] == "hardlink":
                info = tarfile.TarInfo(name)
                info.type = tarfile.LNKTYPE
                info.linkname = data[1]
                archive.addfile(info)
                continue
            mode = 0o755
            if isinstance(data, tuple) and data[0] == "mode":
                _, data, mode = data
            payload = data.encode("utf-8") if isinstance(data, str) else data
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            info.mode = mode
            archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _ar_member(name, data):
    header = (
        f"{name:<16}"
        f"{0:<12}"
        f"{0:<6}"
        f"{0:<6}"
        f"{'100644':<8}"
        f"{len(data):<10}"
        "`\n"
    ).encode("ascii")
    assert len(header) == 60
    return header + data + (b"\n" if len(data) % 2 else b"")


def make_deb(
    directory,
    name,
    *,
    files=None,
    control_extra=None,
):
    files = files or {}
    control = {"control": f"Package: {name}\nVersion: 1.0\nArchitecture: aarch64\n"}
    control.update(control_extra or {})
    control_data = _tar_bytes(
        {f"./{key}" if not key.startswith(".") else key: value for key, value in control.items()}
    )
    data = _tar_bytes(
        {
            key if key.startswith("./") else f"{PREFIX}/{key}": value
            for key, value in files.items()
        }
    )
    archive = (
        b"!<arch>\n"
        + _ar_member("debian-binary", b"2.0\n")
        + _ar_member("control.tar.gz", control_data)
        + _ar_member("data.tar.gz", data)
    )
    path = Path(directory) / f"{name}_1.0_aarch64.deb"
    path.write_bytes(archive)
    return path


def write_audit(
    audits,
    name,
    deb,
    *,
    depends=None,
    pre_depends=None,
    provides=None,
    symlinks=None,
    scripts=None,
    version="1.0",
    architecture="aarch64",
    multi_arch="",
):
    audit = {
        "package": name,
        "deb": deb,
        "version": version,
        "architecture": architecture,
        "multi_arch": multi_arch,
        "payload_root": resolver.CUSTOM_PREFIX,
        "result": "PASS",
        "depends": depends or [],
        "pre_depends": pre_depends or [],
        "provides": provides or [],
        "symlinks": symlinks or [],
        "maintainer_scripts": scripts or [],
    }
    (Path(audits) / f"{deb}.json").write_text(json.dumps(audit), encoding="utf-8")


def make_elf_without_sections(needed_names):
    strings = b"\x00" + b"\x00".join(name.encode() for name in needed_names) + b"\x00"
    offsets = {}
    cursor = 1
    for name in needed_names:
        offsets[name] = cursor
        cursor += len(name.encode()) + 1
    dynamic_offset = 176
    dynamic_size = 16 * (len(needed_names) + 3)
    string_offset = dynamic_offset + dynamic_size
    total_size = string_offset + len(strings)
    base = 0x400000
    data = bytearray(total_size)
    data[:4] = b"\x7fELF"
    data[4:7] = bytes((2, 1, 1))
    struct.pack_into("<H", data, 16, 3)
    struct.pack_into("<H", data, 18, 183)
    struct.pack_into("<I", data, 20, 1)
    struct.pack_into("<Q", data, 32, 64)
    struct.pack_into("<H", data, 52, 64)  # e_ehsize
    struct.pack_into("<H", data, 54, 56)
    struct.pack_into("<H", data, 56, 2)
    struct.pack_into("<IIQQQQQQ", data, 64, 1, 5, 0, base, base, total_size, total_size, 0x1000)
    struct.pack_into(
        "<IIQQQQQQ",
        data,
        120,
        2,
        4,
        dynamic_offset,
        base + dynamic_offset,
        base + dynamic_offset,
        dynamic_size,
        dynamic_size,
        8,
    )
    entries = [(1, offsets[name]) for name in needed_names]
    entries.extend(((5, base + string_offset), (10, len(strings)), (0, 0)))
    for index, (tag, value) in enumerate(entries):
        struct.pack_into("<QQ", data, dynamic_offset + index * 16, tag, value)
    data[string_offset:] = strings
    return bytes(data)


class ClosureResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.debs = self.root / "debs"
        self.audits = self.root / "audits"
        self.debs.mkdir()
        self.audits.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def load(self):
        return resolver.load_package_set(self.audits)

    def test_load_package_set_accepts_multi_arch_no(self):
        path = make_deb(self.debs, "apr-static", files={"bin/apr-1-config": b"tool"})
        write_audit(self.audits, "apr-static", path.name, multi_arch="no")
        packages = self.load()
        self.assertEqual(packages["apr-static"].multi_arch, "no")

    def test_payload_paths_accepts_valid_in_prefix_hardlinks(self):
        path = make_deb(
            self.debs,
            "hardlink-provider",
            files={
                "lib/libexample.so.1.2": b"shared-library",
                "lib/libexample.so.1": ("hardlink", f"{PREFIX}/lib/libexample.so.1.2"),
            },
        )
        package = resolver.Package(
            name="hardlink-provider", deb=path.name, version="1.0", path=path
        )
        paths = resolver.payload_paths(package)
        self.assertIn(f"{resolver.CUSTOM_PREFIX}/lib/libexample.so.1", paths)
        self.assertIn("libexample.so.1", resolver.payload_library_names(package))

    def test_example_library_name_cannot_satisfy_elf_soname(self):
        path = make_deb(
            self.debs,
            "example-only",
            files={"share/examples/libmissing.so.1": b"not a loadable library"},
        )
        package = resolver.Package(
            name="example-only", deb=path.name, version="1.0", path=path
        )
        self.assertNotIn("libmissing.so.1", resolver.payload_library_names(package))
        self.assertIsNone(
            resolver.provider_for_soname(
                "libmissing.so.1", {"example-only": package}, {}
            )
        )

    def test_elf_dependencies_reads_dt_needed_from_deb_payload(self):
        elf = make_elf_without_sections(["libzstd.so.1"])
        path = make_deb(
            self.debs,
            "elf-user",
            files={"lib/libcurl.so": elf},
        )
        package = resolver.Package(
            name="elf-user",
            deb=path.name,
            version="1.0",
            path=path,
        )
        self.assertEqual(
            resolver.elf_dependencies(package),
            {"libzstd.so.1"},
        )

    def test_elf_dependency_scan_is_cached_across_fixpoint_iterations(self):
        make_deb(self.debs, "app", files={"bin/app": b"not an ELF"})
        write_audit(self.audits, "app", "app_1.0_aarch64.deb")
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        with mock.patch.object(
            resolver,
            "elf_dependencies",
            wraps=resolver.elf_dependencies,
        ) as scan:
            selected, reasons, missing, system = resolver.resolve_installation_closure(
                ["app"], [], packages
            )
        self.assertEqual(set(selected), {"app"})
        self.assertEqual(missing, [])
        self.assertEqual(scan.call_count, 1)

    def test_elf_needed_uses_program_headers_without_section_headers(self):
        elf = make_elf_without_sections(["libalpha.so", "libbeta.so.1"])
        self.assertEqual(
            resolver.elf_needed(elf),
            {"libalpha.so", "libbeta.so.1"},
        )

    def test_elf_needed_rejects_non_aarch64_machine(self):
        elf = bytearray(make_elf_without_sections(["libalpha.so"]))
        struct.pack_into("<H", elf, 18, 62)  # EM_X86_64
        with self.assertRaisesRegex(SystemExit, "AArch64"):
            resolver.elf_needed(bytes(elf))

    def test_elf_needed_rejects_dynamic_segment_without_dt_null(self):
        elf = bytearray(make_elf_without_sections(["libalpha.so"]))
        dynamic_offset = 176
        dynamic_size = 16 * (1 + 3)
        final_entry = dynamic_offset + dynamic_size - 16
        struct.pack_into("<Q", elf, final_entry, 0x6fffffff)
        with self.assertRaisesRegex(SystemExit, "DT_NULL"):
            resolver.elf_needed(bytes(elf))

    def test_elf_needed_rejects_unterminated_needed_string(self):
        elf = bytearray(make_elf_without_sections(["libalpha.so"]))
        elf[-1] = ord("x")
        with self.assertRaisesRegex(SystemExit, "NUL-terminated"):
            resolver.elf_needed(bytes(elf))

    def test_elf_dependencies_scans_real_aarch64_elf_payload(self):
        elf = make_elf_without_sections(["libzstd.so.1"])
        path = make_deb(self.debs, "elf-app", files={"bin/app": elf})
        package = resolver.Package(
            name="elf-app", deb=path.name, version="1.0", path=path
        )
        self.assertEqual(
            resolver.elf_dependencies(package), {"libzstd.so.1"}
        )

    def test_payload_provider_rejects_symlink_escaping_prefix(self):
        path = make_deb(
            self.debs,
            "escaping-link",
            files={"lib/libescape.so.1": ("symlink", "../../../../../../etc/passwd")},
        )
        package = resolver.Package(
            name="escaping-link", deb=path.name, version="1.0", path=path
        )
        self.assertNotIn("libescape.so.1", resolver.payload_names(package))

    def test_elf_dependencies_are_cached_across_closure_iterations(self):
        for name, files in [
            ("app", {"bin/app": b"app"}),
            ("provider", {"lib/libfoo.so": b"foo"}),
            ("transitive", {"lib/libbar.so": b"bar"}),
        ]:
            make_deb(self.debs, name, files=files)
            write_audit(self.audits, name, f"{name}_1.0_aarch64.deb")
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        calls = []
        dependencies = {
            "app": {"libfoo.so"},
            "provider": {"libbar.so"},
            "transitive": set(),
        }
        def fake_elf(package):
            calls.append(package.name)
            return dependencies[package.name]
        with mock.patch.object(resolver, "elf_dependencies", side_effect=fake_elf):
            selected, reasons, missing, system = resolver.resolve_installation_closure(
                ["app"], [], packages
            )
        self.assertEqual(set(selected), {"app", "provider", "transitive"})
        self.assertEqual(missing, [])
        self.assertEqual(calls.count("app"), 1)

    def test_payload_provider_rejects_dangling_symlink_target(self):
        path = make_deb(
            self.debs,
            "dangling",
            files={"lib/libmissing.so.1": ("symlink", "libmissing.so.1.0")},
        )
        package = resolver.Package(
            name="dangling",
            deb=path.name,
            version="1.0",
            path=path,
            symlinks=[{
                "path": f"{PREFIX}/lib/libmissing.so.1",
                "target": "libmissing.so.1.0",
            }],
        )
        self.assertNotIn("libmissing.so.1", resolver.payload_names(package))
        self.assertIsNone(
            resolver.provider_for_soname(
                "libmissing.so.1", {"dangling": package}, {}
            )
        )

    def test_payload_provider_accepts_symlink_to_file_in_same_package(self):
        path = make_deb(
            self.debs,
            "valid-link",
            files={
                "lib/libvalid.so.1": ("symlink", "libvalid.so.1.2"),
                "lib/libvalid.so.1.2": b"library",
            },
        )
        package = resolver.Package(
            name="valid-link",
            deb=path.name,
            version="1.0",
            path=path,
        )
        self.assertIn("libvalid.so.1", resolver.payload_names(package))
        self.assertIs(
            resolver.provider_for_soname(
                "libvalid.so.1", {"valid-link": package}, {}
            ),
            package,
        )

    def test_control_closure_tries_later_alternative_when_first_is_unsatisfiable(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "bad-provider", files={"lib/bad.so": b"bad"})
        make_deb(self.debs, "good-provider", files={"lib/good.so": b"good"})
        write_audit(
            self.audits, "app", "app_1.0_aarch64.deb",
            depends=["bad-provider | good-provider"],
        )
        write_audit(
            self.audits, "bad-provider", "bad-provider_1.0_aarch64.deb",
            depends=["missing-transitive-dependency"],
        )
        write_audit(
            self.audits, "good-provider", "good-provider_1.0_aarch64.deb",
        )
        packages = self.load()
        selected, reasons, missing = resolver.control_closure(
            ["app"], packages, {}
        )
        self.assertEqual(missing, [])
        self.assertEqual(set(selected), {"app", "good-provider"})
        self.assertNotIn("bad-provider", selected)

    def test_script_interpreter_requires_executable_payload(self):
        app_path = make_deb(
            self.debs, "script-app", files={"bin/app": b"app"},
            control_extra={
                "postinst": f"#!{SHEBANG_PREFIX}/bin/sh\nexit 0\n"
            },
        )
        make_deb(
            self.debs, "a-non-executable-shell",
            files={"bin/sh": ("mode", b"not executable", 0o644)},
        )
        make_deb(
            self.debs, "z-executable-shell",
            files={"bin/sh": ("mode", b"#!/bin/sh\n", 0o755)},
        )
        write_audit(self.audits, "script-app", app_path.name, scripts=["postinst"])
        write_audit(
            self.audits, "a-non-executable-shell",
            "a-non-executable-shell_1.0_aarch64.deb",
        )
        write_audit(
            self.audits, "z-executable-shell",
            "z-executable-shell_1.0_aarch64.deb",
        )
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        payload_path_calls = {}
        original_payload_paths = resolver.payload_paths

        def track_payload_paths(package):
            payload_path_calls[package.name] = payload_path_calls.get(package.name, 0) + 1
            return original_payload_paths(package)

        with mock.patch.object(
            resolver, "elf_dependencies", return_value=set()
        ), mock.patch.object(
            resolver, "payload_paths", side_effect=track_payload_paths
        ):
            selected, reasons, missing, _ = resolver.resolve_installation_closure(
                ["script-app"], [], packages
            )
        self.assertEqual(missing, [])
        self.assertIn("z-executable-shell", selected)
        self.assertNotIn("a-non-executable-shell", selected)
        self.assertEqual(payload_path_calls["a-non-executable-shell"], 1)
        self.assertEqual(payload_path_calls["script-app"], 2)
        self.assertEqual(payload_path_calls["z-executable-shell"], 2)

    def test_control_closure_uses_alternatives_and_virtual_providers(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "libfoo", files={"lib/libfoo.so": b"foo"})
        make_deb(self.debs, "libbar", files={"lib/libbar.so": b"bar"})
        make_deb(self.debs, "provider", files={"lib/provider.so": b"provider"})
        write_audit(self.audits, "app", "app_1.0_aarch64.deb", depends=["libfoo, virtual | libbar"])
        write_audit(self.audits, "libfoo", "libfoo_1.0_aarch64.deb")
        write_audit(self.audits, "libbar", "libbar_1.0_aarch64.deb")
        write_audit(self.audits, "provider", "provider_1.0_aarch64.deb", provides=["virtual"])

        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        selected, reasons, missing = resolver.control_closure(
            ["app"],
            packages,
            {
                "virtual": [(packages["provider"], None)],
            },
        )
        self.assertEqual(missing, [])
        self.assertEqual(set(selected), {"app", "libfoo", "provider"})
        self.assertIn("control:app", reasons["libfoo"])
        self.assertIn("control:app", reasons["provider"])

    def test_resolution_adds_undeclared_elf_and_maintainer_shell(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "libfoo", files={"lib/libfoo.so": b"foo"})
        make_deb(
            self.debs,
            "zstd",
            files={
                "lib/libzstd.so.1": ("symlink", "libzstd.so.1.6.0"),
                "lib/libzstd.so.1.6.0": b"zstd",
            },
        )
        make_deb(self.debs, "liblzma", files={"lib/liblzma.so.5": b"lzma"})
        make_deb(self.debs, "dash", files={"bin/sh": ("symlink", "dash"), "bin/dash": b"dash"})
        make_deb(
            self.debs,
            "script-user",
            files={"lib/script-user.so": b"script"},
            control_extra={"postinst": f"#!{SHEBANG_PREFIX}/bin/sh\nexit 0\n"},
        )
        write_audit(self.audits, "app", "app_1.0_aarch64.deb", depends=["libfoo, script-user"])
        write_audit(self.audits, "libfoo", "libfoo_1.0_aarch64.deb")
        write_audit(
            self.audits,
            "zstd",
            "zstd_1.0_aarch64.deb",
            depends=["liblzma"],
            symlinks=[{"path": f"{PREFIX}/lib/libzstd.so.1", "target": "libzstd.so.1.6.0"}],
        )
        write_audit(self.audits, "liblzma", "liblzma_1.0_aarch64.deb")
        write_audit(
            self.audits,
            "dash",
            "dash_1.0_aarch64.deb",
            symlinks=[{"path": f"{PREFIX}/bin/sh", "target": "dash"}],
        )
        write_audit(
            self.audits,
            "script-user",
            "script-user_1.0_aarch64.deb",
            scripts=["postinst"],
        )

        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb

        def fake_elf(package):
            return {
                "app": {"libfoo.so", "libzstd.so.1", "libc.so"},
                "libfoo": {"libc.so"},
            }.get(package.name, set())

        def fake_scripts(package):
            return {"bin/sh"} if package.name == "script-user" else set()

        with mock.patch.object(resolver, "elf_dependencies", side_effect=fake_elf), mock.patch.object(
            resolver, "maintainer_script_interpreters", side_effect=fake_scripts
        ):
            selected, reasons, missing, system = resolver.resolve_installation_closure(
                ["app"], [], packages
            )

        self.assertEqual(missing, [])
        self.assertEqual(
            set(selected),
            {"app", "libfoo", "zstd", "liblzma", "dash", "script-user"},
        )
        self.assertIn("elf:libzstd.so.1", reasons["zstd"])
        self.assertIn("script:bin/sh", reasons["dash"])
        self.assertIn("libc.so", system)

    def test_missing_runtime_library_is_reported(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        write_audit(self.audits, "app", "app_1.0_aarch64.deb")
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb

        with mock.patch.object(resolver, "elf_dependencies", return_value={"libmissing.so.1"}):
            selected, reasons, missing, system = resolver.resolve_installation_closure(
                ["app"], [], packages
            )

        self.assertIn("app", selected)
        self.assertIn("libmissing.so.1", missing)

    def test_checksum_parser_rejects_malformed_duplicate_and_unsafe_entries(self):
        sums = self.root / "SHA256SUMS"
        digest = "a" * 64
        sums.write_text(f"{digest}  output/app.deb\n", encoding="utf-8")
        self.assertEqual(resolver.read_sha256sums(sums), {"app.deb": digest})

        sums.write_text(f"{'z' * 64}  app.deb\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            resolver.read_sha256sums(sums)

        sums.write_text(
            f"{digest}  output/app.deb\n{digest}  cache/app.deb\n",
            encoding="utf-8",
        )
        with self.assertRaises(SystemExit):
            resolver.read_sha256sums(sums)

        sums.write_text(f"{digest}  ../app.deb\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            resolver.read_sha256sums(sums)

    def test_copy_selected_debs_rejects_unselected_output_archive(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        deb = self.debs / "app_1.0_aarch64.deb"
        digest = hashlib.sha256(deb.read_bytes()).hexdigest()
        sums = self.root / "SHA256SUMS"
        sums.write_text(f"{digest}  output/app_1.0_aarch64.deb\n", encoding="utf-8")
        output = self.root / "selected"
        output.mkdir()
        (output / "unexpected.deb").write_bytes(b"not selected")
        package = resolver.Package(
            name="app",
            deb=deb.name,
            version="1.0",
            path=deb,
        )
        with self.assertRaises(SystemExit):
            resolver.copy_selected_debs({"app": package}, output, sums)

    def test_load_package_set_rejects_path_traversal_archive_names(self):
        audit = {
            "package": "app",
            "deb": "../outside.deb",
            "version": "1.0",
            "architecture": "aarch64",
            "depends": [],
        }
        (self.audits / "app.json").write_text(json.dumps(audit), encoding="utf-8")
        with self.assertRaises(SystemExit):
            resolver.load_package_set(self.audits)

    def test_copy_selected_debs_verifies_checksums(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        deb = self.debs / "app_1.0_aarch64.deb"
        digest = hashlib.sha256(deb.read_bytes()).hexdigest()
        sums = self.root / "SHA256SUMS"
        sums.write_text(f"{digest}  output/app_1.0_aarch64.deb\n", encoding="utf-8")
        package = resolver.Package(
            name="app",
            deb=deb.name,
            version="1.0",
            path=deb,
        )
        output = self.root / "selected"
        records = resolver.copy_selected_debs({"app": package}, output, sums)
        self.assertEqual(records["app"]["sha256"], digest)
        self.assertEqual((output / deb.name).read_bytes(), deb.read_bytes())
        self.assertIn(f"{digest}  {deb.name}", (output / "SHA256SUMS.selected").read_text())

        sums.write_text(f"{'0' * 64}  output/app_1.0_aarch64.deb\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            resolver.copy_selected_debs({"app": package}, output, sums)

    def test_control_closure_rejects_unsatisfied_version_constraint(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "libfoo", files={"lib/libfoo.so": b"foo"})
        write_audit(
            self.audits,
            "app",
            "app_1.0_aarch64.deb",
            depends=["libfoo (>= 2.0)"],
        )
        write_audit(
            self.audits,
            "libfoo",
            "libfoo_1.0_aarch64.deb",
            version="1.0",
        )
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        with mock.patch.object(
            resolver, "version_satisfies", return_value=False
        ) as compare:
            selected, reasons, missing = resolver.control_closure(
                ["app"], packages, {}
            )
        compare.assert_any_call("1.0", ">=", "2.0")
        self.assertEqual(set(selected), {"app"})
        self.assertIn("libfoo (>= 2.0)", missing)

    def test_control_closure_checks_versioned_virtual_provides(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "provider", files={"lib/provider.so": b"provider"})
        write_audit(
            self.audits,
            "app",
            "app_1.0_aarch64.deb",
            depends=["virtual-api (>= 2.0)"],
        )
        write_audit(
            self.audits,
            "provider",
            "provider_1.0_aarch64.deb",
            provides=["virtual-api (= 1.5)"],
        )
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        virtual = {
            "virtual-api": [(packages["provider"], "1.5")],
        }
        with mock.patch.object(
            resolver, "version_satisfies", return_value=False
        ) as compare:
            selected, reasons, missing = resolver.control_closure(
                ["app"], packages, virtual
            )
        compare.assert_any_call("1.5", ">=", "2.0")
        self.assertEqual(set(selected), {"app"})
        self.assertIn("virtual-api (>= 2.0)", missing)

    def test_control_closure_accepts_architecture_all_for_explicit_qualifier(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "data-package", files={"share/data": b"data"})
        write_audit(
            self.audits,
            "app",
            "app_1.0_aarch64.deb",
            depends=["data-package:armhf"],
        )
        write_audit(
            self.audits,
            "data-package",
            "data-package_1.0_all.deb",
            architecture="all",
        )
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        selected, reasons, missing = resolver.control_closure(["app"], packages, {})
        self.assertEqual(set(selected), {"app", "data-package"})
        self.assertEqual(missing, [])

    def test_control_closure_enforces_explicit_architecture_qualifier(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "libfoo", files={"lib/libfoo.so": b"foo"})
        write_audit(
            self.audits,
            "app",
            "app_1.0_aarch64.deb",
            depends=["libfoo:armhf"],
        )
        write_audit(
            self.audits,
            "libfoo",
            "libfoo_1.0_aarch64.deb",
            architecture="aarch64",
        )
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        selected, reasons, missing = resolver.control_closure(["app"], packages, {})
        self.assertEqual(set(selected), {"app"})
        self.assertIn("libfoo:armhf", missing)

    def test_control_closure_accepts_architecture_all_for_explicit_arch(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "data-package", files={"share/data": b"data"})
        write_audit(
            self.audits, "app", "app_1.0_aarch64.deb",
            depends=["data-package:arm64"],
        )
        write_audit(
            self.audits, "data-package", "data-package_1.0_aarch64.deb",
            architecture="all",
        )
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        selected, reasons, missing = resolver.control_closure(
            ["app"], packages, {}
        )
        self.assertEqual(set(selected), {"app", "data-package"})
        self.assertEqual(missing, [])

    def test_control_closure_accepts_any_with_multi_arch_allowed(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "libfoo", files={"lib/libfoo.so": b"foo"})
        write_audit(
            self.audits,
            "app",
            "app_1.0_aarch64.deb",
            depends=["libfoo:any"],
        )
        write_audit(
            self.audits,
            "libfoo",
            "libfoo_1.0_aarch64.deb",
            multi_arch="allowed",
        )
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        selected, reasons, missing = resolver.control_closure(["app"], packages, {})
        self.assertEqual(set(selected), {"app", "libfoo"})
        self.assertEqual(missing, [])

    def test_control_closure_requires_multi_arch_allowed_for_any(self):
        make_deb(self.debs, "app", files={"bin/app": b"app"})
        make_deb(self.debs, "libfoo", files={"lib/libfoo.so": b"foo"})
        write_audit(
            self.audits,
            "app",
            "app_1.0_aarch64.deb",
            depends=["libfoo:any"],
        )
        write_audit(
            self.audits,
            "libfoo",
            "libfoo_1.0_aarch64.deb",
            multi_arch="",
        )
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        selected, reasons, missing = resolver.control_closure(["app"], packages, {})
        self.assertEqual(set(selected), {"app"})
        self.assertIn("libfoo:any", missing)

    def test_config_maintainer_script_interpreter_is_included(self):
        path = make_deb(
            self.debs,
            "config-user",
            files={"bin/config-user": b"binary"},
            control_extra={"config": f"#!{SHEBANG_PREFIX}/bin/sh\nexit 0\n"},
        )
        package = resolver.Package(
            name="config-user",
            deb=path.name,
            version="1.0",
            path=path,
        )
        self.assertEqual(resolver.maintainer_script_interpreters(package), {"bin/sh"})

    def test_script_interpreter_requires_exact_payload_path(self):
        script_path = make_deb(
            self.debs,
            "script-user",
            files={"bin/script-user": b"binary"},
            control_extra={"postinst": f"#!{SHEBANG_PREFIX}/bin/sh\nexit 0\n"},
        )
        make_deb(self.debs, "wrong-shell", files={"libexec/sh": b"not the requested interpreter"})
        write_audit(self.audits, "script-user", script_path.name, scripts=["postinst"])
        write_audit(self.audits, "wrong-shell", "wrong-shell_1.0_aarch64.deb")
        packages = self.load()
        for package in packages.values():
            package.path = self.debs / package.deb
        with mock.patch.object(resolver, "elf_dependencies", return_value=set()):
            selected, reasons, missing, system = resolver.resolve_installation_closure(
                ["script-user"], [], packages
            )
        self.assertEqual(set(selected), {"script-user"})
        self.assertIn(f"{resolver.CUSTOM_PREFIX}/bin/sh", missing)

    def test_maintainer_script_shebang_is_read_from_control_archive(self):
        path = make_deb(
            self.debs,
            "script-user",
            files={"bin/script-user": b"binary"},
            control_extra={"postinst": f"#!{SHEBANG_PREFIX}/bin/sh\nexit 0\n"},
        )
        package = resolver.Package(
            name="script-user",
            deb=path.name,
            version="1.0",
            path=path,
        )
        self.assertEqual(resolver.maintainer_script_interpreters(package), {"bin/sh"})


if __name__ == "__main__":
    unittest.main()
