import sys
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from validate_custom_prefix_package_allowlist import load_allowlist, validate_debs


class PackageAllowlistTests(unittest.TestCase):
    def _allowlist(self, root):
        path = root / "allowlist.json"
        path.write_text(json.dumps({
            "schema": 1,
            "evidence": {
                "workflow_run_id": 49076364229,
                "build_commit": "6b721f41a91922b27c793e2acba2b54e1f1a8f56",
                "artifact_sha256": "b4c6b453152d94c20271987d820188f813370990aeddccc9d777514c99822ee6",
                "audited_package_count": 2,
            },
            "default_architecture": "aarch64",
            "architecture_overrides": {"data-package": "all"},
            "packages": ["native-package", "data-package"],
        }), encoding="utf-8")
        return path

    def _fixture(self, root, *, packages=(("native.deb", "native-package", "aarch64"),
                                           ("data.deb", "data-package", "all"))):
        allowlist = self._allowlist(root)
        debs = root / "debs"
        debs.mkdir()
        identities = {}
        for filename, package, architecture in packages:
            path = debs / filename
            path.touch()
            identities[(str(path), "Package")] = package
            identities[(str(path), "Architecture")] = architecture
        field = mock.Mock(side_effect=lambda deb, key: identities[(str(deb), key)])
        return allowlist, debs, field

    def test_requires_complete_independent_evidence_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = self._allowlist(root)
            self.assertEqual(load_allowlist(path), {
                "native-package": "aarch64", "data-package": "all"
            })
            original = json.loads(path.read_text())
            for key in ("workflow_run_id", "build_commit", "artifact_sha256"):
                data = json.loads(json.dumps(original))
                del data["evidence"][key]
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(SystemExit, f"evidence.{key}"):
                    load_allowlist(path)

    def test_checks_exact_package_and_architecture_set(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            allowlist, debs, field = self._fixture(root)
            with mock.patch("validate_custom_prefix_package_allowlist.deb_field", field):
                result = validate_debs(debs, allowlist)
            self.assertEqual(result["package_count"], 2)
            self.assertNotIn("evidence", result)
            self.assertEqual(
                result["declared_allowlist_metadata"]["workflow_run_id"], 49076364229
            )

    def test_rejects_wrong_architecture(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            allowlist, debs, field = self._fixture(root)
            original = field.side_effect
            field.side_effect = lambda deb, key: (
                "aarch64" if key == "Architecture" and deb.name == "data.deb"
                else original(deb, key)
            )
            with mock.patch("validate_custom_prefix_package_allowlist.deb_field", field):
                with self.assertRaisesRegex(SystemExit, "expected data-package:all"):
                    validate_debs(debs, allowlist)

    def test_rejects_unexpected_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            allowlist, debs, field = self._fixture(root, packages=(
                ("native.deb", "native-package", "aarch64"),
                ("data.deb", "data-package", "all"),
                ("extra.deb", "extra-package", "aarch64"),
            ))
            with mock.patch("validate_custom_prefix_package_allowlist.deb_field", field):
                with self.assertRaisesRegex(SystemExit, "Unexpected package archive"):
                    validate_debs(debs, allowlist)

    def test_rejects_missing_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            allowlist, debs, field = self._fixture(
                root, packages=(("native.deb", "native-package", "aarch64"),)
            )
            with mock.patch("validate_custom_prefix_package_allowlist.deb_field", field):
                with self.assertRaisesRegex(SystemExit, "Missing allowlisted package archives"):
                    validate_debs(debs, allowlist)

    def test_rejects_duplicate_package_archives(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            allowlist, debs, field = self._fixture(root, packages=(
                ("native.deb", "native-package", "aarch64"),
                ("native-copy.deb", "native-package", "aarch64"),
                ("data.deb", "data-package", "all"),
            ))
            with mock.patch("validate_custom_prefix_package_allowlist.deb_field", field):
                with self.assertRaisesRegex(SystemExit, "Duplicate package archive"):
                    validate_debs(debs, allowlist)

    def test_rejects_count_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = self._allowlist(root)
            data = json.loads(path.read_text())
            data["evidence"]["audited_package_count"] = 3
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(SystemExit, "count does not match"):
                load_allowlist(path)

    def test_rejects_unknown_architecture_override(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = self._allowlist(root)
            data = json.loads(path.read_text())
            data["architecture_overrides"]["ghost-package"] = "aarch64"
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(SystemExit, "unknown packages"):
                load_allowlist(path)


if __name__ == "__main__":
    unittest.main()
