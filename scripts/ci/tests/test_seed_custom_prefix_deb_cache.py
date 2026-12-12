import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seed_custom_prefix_deb_cache import validate_checksum_coverage, validate_manifest


class DebCacheManifestTests(unittest.TestCase):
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

    def test_rejects_unlisted_deb(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            debs = self._cache(root, "abc other_1.0_aarch64.deb\n")
            with self.assertRaises(SystemExit):
                validate_checksum_coverage(root, debs)


if __name__ == "__main__":
    unittest.main()
