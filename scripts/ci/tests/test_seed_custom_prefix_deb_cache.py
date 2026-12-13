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
                    f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root).as_posix()}\\n"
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

if __name__ == "__main__":
    unittest.main()
