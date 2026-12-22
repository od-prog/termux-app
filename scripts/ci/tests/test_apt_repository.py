import gzip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apt_repository
from apt_repository import (
    add_runtime_dependencies,
    build_release,
    parse_packages_index,
    parse_release,
    pool_filename,
    render_packages_index,
    verify_checksums,
    verify_dependency_closure,
    verify_repository,
)


def _entry(name="coreutils", version="9.5-1", arch="aarch64", filename=None):
    return {
        "package": name,
        "version": version,
        "architecture": arch,
        "control": f"Package: {name}\nVersion: {version}\nArchitecture: {arch}\nDescription: test",
        "filename": filename or f"pool/main/{name}/{name}_{version}_{arch}.deb",
        "size": 4,
        "sha256": "0" * 64,
    }


class PackageIndexTests(unittest.TestCase):
    def test_renders_sorted_deterministic_stanzas(self):
        index = render_packages_index([
            _entry("zlib", "1.0"),
            _entry("coreutils", "9.5-1"),
        ])
        self.assertLess(index.index("Package: coreutils"), index.index("Package: zlib"))
        self.assertIn("Filename: pool/main/coreutils/coreutils_9.5-1_aarch64.deb", index)
        self.assertIn("Size: 4", index)
        self.assertIn("SHA256: " + "0" * 64, index)
        self.assertTrue(index.endswith("\n"))
        self.assertEqual(parse_packages_index(index.encode())[0]["Package"], "coreutils")

    def test_rejects_duplicate_index_entries(self):
        with self.assertRaisesRegex(SystemExit, "Duplicate package index entry"):
            render_packages_index([_entry(), _entry()])

    def test_rejects_multiple_versions_of_the_same_package(self):
        with self.assertRaisesRegex(SystemExit, "Duplicate package index entry"):
            render_packages_index([_entry(version="1.0"), _entry(version="2.0")])

    def test_rejects_control_that_already_has_pool_fields(self):
        entry = _entry()
        entry["control"] += "\nFilename: elsewhere.deb"
        with self.assertRaisesRegex(SystemExit, "already contains field Filename"):
            render_packages_index([entry])

    def test_normalizes_epoch_separator_in_pool_filenames(self):
        self.assertEqual(
            pool_filename("openssl_1%3A3.5.0-1_aarch64.deb"),
            "openssl_1_3.5.0-1_aarch64.deb",
        )
        with self.assertRaisesRegex(SystemExit, "Unsafe archive filename"):
            pool_filename("../escape.deb")


class RuntimeDependencyMetadataTests(unittest.TestCase):
    def test_appends_to_existing_depends(self):
        control = (
            "Package: cmake\nVersion: 4.5.1\nArchitecture: aarch64\n"
            "Depends: libarchive, zlib\nDescription: test\n"
        )
        result = add_runtime_dependencies(control, ["libandroid-execinfo"])
        self.assertIn(
            "Depends: libarchive, zlib, libandroid-execinfo\n", result
        )
        self.assertEqual(result.count("Depends:"), 1)
        self.assertTrue(result.endswith("Description: test\n"))

    def test_joins_multiline_depends(self):
        control = (
            "Package: cmake\nVersion: 4.5.1\nArchitecture: aarch64\n"
            "Depends: libarchive,\n zlib\nDescription: test\n"
        )
        result = add_runtime_dependencies(control, ["libandroid-execinfo"])
        self.assertIn(
            "Depends: libarchive, zlib, libandroid-execinfo\n", result
        )

    def test_inserts_depends_before_description(self):
        control = (
            "Package: cmake\nVersion: 4.5.1\nArchitecture: aarch64\n"
            "Description: test\n long description\n"
        )
        result = add_runtime_dependencies(control, ["libandroid-execinfo"])
        self.assertLess(
            result.index("Depends: libandroid-execinfo"),
            result.index("Description: test"),
        )

    def test_appends_depends_when_description_is_absent(self):
        control = "Package: cmake\nVersion: 4.5.1\nArchitecture: aarch64\n"
        result = add_runtime_dependencies(control, ["libandroid-execinfo"])
        self.assertTrue(result.endswith("Depends: libandroid-execinfo\n"))


