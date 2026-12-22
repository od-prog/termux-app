import gzip
import hashlib
import json
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validate_custom_prefix_release as gate
from apt_repository import build_release

PREFIX = "/data/data/com.termux.dev/files/usr"
URL = "https://od-prog.github.io/termux-app/apt"
COMMIT = "a" * 40
SOURCE_REF = "b" * 40


def _symlink_entry(archive: zipfile.ZipFile, name: str, target: str) -> None:
    info = zipfile.ZipInfo(name)
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    archive.writestr(info, target)


def build_bootstrap(root: Path, *, symlinks_txt: bool = False) -> tuple[Path, Path]:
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
        if symlinks_txt:
            archive.writestr(
                "SYMLINKS.txt",
                f"{PREFIX}/share/termux-keyring/custom-prefix-archive.gpg"
                "\u2190./etc/apt/trusted.gpg.d/custom-prefix-archive.gpg\n",
            )
        else:
            _symlink_entry(
                archive,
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

    def test_accepts_key_symlink_recorded_in_symlinks_txt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root, symlinks_txt=True)
            self.assertEqual(
                gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL), []
            )

    def test_rejects_wrong_symlinks_txt_key_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root, symlinks_txt=True)
            with zipfile.ZipFile(bootstrap, "a") as archive:
                archive.writestr(
                    "SYMLINKS.txt",
                    f"{PREFIX}/share/termux-keyring/other.gpg"
                    "\u2190./etc/apt/trusted.gpg.d/custom-prefix-archive.gpg\n",
                )
            errors = gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL)
            joined = "\n".join(errors)
            self.assertIn("symlink points to", joined)

    def test_rejects_official_repository_in_sources_list_d(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root)
            with zipfile.ZipFile(bootstrap, "a") as archive:
                archive.writestr(
                    "etc/apt/sources.list.d/official.list",
                    "deb https://packages-cf.termux.dev/apt/termux-main/ stable main\n",
                )
            errors = gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL)
            joined = "\n".join(errors)
            self.assertIn("official repository", joined)
            self.assertIn("exactly one active entry", joined)

    def test_rejects_sources_line_missing_signed_by(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root)
            with zipfile.ZipFile(bootstrap, "a") as archive:
                archive.writestr(
                    "etc/apt/sources.list",
                    f"deb {URL} stable main\n",
                )
            errors = gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL)
            self.assertTrue(any("exactly match" in error for error in errors))

    def test_accepts_parameter_expanded_package_manager_and_arch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root)
            second_stage = (
                'export TERMUX_PACKAGE_MANAGER="${TERMUX_PACKAGE_MANAGER:-apt}"\n'
                'export TERMUX_PACKAGE_ARCH="${TERMUX_PACKAGE_ARCH:-aarch64}"\n'
            )
            with zipfile.ZipFile(bootstrap, "a") as archive:
                archive.writestr(
                    "etc/termux-bootstrap/second-stage/termux-bootstrap-second-stage.sh",
                    second_stage,
                )
            self.assertEqual(
                gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL), []
            )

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
                _symlink_entry(
                    archive,
                    "etc/apt/trusted.gpg.d/custom-prefix-archive.gpg",
                    f"{PREFIX}/share/termux-keyring/custom-prefix-archive.gpg",
                )
                archive.writestr(
                    "etc/termux-bootstrap/second-stage/termux-bootstrap-second-stage.sh",
                    'export TERMUX_PACKAGE_MANAGER="@TERMUX_PACKAGE_MANAGER@"\n',
                )
            errors = gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL)
            joined = "\n".join(errors)
            self.assertIn("does not match the committed", joined)
            self.assertIn("Unsubstituted bootstrap placeholder", joined)
            self.assertIn("TERMUX_PACKAGE_ARCH=aarch64", joined)

    def test_rejects_wrong_key_symlink_target_and_regular_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bootstrap, keyring = build_bootstrap(root)
            with zipfile.ZipFile(bootstrap, "a") as archive:
                _symlink_entry(
                    archive,
                    "etc/apt/trusted.gpg.d/custom-prefix-archive.gpg",
                    f"{PREFIX}/share/termux-keyring/other.gpg",
                )
            errors = gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL)
            self.assertTrue(any("symlink points to" in error for error in errors))

            with zipfile.ZipFile(bootstrap, "a") as archive:
                archive.writestr(
                    "etc/apt/trusted.gpg.d/custom-prefix-archive.gpg",
                    b"not-the-key",
                )
            errors = gate.bootstrap_errors(bootstrap, keyring=keyring, repo_url=URL)
            joined = "\n".join(errors)
            self.assertTrue(any("trusted keyring file does not match" in error for error in errors))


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

    def test_parses_utf16le_manifest_package_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            apk = root / "app.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr(
                    "AndroidManifest.xml", "com.termux.dev".encode("utf-16le")
                )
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
    def _evidence(
        self, root: Path, *, epoch_package: str | None = None, **overrides
    ) -> tuple[Path, Path, bytes, Path]:
        evidence = root / "evidence"
        apt_root = evidence / "staging" / "apt"
        dists = apt_root / "dists" / "stable"
        binary = dists / "main" / "binary-aarch64"
        binary.mkdir(parents=True)
        keyring = root / "keyring.gpg"
        keyring.write_bytes(b"key")
        archives = []
        stanzas = []
        for name in gate.REQUIRED_PACKAGES:
            filename = f"{name}_1.0_aarch64.deb"
            if name == epoch_package:
                filename = f"{name}_1%3A1.0_aarch64.deb"
                pool_name = f"{name}_1_1.0_aarch64.deb"
            else:
                pool_name = filename
            pool_path = f"pool/main/{name}/{pool_name}"
            digest = hashlib.sha256(name.encode()).hexdigest()
            size = 100 + len(name)
            archives.append({
                "archive": filename,
                "package": name,
                "version": "1.0",
                "architecture": "aarch64",
                "pool_path": pool_path,
                "size": size,
                "sha256": digest,
            })
            stanzas.append(
                f"Package: {name}\nVersion: 1.0\nArchitecture: aarch64\n"
                f"Filename: {pool_path}\nSize: {size}\nSHA256: {digest}"
            )
        packages = ("\n\n".join(stanzas) + "\n").encode()
        packages_gz = gzip.compress(packages, mtime=0)
        (binary / "Packages").write_bytes(packages)
        (binary / "Packages.gz").write_bytes(packages_gz)
        release = build_release(
            {
                "main/binary-aarch64/Packages": packages,
                "main/binary-aarch64/Packages.gz": packages_gz,
            },
            origin="Termux Custom Prefix",
            label="Custom",
            suite="stable",
            component="main",
            architecture="aarch64",
            description="test",
            date="Mon, 14 Dec 2026 12:00:00 GMT",
        )
        (dists / "Release").write_bytes(release)
        inrelease = dists / "InRelease"
        inrelease.write_text("signed-inrelease-placeholder")
        manifest = {
            "repository_url": URL,
            "suite": "stable",
            "component": "main",
            "architecture": "aarch64",
            "prefix": PREFIX,
            "commit": COMMIT,
            "source_ref": SOURCE_REF,
            "archives": archives,
        }
        manifest.update(overrides)
        (apt_root / "manifest.json").write_text(json.dumps(manifest))
        return evidence, keyring, release, inrelease

    def test_accepts_matching_nested_evidence_and_verifies_signature(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence, keyring, release, inrelease = self._evidence(Path(temp))
            with mock.patch.object(
                gate, "gpg_decrypt", return_value=(release, None)
            ) as decrypt:
                self.assertEqual(gate.apt_evidence_errors(
                    evidence, keyring=keyring, repo_url=URL,
                    expected_commit=COMMIT, expected_source_ref=SOURCE_REF,
                ), [])
            decrypt.assert_called_once_with(keyring, inrelease)

    def test_accepts_epoch_normalized_pool_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence, keyring, release, _ = self._evidence(
                Path(temp), epoch_package="cmake"
            )
            with mock.patch.object(
                gate, "gpg_decrypt", return_value=(release, None)
            ):
                self.assertEqual(gate.apt_evidence_errors(
                    evidence, keyring=keyring, repo_url=URL,
                    expected_commit=COMMIT, expected_source_ref=SOURCE_REF,
                ), [])

    def test_signature_failure_is_reported_without_raising(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence, keyring, _, _ = self._evidence(Path(temp))
            with mock.patch.object(
                gate, "gpg_decrypt", return_value=(None, "bad signature")
            ):
                errors = gate.apt_evidence_errors(
                    evidence, keyring=keyring, repo_url=URL,
                    expected_commit=COMMIT, expected_source_ref=SOURCE_REF,
                )
            self.assertTrue(any("bad signature" in error for error in errors))

    def test_rejects_wrong_suite_architecture_prefix_and_repository_url(self):
        cases = (
            ("suite", "testing", "APT manifest suite is"),
            ("architecture", "arm64", "APT manifest architecture is"),
            ("prefix", "/data/data/com.termux/files/usr", "APT manifest prefix is"),
            ("repository_url", "https://example.invalid/apt", "APT manifest repository_url is"),
        )
        for field, value, expected in cases:
            with self.subTest(field=field):
                with tempfile.TemporaryDirectory() as temp:
                    evidence, keyring, release, _ = self._evidence(
                        Path(temp), **{field: value}
                    )
                    with mock.patch.object(
                        gate, "gpg_decrypt", return_value=(release, None)
                    ):
                        errors = gate.apt_evidence_errors(
                            evidence, keyring=keyring, repo_url=URL,
                            expected_commit=COMMIT, expected_source_ref=SOURCE_REF,
                        )
                    self.assertTrue(
                        any(expected in error for error in errors),
                        f"missing {expected!r} in {errors}",
                    )

    def test_rejects_missing_inrelease(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence, keyring, _, inrelease = self._evidence(Path(temp))
            inrelease.unlink()
            errors = gate.apt_evidence_errors(
                evidence, keyring=keyring, repo_url=URL,
                expected_commit=COMMIT, expected_source_ref=SOURCE_REF,
            )
            self.assertIn("missing signed InRelease metadata", "\n".join(errors))

    def test_rejects_commit_manifest_index_and_release_drift(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            evidence, keyring, release, inrelease = self._evidence(
                root, commit="d" * 40
            )
            manifest_path = (
                evidence / "staging" / "apt" / "manifest.json"
            )
            manifest = json.loads(manifest_path.read_text())
            manifest["archives"][0]["sha256"] = "f" * 64
            manifest_path.write_text(json.dumps(manifest))
            release_path = inrelease.parent / "Release"
            release_path.write_bytes(release + b"\n")
            with mock.patch.object(
                gate, "gpg_decrypt", return_value=(release, None)
            ):
                errors = gate.apt_evidence_errors(
                    evidence, keyring=keyring, repo_url=URL,
                    expected_commit=COMMIT, expected_source_ref=SOURCE_REF,
                )
            joined = "\n".join(errors)
            self.assertIn("commit is", joined)
            self.assertIn("does not match the signed InRelease cleartext", joined)
            self.assertIn("disagrees with signed Packages", joined)

    def test_rejects_missing_required_package_and_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            evidence, keyring, release, _ = self._evidence(root)
            packages_path = (
                evidence / "staging" / "apt" / "dists" / "stable"
                / "main" / "binary-aarch64" / "Packages"
            )
            text = packages_path.read_text()
            packages_path.write_text(text.replace("Package: cmake\n", "Package: cmake-other\n"))
            with mock.patch.object(
                gate, "gpg_decrypt", return_value=(release, None)
            ):
                errors = gate.apt_evidence_errors(
                    evidence, keyring=keyring, repo_url=URL,
                    expected_commit=COMMIT, expected_source_ref=SOURCE_REF,
                )
            joined = "\n".join(errors)
            self.assertIn("does not provide required package: cmake", joined)
            self.assertIn("Release size mismatch", joined)


class DeviceTests(unittest.TestCase):
    def _report(self, root: Path, **overrides) -> Path:
        checks = {
            "apt_update": True,
            "apt_check": True,
            "installed_packages": True,
            "binaries_executed": True,
            "upgrade_attempted": True,
            "genuine_upgrade": True,
            "paths_in_custom_prefix": True,
            "no_official_repository": True,
            "device_test_pass": True,
        }
        report = {
            "result": "PASS",
            "app_package": "com.termux.dev",
            "prefix": PREFIX,
            "commit": COMMIT,
            "apk_sha256": "d" * 64,
            "device": {"ro.product.cpu.abilist": "arm64-v8a,armeabi-v7a,armeabi"},
            "checks": checks,
        }
        report.update(overrides)
        path = root / "device-report.json"
        path.write_text(json.dumps(report))
        return path

    def test_accepts_complete_report(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._report(Path(temp))
            self.assertEqual(gate.device_errors(
                path,
                require=True,
                expected_apk_sha256="d" * 64,
                expected_commit=COMMIT,
            ), [])

    def test_rejects_missing_genuine_upgrade_proof(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._report(Path(temp))
            data = json.loads(path.read_text())
            del data["checks"]["genuine_upgrade"]
            path.write_text(json.dumps(data))
            errors = gate.device_errors(path, require=True)
            self.assertIn(
                "Device proof check did not pass: genuine_upgrade",
                "\n".join(errors),
            )

    def test_rejects_failed_check(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._report(Path(temp))
            data = json.loads(path.read_text())
            data["checks"]["upgrade_attempted"] = False
            path.write_text(json.dumps(data))
            errors = gate.device_errors(path, require=True)
            self.assertIn("upgrade_attempted", "\n".join(errors))

    def test_rejects_report_for_different_apk_or_commit(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._report(Path(temp))
            errors = gate.device_errors(
                path,
                require=True,
                expected_apk_sha256="e" * 64,
                expected_commit="f" * 40,
            )
            joined = "\n".join(errors)
            self.assertIn("apk_sha256", joined)
            self.assertIn("expected commit", joined)

    def test_rejects_non_arm64_device_abi(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._report(
                Path(temp),
                device={"ro.product.cpu.abilist": "x86_64,armeabi-v7a,armeabi"},
            )
            errors = gate.device_errors(path, require=True)
            self.assertIn("ARM64/aarch64 ABI", "\n".join(errors))

    def test_requires_evidence_when_requested_and_rejects_explicit_missing_path(self):
        self.assertTrue(gate.device_errors(None, require=True))
        self.assertEqual(gate.device_errors(None, require=False), [])
        self.assertTrue(gate.device_errors(Path("missing.json"), require=False))


if __name__ == "__main__":
    unittest.main()
