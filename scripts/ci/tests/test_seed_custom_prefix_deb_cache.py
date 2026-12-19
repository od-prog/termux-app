import subprocess
import sys
import tempfile
from unittest import mock
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seed_custom_prefix_deb_cache import (
    run, validate_checksum_coverage, validate_manifest, validate_package_count,
)


class DebCacheCommandErrorTests(unittest.TestCase):
    @mock.patch("seed_custom_prefix_deb_cache.subprocess.run")
    def test_command_failure_preserves_stderr_and_command(self, subprocess_run):
        import subprocess
        subprocess_run.side_effect = subprocess.CalledProcessError(
            2, ["dpkg-deb", "--field", "broken.deb", "Package"],
            output="", stderr="dpkg-deb: error: failed to read archive broken.deb"
        )
        with self.assertRaisesRegex(
            SystemExit, "(?s)broken.deb.*failed to read archive"
        ):
            run("dpkg-deb", "--field", "broken.deb", "Package")


class DebCacheManifestTests(unittest.TestCase):
    def test_command_failure_preserves_stdout_and_stderr(self):
        error = subprocess.CalledProcessError(
            1,
            ["dpkg-deb", "--field", "broken.deb", "Version"],
            output="stdout diagnostic",
            stderr="stderr diagnostic",
        )
        with mock.patch(
            "seed_custom_prefix_deb_cache.subprocess.run",
            side_effect=error,
        ):
            with self.assertRaises(SystemExit) as raised:
                run("dpkg-deb", "--field", "broken.deb", "Version")
        self.assertIn("stdout diagnostic", str(raised.exception))
        self.assertIn("stderr diagnostic", str(raised.exception))

    def test_accepts_matching_manifest(self):
        expected = {
            "schema": 1,
            "app_package": "com.termux.dev",
            "architecture": "aarch64",
        }
        validate_manifest(dict(expected), expected)

    def test_rejects_mismatched_source_revision(self):
        expected = {"source_ref": "abc123"}
        with self.assertRaises(SystemExit):
            validate_manifest({"source_ref": "def456"}, expected)

    def test_rejects_missing_field(self):
        with self.assertRaises(SystemExit):
            validate_manifest({}, {"builder_digest": "sha256:abc"})

    def test_package_count_is_required_and_must_match(self):
        debs = [Path("one.deb"), Path("two.deb")]
        validate_package_count({"package_count": 2}, debs)
        with self.assertRaisesRegex(SystemExit, "package_count"):
            validate_package_count({}, debs)
        with self.assertRaisesRegex(SystemExit, "package_count"):
            validate_package_count({"package_count": 1}, debs)


