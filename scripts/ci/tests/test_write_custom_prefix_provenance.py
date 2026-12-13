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
    validate_cached_record,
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
            unsafe = root / "unsafe.log"
            unsafe.write_text(
                "termux - building ../evil for arch aarch64...\n"
                "termux - build of '../evil' done.\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(SystemExit, "Unsafe package name"):
                split_log(unsafe, root / "unsafe-logs")

    def test_maps_binary_subpackage_to_source_package_log(self):
        self.assertEqual(source_package_name("libllvm (1.2.3)", "clang"), "libllvm")
        self.assertEqual(source_package_name("", "git"), "git")
        self.assertEqual(
            package_log_name("clang", "libllvm", {"libllvm": Path("libllvm.log")}),
            "libllvm",
        )
        with self.assertRaises(SystemExit):
            package_log_name("clang", "missing-source", {})


    def _cached_record(self, deb: Path, package: str) -> dict:
        return {
            "deb": deb.name,
            "package": package,
            "version": "1.0",
            "architecture": "aarch64",
            "sha256": sha256_file(deb),
            "source_ref": "upstream-sha",
            "builder_digest": "sha256:builder",
            "package_set_hash": "package-set",
            "workflow_hash": "workflow",
            "prefix": "/data/data/com.termux.dev/files/usr",
            "package_log": f"logs/{package}.log",
            "package_log_sha256": "log-sha",
            "run_id": "49000000000",
            "run_attempt": "2",
            "commit": "original-build-commit",
            "build_origin": "built",
        }

    def _validate_cached(self, record: dict, deb: Path, package: str) -> Path:
        return validate_cached_record(
            record,
            deb=deb,
            package=package,
            version="1.0",
            architecture="aarch64",
            source_ref="upstream-sha",
            builder_digest="sha256:builder",
            package_set_hash="package-set",
            workflow_hash="workflow",
            prefix="/data/data/com.termux.dev/files/usr",
        )

    def test_full_cache_hit_primitives_allow_empty_new_log_without_fabrication(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deb = root / "cached_1.0_aarch64.deb"
            deb.write_bytes(b"cached archive")
            record = self._cached_record(deb, "cached")
            self.assertEqual(self._validate_cached(record, deb, "cached"), Path("logs/cached.log"))

            empty_build_log = root / "build.log"
            empty_build_log.write_text("", encoding="utf-8")
            self.assertEqual(
                split_log(empty_build_log, root / "new-logs", allow_empty=True),
                {},
            )
            with self.assertRaisesRegex(SystemExit, "No package build sections"):
                split_log(empty_build_log, root / "strict-logs")

    def test_cached_record_rejects_invalid_identity_and_origin_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            deb = Path(temp) / "cached_1.0_aarch64.deb"
            deb.write_bytes(b"cached archive")
            original = self._cached_record(deb, "cached")
            for field, value in (
                ("sha256", "0" * 64),
                ("builder_digest", "sha256:other"),
                ("package_set_hash", "other"),
                ("deb", "other.deb"),
                ("build_origin", "invalid"),
                ("commit", ""),
                ("run_id", None),
                ("run_attempt", ""),
            ):
                with self.subTest(field=field):
                    record = dict(original)
                    record[field] = value
                    with self.assertRaises(SystemExit):
                        self._validate_cached(record, deb, "cached")

    def test_partial_cache_hit_keeps_cached_origin_and_requires_real_log_for_new_package(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cached_deb = root / "cached_1.0_aarch64.deb"
            cached_deb.write_bytes(b"cached archive")
            cached_record = self._cached_record(cached_deb, "cached")
            self.assertEqual(
                self._validate_cached(cached_record, cached_deb, "cached"),
                Path("logs/cached.log"),
            )

            build_log = root / "build.log"
            build_log.write_text(
                "termux - building fresh for arch aarch64...\n"
                "fresh build output\n"
                "termux - build of 'fresh' done.\n",
                encoding="utf-8",
            )
            fresh_logs = split_log(build_log, root / "fresh-logs", allow_empty=True)
            self.assertIn("fresh", fresh_logs)
            self.assertEqual(
                package_log_name("fresh", "fresh", fresh_logs),
                "fresh",
            )
            with self.assertRaisesRegex(SystemExit, "No build log"):
                package_log_name("uncached", "uncached", fresh_logs)

    def test_sha256_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "artifact"
            path.write_bytes(b"custom-prefix")
            self.assertEqual(
                sha256_file(path),
                "3441eadc9110d99fd4cfea4bbc3685ffe9f322b5e4d0594083c55501382171c4",
            )

    def test_split_log_preserves_original_crlf_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            build_log = root / "build.log"
            original = (
                b"termux - building git for arch aarch64...\\r\\n"
                b"git output with exact bytes\\r\\n"
                b"termux - build of 'git' done.\\r\\n"
            )
            build_log.write_bytes(original)
            logs = split_log(build_log, root / "logs")
            self.assertEqual(logs["git"].read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