class ReleaseTests(unittest.TestCase):
    def test_release_round_trip_and_required_fields(self):
        indexes = {
            "main/binary-aarch64/Packages": b"Package: coreutils\n",
            "main/binary-aarch64/Packages.gz": gzip.compress(b"Package: coreutils\n", mtime=0),
        }
        release = build_release(
            indexes,
            origin="Termux Custom Prefix",
            label="Custom",
            suite="stable",
            component="main",
            architecture="aarch64",
            description="test",
            date="Mon, 14 Dec 2026 12:00:00 GMT",
        )
        fields, checksums = parse_release(release)
        self.assertEqual(fields["Suite"], "stable")
        self.assertEqual(fields["Acquire-By-Hash"], "yes")
        self.assertEqual(set(checksums), set(indexes))
        digest, size = checksums["main/binary-aarch64/Packages"]
        self.assertEqual(digest, apt_repository.sha256_bytes(indexes["main/binary-aarch64/Packages"]))
        self.assertEqual(size, len(indexes["main/binary-aarch64/Packages"]))

    def test_release_rejects_missing_required_field(self):
        with self.assertRaisesRegex(SystemExit, "missing Origin"):
            parse_release(
                b"Suite: stable\nCodename: stable\nArchitectures: aarch64\n"
                b"Components: main\nDate: now\nSHA256:\n " + b"0" * 64 + b" 1 x\n"
            )


