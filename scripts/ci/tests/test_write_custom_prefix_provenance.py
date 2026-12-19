import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from write_custom_prefix_provenance import (
    discover_subpackage_sources,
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
                b"termux - building git for arch aarch64...\r\n"
                b"git output with exact bytes\r\n"
                b"termux - build of 'git' done.\r\n"
            )
            build_log.write_bytes(original)
            logs = split_log(build_log, root / "logs")
            self.assertEqual(logs["git"].read_bytes(), original)


class ProvenanceMainIntegrationTests(unittest.TestCase):
    def _fixture(self, root: Path):
        import hashlib
        import json

        debs = root / "debs"
        audits = root / "audits"
        cached = root / "cached-provenance"
        out = root / "out"
        for directory in (debs, audits, cached / "logs"):
            directory.mkdir(parents=True, exist_ok=True)
        deb = debs / "pkg_1.0_aarch64.deb"
        deb.write_bytes(b"fixture archive bytes")
        log = cached / "logs" / "pkg.log"
        log.write_bytes(b"original build log bytes\n")
        record = {
            "schema": 1,
            "deb": deb.name,
            "sha256": hashlib.sha256(deb.read_bytes()).hexdigest(),
            "package": "pkg",
            "version": "1.0",
            "architecture": "aarch64",
            "source_ref": "source-sha",
            "builder_digest": "sha256:builder",
            "package_set_hash": "package-set-sha",
            "workflow_hash": "workflow-sha",
            "prefix": "/data/data/com.termux.dev/files/usr",
            "commit": "original-commit",
            "run_id": "49076364229",
            "run_attempt": "1",
            "build_origin": "built",
            "package_log": "logs/pkg.log",
            "package_log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
        }
        (cached / "pkg.json").write_text(json.dumps(record), encoding="utf-8")
        audit = {
            "deb": deb.name,
            "package": "pkg",
            "version": "1.0",
            "architecture": "aarch64",
            "payload_root": "data/data/com.termux.dev/files/usr",
            "result": "PASS",
            "official_prefix_occurrences": 0,
        }
        (audits / f"{deb.name}.json").write_text(json.dumps(audit), encoding="utf-8")
        build_log = root / "build.log"
        build_log.write_bytes(b"")
        argv = [
            "write_custom_prefix_provenance.py",
            "--debs", str(debs),
            "--audits", str(audits),
            "--out", str(out),
            "--build-log", str(build_log),
            "--cached-provenance", str(cached),
            "--source-ref", "source-sha",
            "--builder-digest", "sha256:builder",
            "--package-set-hash", "package-set-sha",
            "--workflow-hash", "workflow-sha",
            "--commit", "current-commit",
            "--run-id", "49076364229",
            "--run-attempt", "2",
        ]
        fields = {
            "Package": "pkg",
            "Version": "1.0",
            "Architecture": "aarch64",
            "Source": "",
            "Depends": "",
            "Pre-Depends": "",
            "Provides": "",
        }
        return argv, fields, cached, log

    def _invoke(self, argv, fields):
        import subprocess
        from unittest import mock
        from write_custom_prefix_provenance import main

        def fake_run(command, **kwargs):
            field = command[-1]
            return subprocess.CompletedProcess(command, 0, fields[field], "")
        with mock.patch.object(sys, "argv", argv), mock.patch(
            "write_custom_prefix_provenance.subprocess.run", side_effect=fake_run
        ):
            main()

    def test_main_rejects_tampered_cached_log(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            argv, fields, cached, log = self._fixture(root)
            log.write_bytes(b"tampered build log\n")
            with self.assertRaisesRegex(SystemExit, "checksum mismatch"):
                self._invoke(argv, fields)

    def test_main_rejects_cached_manifest_that_does_not_match_on_disk_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            argv, fields, cached, log = self._fixture(root)
            import hashlib
            import json

            checksums = root / "cached-checksums.json"
            checksums.write_text(json.dumps({
                "pkg_1.0_aarch64.deb": "0" * 64,
                "provenance/logs/pkg.log": hashlib.sha256(log.read_bytes()).hexdigest(),
            }), encoding="utf-8")
            argv += ["--cached-checksums", str(checksums)]
            with self.assertRaisesRegex(SystemExit, "On-disk archive checksum does not match"):
                self._invoke(argv, fields)

    def test_main_reports_missing_cached_log_separately(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            argv, fields, cached, log = self._fixture(root)
            log.unlink()
            with self.assertRaisesRegex(SystemExit, "Cached package log is missing"):
                self._invoke(argv, fields)

    def test_main_rejects_symlinked_log_outside_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            argv, fields, cached, log = self._fixture(root)
            outside = root / "outside.log"
            outside.write_bytes(log.read_bytes())
            log.unlink()
            log.symlink_to(outside)
            with self.assertRaisesRegex(SystemExit, "escapes provenance directory"):
                self._invoke(argv, fields)

    def _built_fixture(
        self,
        root: Path,
        *,
        package: str,
        source: str,
        declared_subpackage: str | None = None,
    ):
        import json

        debs = root / "debs"
        audits = root / "audits"
        out = root / "out"
        for directory in (debs, audits):
            directory.mkdir(parents=True, exist_ok=True)
        deb = debs / f"{package}_1.0_aarch64.deb"
        deb.write_bytes(b"fixture archive bytes")
        audit = {
            "deb": deb.name,
            "package": package,
            "version": "1.0",
            "architecture": "aarch64",
            "payload_root": "data/data/com.termux.dev/files/usr",
            "result": "PASS",
            "official_prefix_occurrences": 0,
        }
        (audits / f"{deb.name}.json").write_text(json.dumps(audit), encoding="utf-8")
        build_log = root / "build.log"
        build_log.write_text(
            f"termux - building {source} for arch aarch64...\n"
            f"{source} build output\n"
            f"termux - build of '{source}' done.\n",
            encoding="utf-8",
        )
        termux_packages = root / "termux-packages"
        builder_dir = termux_packages / "packages" / source
        builder_dir.mkdir(parents=True)
        (builder_dir / "build.sh").write_text("", encoding="utf-8")
        if declared_subpackage:
            (builder_dir / f"{declared_subpackage}.subpackage.sh").write_text(
                "", encoding="utf-8"
            )
        argv = [
            "write_custom_prefix_provenance.py",
            "--debs", str(debs),
            "--audits", str(audits),
            "--out", str(out),
            "--build-log", str(build_log),
            "--termux-packages-dir", str(termux_packages),
            "--source-ref", "source-sha",
            "--builder-digest", "sha256:builder",
            "--package-set-hash", "package-set-sha",
            "--workflow-hash", "workflow-sha",
            "--commit", "current-commit",
            "--run-id", "49076364229",
            "--run-attempt", "1",
        ]
        fields = {
            "Package": package,
            "Version": "1.0",
            "Architecture": "aarch64",
            "Source": "",
            "Depends": "",
            "Pre-Depends": "",
            "Provides": "",
        }
        return argv, fields, out

    def test_discovers_static_and_declared_subpackage_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "packages" / "apr").mkdir(parents=True)
            (root / "packages" / "apr" / "build.sh").write_text("")
            (root / "packages" / "git").mkdir(parents=True)
            (root / "packages" / "git" / "git-gitk.subpackage.sh").write_text("")
            package_logs = {"apr": Path("apr.log"), "git": Path("git.log")}
            sources = discover_subpackage_sources(root, package_logs)
            self.assertEqual(sources["apr-static"], "apr")
            self.assertEqual(sources["git-gitk"], "git")
            self.assertEqual(
                package_log_name("apr-static", "apr-static", package_logs, sources),
                "apr",
            )
            with self.assertRaisesRegex(SystemExit, "No build log"):
                package_log_name("mystery-extra", "mystery-extra", package_logs, sources)

    def test_main_maps_static_subpackage_to_source_log(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            argv, fields, out = self._built_fixture(
                root, package="apr-static", source="apr"
            )
            self._invoke(argv, fields)
            import json

            record = json.loads((out / "apr-static.json").read_text(encoding="utf-8"))
            self.assertEqual(record["build_origin"], "built")
            self.assertEqual(record["package_log_package"], "apr")
            self.assertEqual(Path(record["package_log"]), Path("logs") / "apr.log")
            self.assertTrue((out / "logs" / "apr.log").is_file())

    def test_main_maps_declared_subpackage_to_source_log(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            argv, fields, out = self._built_fixture(
                root,
                package="git-gitk",
                source="git",
                declared_subpackage="git-gitk",
            )
            self._invoke(argv, fields)
            import json

            record = json.loads((out / "git-gitk.json").read_text(encoding="utf-8"))
            self.assertEqual(record["package_log_package"], "git")
            self.assertEqual(Path(record["package_log"]), Path("logs") / "git.log")

    def test_main_rejects_undeclared_subpackage(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            argv, fields, _ = self._built_fixture(
                root, package="git-extra", source="git"
            )
            with self.assertRaisesRegex(SystemExit, "No build log"):
                self._invoke(argv, fields)


if __name__ == "__main__":
    unittest.main()
