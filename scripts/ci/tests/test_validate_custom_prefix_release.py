import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validate_custom_prefix_release as gate

PREFIX = "/data/data/com.termux.dev/files/usr"
URL = "https://od-prog.github.io/termux-app/apt"


def build_bootstrap(root: Path) -> tuple[Path, Path]:
    keyring = root / "keyring.gpg"
    keyring.write_bytes(b"public-key")
    path = root / "bootstrap.zip"
    sources = (
        f"deb [signed-by={PREFIX}/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg] "
        f"{URL} stable main\n"
    )
    second_stage = (
        "#!/bin/bash\n"
        f'export TERMUX_PREFIX="{PREFIX}"\n'
        'export TERMUX_PACKAGE_MANAGER="apt"\n'
        'export TERMUX_PACKAGE_ARCH="aarch64"\n'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("etc/apt/sources.list", sources)
        archive.writestr("share/termux-keyring/custom-prefix-archive.gpg", b"public-key")
        archive.writestr(
            "etc/apt/trusted.gpg.d/custom-prefix-archive.gpg",
            f"{PREFIX}/share/termux-keyring/custom-prefix-archive.gpg",
        )
        archive.writestr(
            "etc/termux-bootstrap/second-stage/termux-bootstrap-second-stage.sh",
            second_stage,
        )
    return path, keyring


class BootstrapTests(unittest.TestCase):
    def test_accepts_signed_custom_repository_and_keyring(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root)
            self.assertEqual(
                gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL), []
            )

    def test_rejects_official_repository_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root)
            with zipfile.ZipFile(bootstrap, "a") as archive:
                archive.writestr(
                    "etc/apt/sources.list.d/official.list",
                    "deb https://packages-cf.termux.dev/apt/termux-main/ stable main\n",
                )
            # extra files do not matter; rewrite the active list instead
            with zipfile.ZipFile(bootstrap, "w") as archive:
                archive.writestr(
                    "etc/apt/sources.list",
                    "deb https://packages-cf.termux.dev/apt/termux-main/ stable main\n",
                )
                archive.writestr("share/termux-keyring/custom-prefix-archive.gpg", b"public-key")
                archive.writestr("etc/apt/trusted.gpg.d/custom-prefix-archive.gpg", "link")
                archive.writestr("etc/termux-bootstrap/second-stage/termux-bootstrap-second-stage.sh",
                                 'export TERMUX_PACKAGE_MANAGER="apt"\nexport TERMUX_PACKAGE_ARCH="aarch64"\n')
            errors = gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL)
            self.assertTrue(any("official repository" in error for error in errors))

    def test_rejects_wrong_keyring_and_unsubstituted_placeholders(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root)
            keyring.write_bytes(b"different")
            with zipfile.ZipFile(bootstrap, "w") as archive:
                archive.writestr(
                    "etc/apt/sources.list",
                    f"deb [signed-by={PREFIX}/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg] {URL} stable main\n",
                )
                archive.writestr("share/termux-keyring/custom-prefix-archive.gpg", b"public-key")
                archive.writestr("etc/apt/trusted.gpg.d/custom-prefix-archive.gpg", "link")
                archive.writestr(
                    "etc/termux-bootstrap/second-stage/termux-bootstrap-second-stage.sh",
                    'export TERMUX_PACKAGE_MANAGER="@TERMUX_PACKAGE_MANAGER@"\n',
                )
            errors = gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL)
            joined = "\n".join(errors)
            self.assertIn("does not match the committed", joined)
            self.assertIn("Unsubstituted bootstrap placeholder", joined)
            self.assertIn("TERMUX_PACKAGE_ARCH=aarch64", joined)


