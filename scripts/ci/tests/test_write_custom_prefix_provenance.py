import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from write_custom_prefix_provenance import (
    package_log_name,
    sha256_file,
    normalize_prefix,
    validate_audit_record,
    source_package_name,
    split_log,
)


class ProvenanceAuditTests(unittest.TestCase):
    def test_normalizes_trailing_slashes_in_supported_prefix(self):
        self.assertEqual(
            normalize_prefix("/data/data/com.termux.dev/files/usr///"),
            "/data/data/com.termux.dev/files/usr",
        )

    def test_rejects_other_prefix(self):
        with self.assertRaisesRegex(SystemExit, "Unsupported provenance prefix"):
            normalize_prefix("/data/data/com.termux/files/usr")

    def test_rejects_audit_for_wrong_archive_identity(self):
        audit = {
            "deb": "other.deb",
            "package": "git",
            "version": "2.56.1",
            "architecture": "aarch64",
            "payload_root": "data/data/com.termux.dev/files/usr",
            "result": "PASS",
            "official_prefix_occurrences": 0,
        }
        with self.assertRaisesRegex(SystemExit, "audit mismatch"):
            validate_audit_record(
                audit,
                deb_name="git_2.56.1_aarch64.deb",
                package="git",
                version="2.56.1",
                architecture="aarch64",
                prefix="/data/data/com.termux.dev/files/usr",
            )

    def test_rejects_official_prefix_leakage_in_audit(self):
        audit = {
            "deb": "git_2.56.1_aarch64.deb",
            "package": "git",
            "version": "2.56.1",
            "architecture": "aarch64",
            "payload_root": "data/data/com.termux.dev/files/usr",
            "result": "PASS",
            "official_prefix_occurrences": 1,
        }
        with self.assertRaisesRegex(SystemExit, "official_prefix_occurrences"):
            validate_audit_record(
                audit,
                deb_name="git_2.56.1_aarch64.deb",
                package="git",
                version="2.56.1",
                architecture="aarch64",
                prefix="/data/data/com.termux.dev/files/usr",
            )

    def test_rejects_non_pass_audit(self):
        audit = {
            "deb": "git_2.56.1_aarch64.deb",
            "package": "git",
            "version": "2.56.1",
            "architecture": "aarch64",
            "payload_root": "data/data/com.termux.dev/files/usr",
            "result": "FAIL",
            "official_prefix_occurrences": 0,
        }
        with self.assertRaisesRegex(SystemExit, "result"):
            validate_audit_record(
                audit,
                deb_name="git_2.56.1_aarch64.deb",
                package="git",
                version="2.56.1",
                architecture="aarch64",
                prefix="/data/data/com.termux.dev/files/usr",
            )


class ProvenanceLogTests(unittest.TestCase):
    def test_splits_build_log_by_package(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            build_log = root / "build.log"
            build_log.write_text(
                "termux - building libllvm for arch aarch64...\n"
                "clang output\n"
                "termux - build of 'libllvm' done.\n"
                "termux - building git for arch aarch64...\n"
                "git output\n"
                "termux - build of 'git' done.\n",
                encoding="utf-8",
            )
            logs = split_log(build_log, root / "logs")
            self.assertEqual(sorted(logs), ["git", "libllvm"])
            self.assertIn("clang output", logs["libllvm"].read_text())
            self.assertIn("git output", logs["git"].read_text())

    def test_splits_nested_builds_without_losing_parent_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            build_log = root / "build.log"
            build_log.write_text(
                "termux - building libllvm for arch aarch64...\n"
                "libllvm setup\n"
                "termux - building clang for arch aarch64...\n"
                "clang output\n"
                "termux - build of 'clang' done.\n"
                "libllvm finalization\n"
                "termux - build of 'libllvm' done.\n",
                encoding="utf-8",
            )
            logs = split_log(build_log, root / "logs")
            parent = logs["libllvm"].read_text()
            child = logs["clang"].read_text()
            self.assertIn("clang output", parent)
            self.assertIn("libllvm finalization", parent)
            self.assertIn("clang output", child)
            self.assertIn("done.", child)

    def test_missing_or_unrecognized_build_log_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(SystemExit):
                split_log(root / "missing.log", root / "logs")
            empty = root / "empty.log"
            empty.write_text("no package markers here\n")
            with self.assertRaises(SystemExit):
                split_log(empty, root / "logs")
            unmatched = root / "unmatched.log"
            unmatched.write_text("termux - build of 'git' done.\n")
            with self.assertRaises(SystemExit):
                split_log(unmatched, root / "logs")
            unfinished = root / "unfinished.log"
            unfinished.write_text("termux - building git for arch aarch64...\n")
            with self.assertRaises(SystemExit):
                split_log(unfinished, root / "logs")

    def test_maps_binary_subpackage_to_source_package_log(self):
        self.assertEqual(source_package_name("libllvm (1.2.3)", "clang"), "libllvm")
        self.assertEqual(source_package_name("", "git"), "git")
        self.assertEqual(
            package_log_name("clang", "libllvm", {"libllvm": Path("libllvm.log")}),
            "libllvm",
        )
        with self.assertRaises(SystemExit):
            package_log_name("clang", "missing-source", {})

    def test_sha256_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "artifact"
            path.write_bytes(b"custom-prefix")
            self.assertEqual(
                sha256_file(path),
                "3441eadc9110d99fd4cfea4bbc3685ffe9f322b5e4d0594083c55501382171c4",
            )


if __name__ == "__main__":
    unittest.main()
