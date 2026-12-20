import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from validate_custom_prefix_apt_inputs import (
    parse_sha256sums,
    sha256_file,
    verify_archive_checksums,
    verify_records,
)

EXPECTED = {
    "prefix": "/data/data/com.termux.dev/files/usr",
    "app_package": "com.termux.dev",
    "source_ref": "a" * 40,
    "builder_digest": "sha256:" + "b" * 64,
    "commit": "c" * 40,
}


def fake_control_reader(deb, field):
    values = {
        "Package": "coreutils",
        "Version": "9.5",
        "Architecture": "aarch64",
    }
    return values[field]


def verify(artifact, expected=EXPECTED, control_reader=fake_control_reader):
    debs = sorted(artifact.glob("*.deb"))
    sums = parse_sha256sums((artifact / "SHA256SUMS").read_text())
    return verify_records(
        artifact,
        expected=expected,
        sums=sums,
        control_reader=control_reader,
    )


def build_artifact(root: Path) -> Path:
    artifact = root / "artifact"
    artifact.mkdir()
    deb = artifact / "coreutils_9.5_aarch64.deb"
    deb.write_bytes(b"deb-payload")
    log = artifact / "provenance" / "logs" / "coreutils.log"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"build log")
    audit = {
        "result": "PASS",
        "deb": deb.name,
        "package": "coreutils",
        "architecture": "aarch64",
        "version": "9.5",
    }
    (artifact / "audits").mkdir()
    (artifact / "audits" / (deb.name + ".json")).write_text(
        json.dumps(audit), encoding="utf-8"
    )
    provenance = {
        "package": "coreutils",
        "prefix": EXPECTED["prefix"],
        "source_ref": EXPECTED["source_ref"],
        "builder_digest": EXPECTED["builder_digest"],
        "commit": EXPECTED["commit"],
        "audit_result": "PASS",
        "deb": deb.name,
        "sha256": sha256_file(deb),
        "size_bytes": deb.stat().st_size,
        "architecture": "aarch64",
        "version": "9.5",
        "package_log": "logs/coreutils.log",
        "package_log_sha256": sha256_file(log),
    }
    (artifact / "provenance" / "coreutils.json").write_text(
        json.dumps(provenance), encoding="utf-8"
    )
    sums = f"{sha256_file(deb)}  {deb.name}\n"
    (artifact / "SHA256SUMS").write_text(sums, encoding="utf-8")
    (artifact / "package-set-audit.json").write_text(
        json.dumps({"schema": 1, "result": "PASS"}), encoding="utf-8"
    )
    return artifact


class ChecksumTests(unittest.TestCase):
    def test_parse_and_verify_checksums(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            debs = sorted(artifact.glob("*.deb"))
            sums = parse_sha256sums((artifact / "SHA256SUMS").read_text())
            self.assertEqual(verify_archive_checksums(debs, sums), [])

    def test_detects_missing_and_extra_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            debs = sorted(artifact.glob("*.deb"))
            errors = verify_archive_checksums(debs, {"other.deb": "0" * 64})
            joined = "\n".join(errors)
            self.assertIn("missing from SHA256SUMS", joined)
            self.assertIn("no archive", joined)

    def test_rejects_duplicate_and_malformed_sums(self):
        with self.assertRaisesRegex(SystemExit, "Duplicate"):
            parse_sha256sums("0" * 64 + "  a.deb\n" + "1" * 64 + "  a.deb\n")
        with self.assertRaisesRegex(SystemExit, "Malformed"):
            parse_sha256sums("not-a-digest  a.deb\n")


class RecordTests(unittest.TestCase):
    def test_valid_artifact_records_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            self.assertEqual(verify(artifact), [])

    def test_detects_missing_audit_report(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            for path in (artifact / "audits").glob("*.json"):
                path.unlink()
            errors = verify(artifact)
            self.assertTrue(any("Missing audit report" in error for error in errors))

    def test_detects_extra_and_duplicate_audit_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            source = next((artifact / "audits").glob("*.json"))
            duplicate = artifact / "audits" / "duplicate.json"
            duplicate.write_text(source.read_text())
            extra = artifact / "audits" / "orphan.json"
            extra.write_text(source.read_text().replace("coreutils_9.5_aarch64.deb", "orphan.deb"))
            errors = verify(artifact)
            joined = "\n".join(errors)
            self.assertIn("Duplicate audit report for coreutils_9.5_aarch64.deb", joined)
            self.assertIn("Audit report has no archive: orphan.deb", joined)

    def test_detects_provenance_source_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            path = artifact / "provenance" / "coreutils.json"
            record = json.loads(path.read_text())
            record["source_ref"] = "d" * 40
            path.write_text(json.dumps(record))
            errors = verify(artifact)
            self.assertTrue(any("field source_ref" in error for error in errors))

    def test_detects_archive_control_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            errors = verify(
                artifact,
                control_reader=lambda deb, field: "tampered" if field == "Version" else fake_control_reader(deb, field),
            )
            self.assertTrue(any("archive" in error and "declares 'tampered'" in error for error in errors))

    def test_cached_provenance_checks_cache_reuse_commit(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            path = artifact / "provenance" / "coreutils.json"
            record = json.loads(path.read_text())
            record["commit"] = "d" * 40
            record["build_origin"] = "cached"
            record["cache_reuse"] = {
                "commit": EXPECTED["commit"],
                "current_audit_result": "PASS",
            }
            path.write_text(json.dumps(record))
            self.assertEqual(verify(artifact), [])
            record["cache_reuse"]["commit"] = "e" * 40
            path.write_text(json.dumps(record))
            errors = verify(artifact)
            self.assertTrue(any("cache_reuse.commit" in error for error in errors))

    def test_rejects_build_log_path_outside_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            outside = artifact / "outside.log"
            outside.write_bytes(b"build log")
            path = artifact / "provenance" / "coreutils.json"
            record = json.loads(path.read_text())
            record["package_log"] = "../outside.log"
            record["package_log_sha256"] = sha256_file(outside)
            path.write_text(json.dumps(record))
            errors = verify(artifact)
            self.assertTrue(any("escapes the provenance directory" in error for error in errors))

    def test_detects_tampered_build_log(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            (artifact / "provenance" / "logs" / "coreutils.log").write_bytes(b"tampered")
            errors = verify(artifact)
            self.assertTrue(any("build log checksum mismatch" in error for error in errors))

    def test_detects_missing_package_set_audit(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact = build_artifact(Path(temp))
            (artifact / "package-set-audit.json").unlink()
            errors = verify(artifact)
            self.assertTrue(any("Missing package-set-audit.json" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
