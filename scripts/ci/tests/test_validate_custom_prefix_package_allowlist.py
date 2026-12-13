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

    def test_requires_complete_independent_evidence_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = self._allowlist(root)
            self.assertEqual(load_allowlist(path), {
                "native-package": "aarch64", "data-package": "all"
            })
            data = json.loads(path.read_text())
            del data["evidence"]["build_commit"]
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(SystemExit, "evidence.build_commit"):
                load_allowlist(path)

    @mock.patch("validate_custom_prefix_package_allowlist.deb_field")
    def test_checks_exact_package_and_architecture_set(self, field):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            allowlist = self._allowlist(root)
            debs = root / "debs"
            debs.mkdir()
            native = debs / "native.deb"
            data = debs / "data.deb"
            native.touch()
            data.touch()
            identities = {
                (str(native), "Package"): "native-package",
                (str(native), "Architecture"): "aarch64",
                (str(data), "Package"): "data-package",
                (str(data), "Architecture"): "all",
            }
            field.side_effect = lambda deb, key: identities[(str(deb), key)]
            self.assertEqual(validate_debs(debs, allowlist)["package_count"], 2)
            identities[(str(data), "Architecture")] = "aarch64"
            with self.assertRaisesRegex(SystemExit, "expected data-package:all"):
                validate_debs(debs, allowlist)