class ApkTests(unittest.TestCase):
    def test_parses_package_identity_with_aapt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            apk = root / "app.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("AndroidManifest.xml", b"com.termux.dev")
            completed = subprocess.CompletedProcess(
                [], 0, stdout="package: name='com.termux.dev' versionCode='1'\n", stderr=""
            )
            with mock.patch.object(gate.subprocess, "run", return_value=completed):
                self.assertEqual(gate.apk_errors(apk), [])

    def test_rejects_official_package_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            apk = root / "app.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("AndroidManifest.xml", b"com.termux")
            completed = subprocess.CompletedProcess(
                [], 0, stdout="package: name='com.termux' versionCode='1'\n", stderr=""
            )
            with mock.patch.object(gate.subprocess, "run", return_value=completed):
                errors = gate.apk_errors(apk)
            self.assertTrue(any("expected 'com.termux.dev'" in error for error in errors))


class AptEvidenceTests(unittest.TestCase):
    def _evidence(self, root: Path, **overrides) -> tuple[Path, Path]:
        evidence = root / "evidence"
        evidence.mkdir()
        keyring = root / "keyring.gpg"
        keyring.write_bytes(b"key")
        (evidence / "InRelease").write_text("signed")
        manifest = {
            "repository_url": URL,
            "suite": "stable",
            "component": "main",
            "architecture": "aarch64",
            "prefix": PREFIX,
            "commit": "a" * 40,
            "source_ref": "b" * 40,
            "archives": [{
                "archive": "coreutils_1.0_aarch64.deb",
                "sha256": "c" * 64,
                "pool_path": "pool/main/coreutils/coreutils_1.0_aarch64.deb",
            }],
        }
        manifest.update(overrides)
        (evidence / "manifest.json").write_text(json.dumps(manifest))
        return evidence, keyring

    def test_accepts_matching_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence, keyring = self._evidence(Path(temp))
            with mock.patch.object(gate, "gpg_verify"):
                self.assertEqual(gate.apt_evidence_errors(
                    evidence, keyring=keyring, repo_url=URL,
                    expected_commit="a" * 40, expected_source_ref="b" * 40,
                ), [])

    def test_rejects_commit_and_checksum_drift(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence, keyring = self._evidence(
                Path(temp),
                commit="d" * 40,
                archives=[{"archive": "x.deb", "sha256": "nothex", "pool_path": "elsewhere/x.deb"}],
            )
            with mock.patch.object(gate, "gpg_verify"):
                errors = gate.apt_evidence_errors(
                    evidence, keyring=keyring, repo_url=URL,
                    expected_commit="a" * 40, expected_source_ref="b" * 40,
                )
            joined = "\n".join(errors)
            self.assertIn("commit is", joined)
            self.assertIn("invalid SHA256", joined)
            self.assertIn("pool path is invalid", joined)


class DeviceTests(unittest.TestCase):
    def _report(self, root: Path, **overrides) -> Path:
        checks = {
            "apt_update": True,
            "apt_check": True,
            "installed_packages": True,
            "binaries_executed": True,
            "upgrade_attempted": True,
            "paths_in_custom_prefix": True,
            "no_official_repository": True,
            "device_test_pass": True,
        }
        report = {
            "result": "PASS",
            "app_package": "com.termux.dev",
            "prefix": PREFIX,
            "checks": checks,
        }
        report.update(overrides)
        path = root / "device-report.json"
        path.write_text(json.dumps(report))
        return path

    def test_accepts_complete_report(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._report(Path(temp))
            self.assertEqual(gate.device_errors(path, require=True), [])

    def test_rejects_failed_check(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._report(Path(temp))
            data = json.loads(path.read_text())
            data["checks"]["upgrade_attempted"] = False
            path.write_text(json.dumps(data))
            errors = gate.device_errors(path, require=True)
            self.assertIn("upgrade_attempted", "\n".join(errors))

    def test_requires_evidence_for_workstation_ready(self):
        self.assertTrue(gate.device_errors(Path("missing.json"), require=True))
        self.assertEqual(gate.device_errors(Path("missing.json"), require=False), [])


if __name__ == "__main__":
    unittest.main()