class ChecksumTests(unittest.TestCase):
    def test_detects_missing_size_and_digest_mismatches(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a").write_bytes(b"good")
            (root / "b").write_bytes(b"tampered")
            (root / "c").write_bytes(b"x")
            errors = verify_checksums(root, {
                "a": (apt_repository.sha256_bytes(b"good"), 4),
                "b": (apt_repository.sha256_bytes(b"expected"), 8),
                "c": (apt_repository.sha256_bytes(b"x"), 99),
                "d": (apt_repository.sha256_bytes(b"missing"), 1),
            })
            joined = "\n".join(errors)
            self.assertIn("SHA256 mismatch for b", joined)
            self.assertIn("size mismatch for c", joined)
            self.assertIn("missing file: d", joined)
            self.assertNotIn("for a", joined)


class DependencyClosureTests(unittest.TestCase):
    def test_accepts_satisfied_dependency(self):
        stanzas = [
            {"Package": "git", "Version": "2.0", "Architecture": "aarch64", "Depends": "libc6 (>= 1.0)"},
            {"Package": "libc6", "Version": "1.0", "Architecture": "aarch64"},
        ]
        import validate_custom_prefix_package_set as package_set
        with mock.patch.object(package_set, "version_satisfies", return_value=True):
            self.assertEqual(verify_dependency_closure(stanzas), [])

    def test_flags_unsatisfied_dependency_version(self):
        stanzas = [
            {"Package": "git", "Version": "2.0", "Architecture": "aarch64", "Depends": "libc6 (>= 2.0)"},
            {"Package": "libc6", "Version": "1.0", "Architecture": "aarch64"},
        ]
        import validate_custom_prefix_package_set as package_set
        with mock.patch.object(package_set, "version_satisfies", return_value=False):
            errors = verify_dependency_closure(stanzas)
        self.assertEqual(len(errors), 1)
        self.assertIn("Unresolved dependency for git", errors[0])

    def test_reports_dependency_without_provider(self):
        stanzas = [{"Package": "git", "Version": "2.0", "Architecture": "aarch64", "Depends": "missing"}]
        errors = verify_dependency_closure(stanzas)
        self.assertEqual(len(errors), 1)
        self.assertIn("Unresolved dependency for git", errors[0])

    def test_virtual_provider_satisfies_dependency(self):
        stanzas = [
            {"Package": "git", "Version": "2.0", "Architecture": "aarch64", "Depends": "awk"},
            {"Package": "gawk", "Version": "5.0", "Architecture": "aarch64", "Provides": "awk"},
        ]
        self.assertEqual(verify_dependency_closure(stanzas), [])

    def test_reports_malformed_depends_metadata(self):
        stanzas = [
            {"Package": "git", "Version": "2.0", "Architecture": "aarch64", "Depends": "libc6 (>= 1.0"},
            {"Package": "libc6", "Version": "1.0", "Architecture": "aarch64"},
        ]
        errors = verify_dependency_closure(stanzas)
        self.assertEqual(len(errors), 1)
        self.assertIn("Invalid dependency metadata for git (Depends)", errors[0])
        self.assertIn("Unparseable dependency alternative", errors[0])

    def test_reports_malformed_versioned_provides_metadata(self):
        stanzas = [
            {"Package": "gawk", "Version": "5.0", "Architecture": "aarch64", "Provides": "awk (>> 4.0)"},
        ]
        errors = verify_dependency_closure(stanzas)
        self.assertEqual(len(errors), 1)
        self.assertIn("Invalid dependency metadata for gawk (Provides)", errors[0])
        self.assertIn("Unsupported Provides version operator", errors[0])

    def test_reports_missing_dpkg_for_versioned_dependency(self):
        stanzas = [
            {"Package": "git", "Version": "2.0", "Architecture": "aarch64", "Depends": "libc6 (>= 1.0)"},
            {"Package": "libc6", "Version": "1.0", "Architecture": "aarch64"},
        ]
        with mock.patch(
            "validate_custom_prefix_package_set.subprocess.run",
            side_effect=FileNotFoundError(2, "The system cannot find the file specified"),
        ):
            errors = verify_dependency_closure(stanzas)
        self.assertEqual(len(errors), 1)
        self.assertIn("Unable to validate dependency for git", errors[0])
        self.assertIn("dpkg", errors[0])
        self.assertIn("unavailable", errors[0])

    def test_checks_versioned_dependency_with_dpkg_double(self):
        import validate_custom_prefix_package_set as package_set

        stanzas = [
            {"Package": "git", "Version": "2.0", "Architecture": "aarch64", "Depends": "libc6 (>= 1.0)"},
            {"Package": "libc6", "Version": "1.0", "Architecture": "aarch64"},
        ]
        with mock.patch(
            "validate_custom_prefix_package_set.subprocess.run",
            return_value=mock.Mock(returncode=0),
        ) as run:
            self.assertEqual(verify_dependency_closure(stanzas), [])
        run.assert_called_once_with(
            ["dpkg", "--compare-versions", "1.0", ">=", "1.0"],
            check=False,
            stdout=package_set.subprocess.DEVNULL,
            stderr=package_set.subprocess.DEVNULL,
        )


def _write_repository(root, stanzas):
    dists = root / "dists" / "stable"
    binary = dists / "main" / "binary-aarch64"
    binary.mkdir(parents=True)
    text = ""
    archives = []
    for original in stanzas:
        stanza = dict(original)
        archive = root / stanza["Filename"]
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(b"payload-" + stanza["Package"].encode())
        stanza["Size"] = str(archive.stat().st_size)
        stanza["SHA256"] = apt_repository.sha256_file(archive)
        text += "\n".join(f"{key}: {value}" for key, value in stanza.items()) + "\n\n"
        archives.append({
            "archive": archive.name,
            "package": stanza["Package"],
            "version": stanza["Version"],
            "architecture": stanza["Architecture"],
            "pool_path": stanza["Filename"],
            "size": archive.stat().st_size,
            "sha256": stanza["SHA256"],
        })
    data = text.encode()
    packages_gz = gzip.compress(data, mtime=0)
    (binary / "Packages").write_bytes(data)
    (binary / "Packages.gz").write_bytes(packages_gz)
    for relative, payload in (
        ("main/binary-aarch64/Packages", data),
        ("main/binary-aarch64/Packages.gz", packages_gz),
    ):
        by_hash = dists / relative
        by_hash = by_hash.parent / "by-hash" / "SHA256" / apt_repository.sha256_bytes(payload)
        by_hash.parent.mkdir(parents=True, exist_ok=True)
        by_hash.write_bytes(payload)
    indexes = [
        "main/binary-aarch64/Packages",
        "main/binary-aarch64/Packages.gz",
    ]
    release = build_release(
        {
            "main/binary-aarch64/Packages": data,
            "main/binary-aarch64/Packages.gz": packages_gz,
        },
        origin="Termux Custom Prefix",
        label="Custom",
        suite="stable",
        component="main",
        architecture="aarch64",
        description="test",
        date="Mon, 14 Dec 2026 12:00:00 GMT",
    )
    (dists / "Release").write_bytes(release)
    manifest = {
        "schema": 1,
        "repository_url": "https://example.invalid/apt",
        "suite": "stable",
        "component": "main",
        "architecture": "aarch64",
        "prefix": apt_repository.CUSTOM_PREFIX,
        "source_ref": "refs/heads/test",
        "builder_digest": "builder",
        "workflow_hash": "workflow",
        "commit": "0" * 40,
        "run_id": "1",
        "run_attempt": "1",
        "generated_at": "Mon, 14 Dec 2026 12:00:00 GMT",
        "package_count": len(archives),
        "runtime_dependency_override_count": 0,
        "runtime_dependency_overrides": [],
        "runtime_dependency_repairs": None,
        "archives": archives,
        "indexes": indexes,
    }
    (root / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


def _load_manifest(root):
    return json.loads((root / "manifest.json").read_text(encoding="utf-8"))


def _save_manifest(root, manifest):
    (root / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


def _rewrite_packages(root, stanzas):
    binary = root / "dists" / "stable" / "main" / "binary-aarch64"
    text = ""
    for stanza in stanzas:
        text += "\n".join(f"{key}: {value}" for key, value in stanza.items()) + "\n\n"
    data = text.encode()
    packages_gz = gzip.compress(data, mtime=0)
    (binary / "Packages").write_bytes(data)
    (binary / "Packages.gz").write_bytes(packages_gz)
    for relative, payload in (
        ("main/binary-aarch64/Packages", data),
        ("main/binary-aarch64/Packages.gz", packages_gz),
    ):
        by_hash = binary / "by-hash" / "SHA256" / apt_repository.sha256_bytes(payload)
        by_hash.parent.mkdir(parents=True, exist_ok=True)
        by_hash.write_bytes(payload)
    release = build_release(
        {
            "main/binary-aarch64/Packages": data,
            "main/binary-aarch64/Packages.gz": packages_gz,
        },
        origin="Termux Custom Prefix",
        label="Custom",
        suite="stable",
        component="main",
        architecture="aarch64",
        description="test",
        date="Mon, 14 Dec 2026 12:00:00 GMT",
    )
    (root / "dists" / "stable" / "Release").write_bytes(release)


class RepositoryVerificationTests(unittest.TestCase):
    def _stanzas(self):
        return [
            {"Package": "coreutils", "Version": "9.5-1", "Architecture": "aarch64",
             "Filename": "pool/main/coreutils/coreutils_9.5-1_aarch64.deb"},
            {"Package": "libc6", "Version": "2.0", "Architecture": "aarch64",
             "Filename": "pool/main/libc6/libc6_2.0_aarch64.deb"},
            {"Package": "coreutils-doc", "Version": "9.5-1", "Architecture": "all",
             "Filename": "pool/main/coreutils/coreutils-doc_9.5-1_all.deb"},
        ]

    def test_valid_repository_passes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            self.assertEqual(verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            ), [])

    def test_rejects_packages_gz_that_differs_from_packages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            (root / "dists/stable/main/binary-aarch64/Packages.gz").write_bytes(
                gzip.compress(b"Package: other\n", mtime=0)
            )
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("does not decompress to the exact Packages index" in error for error in errors))

    def test_rejects_invalid_packages_gz(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            (root / "dists/stable/main/binary-aarch64/Packages.gz").write_bytes(b"not gzip")
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("Invalid Packages.gz index" in error for error in errors))

    def test_rejects_missing_by_hash_index(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            packages = root / "dists/stable/main/binary-aarch64/Packages"
            digest = apt_repository.sha256_file(packages)
            (packages.parent / "by-hash" / "SHA256" / digest).unlink()
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("by-hash index:" in error for error in errors))

    def test_rejects_wrong_by_hash_content(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            packages = root / "dists/stable/main/binary-aarch64/Packages"
            digest = apt_repository.sha256_file(packages)
            (packages.parent / "by-hash" / "SHA256" / digest).write_bytes(b"wrong")
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("by-hash content mismatch" in error for error in errors))

    def test_rejects_missing_packages_gz(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            (root / "dists/stable/main/binary-aarch64/Packages.gz").unlink()
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("Packages.gz index:" in error for error in errors))

    def test_rejects_unexpected_by_hash_entry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            directory = root / "dists/stable/main/binary-aarch64/by-hash/SHA256"
            (directory / ("f" * 64)).write_bytes(b"unexpected")
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("Unexpected by-hash entry" in error for error in errors))

    def test_rejects_missing_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            (root / "manifest.json").unlink()
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("Missing repository manifest" in error for error in errors))

    def test_rejects_invalid_manifest_json(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            (root / "manifest.json").write_text("{", encoding="utf-8")
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("Invalid repository manifest JSON" in error for error in errors))

    def test_rejects_unsupported_manifest_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            manifest = _load_manifest(root)
            manifest["schema"] = 2
            _save_manifest(root, manifest)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("Unsupported repository manifest schema" in error for error in errors))

    def test_rejects_manifest_package_count_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            manifest = _load_manifest(root)
            manifest["package_count"] += 1
            _save_manifest(root, manifest)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("package_count" in error for error in errors))

    def test_rejects_manifest_archive_not_in_packages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            extra = root / "pool/main/coreutils/extra_1.0_aarch64.deb"
            extra.write_bytes(b"extra")
            manifest = _load_manifest(root)
            manifest["archives"].append({
                "archive": extra.name,
                "package": "extra",
                "version": "1.0",
                "architecture": "aarch64",
                "pool_path": "pool/main/coreutils/extra_1.0_aarch64.deb",
                "size": extra.stat().st_size,
                "sha256": apt_repository.sha256_file(extra),
            })
            manifest["package_count"] += 1
            _save_manifest(root, manifest)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("not in Packages" in error for error in errors))

    def test_rejects_packages_archive_missing_from_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            manifest = _load_manifest(root)
            manifest["archives"].pop()
            manifest["package_count"] -= 1
            _save_manifest(root, manifest)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("missing from repository manifest" in error for error in errors))

    def test_rejects_duplicate_manifest_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            manifest = _load_manifest(root)
            manifest["archives"].append(dict(manifest["archives"][0]))
            manifest["package_count"] += 1
            _save_manifest(root, manifest)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("duplicate archive name" in error for error in errors))

    def test_rejects_manifest_field_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            manifest = _load_manifest(root)
            manifest["archives"][0]["sha256"] = "1" * 64
            _save_manifest(root, manifest)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("manifest SHA256 mismatch" in error for error in errors))

    def test_rejects_manifest_indexes_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            manifest = _load_manifest(root)
            manifest["indexes"] = manifest["indexes"][:1]
            _save_manifest(root, manifest)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("manifest indexes" in error for error in errors))

    def test_rejects_unsafe_manifest_pool_paths(self):
        cases = (
            ("/tmp/escape.deb", "absolute"),
            ("pool/main/../escape.deb", "unsafe component"),
            ("pool\\main\\escape.deb", "backslash"),
        )
        for pool_path, expected in cases:
            with self.subTest(pool_path=pool_path), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                _write_repository(root, self._stanzas())
                manifest = _load_manifest(root)
                manifest["archives"][0]["pool_path"] = pool_path
                _save_manifest(root, manifest)
                errors = verify_repository(
                    root, suite="stable", component="main", architecture="aarch64",
                    require_signature=False, keyring=None,
                )
                self.assertTrue(any(expected in error for error in errors))

    def test_rejects_absolute_packages_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            stanzas = parse_packages_index(
                (root / "dists/stable/main/binary-aarch64/Packages").read_bytes()
            )
            stanzas[0]["Filename"] = "/tmp/escape.deb"
            _rewrite_packages(root, stanzas)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("absolute" in error for error in errors))

    def test_rejects_traversal_packages_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            stanzas = parse_packages_index(
                (root / "dists/stable/main/binary-aarch64/Packages").read_bytes()
            )
            stanzas[0]["Filename"] = "pool/main/../escape.deb"
            _rewrite_packages(root, stanzas)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("unsafe component" in error for error in errors))

    def test_rejects_backslash_packages_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            stanzas = parse_packages_index(
                (root / "dists/stable/main/binary-aarch64/Packages").read_bytes()
            )
            stanzas[0]["Filename"] = "pool\\main\\coreutils\\coreutils.deb"
            _rewrite_packages(root, stanzas)
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("backslash" in error for error in errors))

    def test_rejects_symlinked_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            archive = root / "pool/main/coreutils/coreutils_9.5-1_aarch64.deb"
            outside = root / "outside.deb"
            outside.write_bytes(archive.read_bytes())
            archive.unlink()
            try:
                os.symlink(outside, archive)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation is not supported on this platform")
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("symlink component" in error for error in errors))

    def test_rejects_symlinked_archive_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            package_dir = root / "pool/main/coreutils"
            outside = root / "outside-coreutils"
            package_dir.rename(outside)
            try:
                os.symlink(outside, package_dir)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation is not supported on this platform")
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("symlink component" in error for error in errors))

    def test_rejects_non_regular_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            archive = root / "pool/main/coreutils/coreutils_9.5-1_aarch64.deb"
            archive.unlink()
            archive.mkdir()
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("not a regular file" in error for error in errors))

    def test_detects_unindexed_pool_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            extra = root / "pool" / "main" / "extra" / "extra_1.0_aarch64.deb"
            extra.parent.mkdir(parents=True)
            extra.write_bytes(b"extra")
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("Unindexed archive" in error for error in errors))

    def test_detects_pool_archive_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            (root / "pool/main/coreutils/coreutils_9.5-1_aarch64.deb").write_bytes(b"tampered")
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("Packages SHA256 mismatch" in error for error in errors))

    def test_signature_requires_an_explicit_keyring(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=True, keyring=None,
            )
            self.assertTrue(any("explicit keyring" in error for error in errors))

    def test_requires_signature_when_requested(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            errors = verify_repository(
                root, suite="stable", component="main", architecture="aarch64",
                require_signature=True, keyring=root / "keyring.gpg",
            )
            self.assertTrue(any("not signed" in error for error in errors))

    def test_detects_inrelease_cleartext_not_matching_release(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            dists = root / "dists" / "stable"
            (dists / "InRelease").write_text("signed")
            keyring = root / "keyring.gpg"
            keyring.write_bytes(b"keyring")
            completed = mock.Mock(returncode=0, stdout=b"different release bytes", stderr=b"")
            with mock.patch.object(apt_repository.subprocess, "run", return_value=completed) as run:
                errors = verify_repository(
                    root, suite="stable", component="main", architecture="aarch64",
                    require_signature=True, keyring=keyring,
                )
            self.assertTrue(any("does not match Release" in error for error in errors))
            command = run.call_args.args[0]
            self.assertIn("--decrypt", command)
            self.assertIn(str(keyring), command)

    def test_rejects_wrong_architecture(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _write_repository(root, self._stanzas())
            errors = verify_repository(
                root, suite="stable", component="main", architecture="x86_64",
                require_signature=False, keyring=None,
            )
            self.assertTrue(any("does not declare architecture" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