class DebCacheChecksumTests(unittest.TestCase):
    def _cache(self, root: Path, lines: str) -> list[Path]:
        deb = root / "pkg_1.0_aarch64.deb"
        deb.write_bytes(b"fake")
        (root / "sha256sums").write_text(lines, encoding="utf-8")
        return [deb]

    def test_accepts_exact_coverage(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            debs = self._cache(root, "abc pkg_1.0_aarch64.deb\n")
            validate_checksum_coverage(root, debs)

    def test_accepts_binary_mode_checksum_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            debs = self._cache(root, "abc *pkg_1.0_aarch64.deb\n")
            validate_checksum_coverage(root, debs)

    def test_rejects_malformed_checksum_line(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            debs = self._cache(root, "abc pkg_1.0_aarch64.deb extra\n")
            with self.assertRaises(SystemExit):
                validate_checksum_coverage(root, debs)

    def test_rejects_duplicate_checksum_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            debs = self._cache(
                root,
                "abc pkg_1.0_aarch64.deb\nabc pkg_1.0_aarch64.deb\n",
            )
            with self.assertRaises(SystemExit):
                validate_checksum_coverage(root, debs)

    def test_rejects_unlisted_deb(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            debs = self._cache(root, "abc other_1.0_aarch64.deb\n")
            with self.assertRaises(SystemExit):
                validate_checksum_coverage(root, debs)


    def test_recursive_checksum_manifest_covers_manifest_and_provenance_logs(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "archive.deb").write_bytes(b"archive")
            (root / "cache-manifest.json").write_text("{}", encoding="utf-8")
            nested = root / "provenance" / "logs"
            nested.mkdir(parents=True)
            (nested / "pkg.log").write_text("original build log", encoding="utf-8")
            payloads = [root / "archive.deb", root / "cache-manifest.json", nested / "pkg.log"]
            (root / "sha256sums").write_text(
                "".join(
                    f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root).as_posix()}\n"
                    for path in payloads
                ),
                encoding="utf-8",
            )
            validate_checksum_coverage(root)

    def test_recursive_checksum_manifest_rejects_unlisted_provenance_and_bad_digest(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "archive.deb").write_bytes(b"archive")
            (root / "sha256sums").write_text(
                hashlib.sha256(b"archive").hexdigest() + "  archive.deb\n",
                encoding="utf-8",
            )
            (root / "provenance.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "coverage mismatch"):
                validate_checksum_coverage(root)
            (root / "provenance.json").unlink()
            (root / "sha256sums").write_text("0" * 64 + "  archive.deb\n", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "checksum verification failed"):
                validate_checksum_coverage(root)

    def test_recursive_checksum_manifest_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sha256sums").write_text("0" * 64 + "  ../outside\n", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "Unsafe"):
                validate_checksum_coverage(root)

    def test_recursive_checksum_manifest_does_not_exclude_nested_reserved_names(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            nested = root / "provenance"
            nested.mkdir()
            (nested / "sha256sums").write_text("nested checksum", encoding="utf-8")
            (nested / "DEB_CACHE_COMPLETE").write_text("nested marker", encoding="utf-8")
            payloads = [nested / "sha256sums", nested / "DEB_CACHE_COMPLETE"]
            (root / "sha256sums").write_text(
                "".join(
                    f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root).as_posix()}\n"
                    for path in payloads
                ),
                encoding="utf-8",
            )
            validate_checksum_coverage(root)

    def test_workflow_checksum_writer_uses_real_newline_delimiters(self):
        workflow = Path(__file__).resolve().parents[3] / ".github/workflows/build_custom_prefix_packages.yml"
        source = workflow.read_text(encoding="utf-8")
        self.assertIn('write_text("\\n".join(entries) + "\\n"', source)
        self.assertNotIn('write_text("\\\\n".join(entries) + "\\\\n"', source)


class CachedProvenancePathTests(unittest.TestCase):
    def _fixture(self, root: Path, log_path="logs/pkg.log"):
        import hashlib
        import json
        from seed_custom_prefix_deb_cache import validate_cached_provenance

        cache = root / "cache"
        provenance = cache / "provenance"
        (provenance / "logs").mkdir(parents=True)
        deb = cache / "pkg_1.0_aarch64.deb"
        deb.write_bytes(b"deb")
        log = provenance / "logs" / "pkg.log"
        log.write_bytes(b"original log")
        record = {
            "deb": deb.name,
            "package": "pkg",
            "version": "1.0",
            "architecture": "aarch64",
            "sha256": hashlib.sha256(deb.read_bytes()).hexdigest(),
            "prefix": "/data/data/com.termux.dev/files/usr",
            "source_ref": "source",
            "builder_digest": "builder",
            "package_set_hash": "package-set",
            "workflow_hash": "workflow",
            "package_log": log_path,
            "package_log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
        }
        (provenance / "pkg.json").write_text(json.dumps(record), encoding="utf-8")
        expected = {
            "prefix": "/data/data/com.termux.dev/files/usr",
            "source_ref": "source",
            "builder_digest": "builder",
            "package_set_hash": "package-set",
            "workflow_hash": "workflow",
        }
        checksums = {
            deb.name: hashlib.sha256(deb.read_bytes()).hexdigest(),
            "provenance/logs/pkg.log": hashlib.sha256(log.read_bytes()).hexdigest(),
        }
        return validate_cached_provenance, cache, deb, expected, checksums, log

    @mock.patch("seed_custom_prefix_deb_cache.deb_field", side_effect=["pkg", "1.0", "aarch64"])
    def test_missing_log_is_not_reported_as_path_escape(self, _field):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            validate, cache, deb, expected, checksums, log = self._fixture(root)
            log.unlink()
            with self.assertRaisesRegex(SystemExit, "Cached package log is missing"):
                validate(cache, [deb], expected, checksums)

    @mock.patch("seed_custom_prefix_deb_cache.deb_field", side_effect=["pkg", "1.0", "aarch64"])
    def test_symlinked_log_outside_cache_is_reported_as_escape(self, _field):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            validate, cache, deb, expected, checksums, log = self._fixture(root)
            outside = root / "outside.log"
            outside.write_bytes(log.read_bytes())
            log.unlink()
            log.symlink_to(outside)
            with self.assertRaisesRegex(SystemExit, "escapes provenance directory"):
                validate(cache, [deb], expected, checksums)

    def test_checksum_coverage_hashes_each_cached_file_once(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payloads = {
                "one.deb": b"archive-one",
                "two.deb": b"archive-two",
                "cache-manifest.json": b"{}",
            }
            for name, content in payloads.items():
                (root / name).write_bytes(content)
            (root / "sha256sums").write_text(
                "".join(
                    f"{hashlib.sha256(content).hexdigest()}  {name}\n"
                    for name, content in payloads.items()
                ),
                encoding="utf-8",
            )
            from seed_custom_prefix_deb_cache import validate_checksum_coverage
            with mock.patch("seed_custom_prefix_deb_cache.sha256_file", wraps=__import__(
                "seed_custom_prefix_deb_cache"
            ).sha256_file) as hasher:
                verified = validate_checksum_coverage(root)
            self.assertEqual(len(verified), len(payloads))
            self.assertEqual(hasher.call_count, len(payloads))


if __name__ == "__main__":
    unittest.main()
