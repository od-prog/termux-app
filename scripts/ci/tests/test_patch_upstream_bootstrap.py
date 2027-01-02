import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from patch_upstream_bootstrap import (
    ANCHOR,
    ARCHIVE_MOVE_ANCHOR,
    BOOTSTRAP_SUBPACKAGE_FILTER_ANCHOR,
    ARCHIVE_MOVE_PATCH,
    EXPECTED_BUILT_PACKAGES_DIRECTORY,
    PATCH,
    TERMUX_EXEC_INSTALL_LICENSE_ANCHOR,
    TERMUX_TOOLS_PRE_CONFIGURE_ANCHOR,
    patch_dash_source,
    patch_libmd_source,
    patch_nano_source,
    patch_termux_exec_prefix,
    patch_termux_tools_env,
    patch_text,
)


def _base_source() -> str:
    return "# preamble\n" + BOOTSTRAP_SUBPACKAGE_FILTER_ANCHOR + ARCHIVE_MOVE_ANCHOR + "\n" + ANCHOR + "# trailing\n"


def _termux_tools_source() -> str:
    return "# preamble\n" + TERMUX_TOOLS_PRE_CONFIGURE_ANCHOR + "# trailing\n"


def _termux_exec_source() -> str:
    return "# preamble\n" + TERMUX_EXEC_INSTALL_LICENSE_ANCHOR + "\tcp LICENSE .\n}\n"


class BootstrapCompatibilityPatchTests(unittest.TestCase):
    def test_inserts_guarded_alias_inside_force_cleanup_block(self):
        result = patch_text(_base_source())
        self.assertIn('TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="${TERMUX_BUILT_PACKAGES_DIRECTORY:-}"', result)
        self.assertIn(f'!= "{EXPECTED_BUILT_PACKAGES_DIRECTORY}"', result)
        self.assertIn('if [[ -L "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH" ]]', result)
        self.assertEqual(result.count('rm -f "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"/*'), 1)
        self.assertTrue(result.index('if [[ $FORCE_BUILD_PACKAGES') < result.index('TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH='))

    def test_redirects_bootstrap_archive_into_output_directory(self):
        result = patch_text(_base_source())
        self.assertIn('mv -f "${BOOTSTRAP_TMPDIR}/bootstrap-${1}.zip" "$TERMUX_BUILT_DEBS_DIRECTORY/"', result)
        self.assertNotIn('mv -f "${BOOTSTRAP_TMPDIR}/bootstrap-${1}.zip" "$TERMUX_PACKAGES_DIRECTORY/"', result)
        self.assertEqual(result.count("Failed to move bootstrap archive"), 1)

    def test_skips_unrequested_dpkg_optional_subpackages(self):
        result = patch_text(_base_source())
        self.assertIn('current_package_name\" == \"dpkg-perl', result)
        self.assertIn('current_package_name\" == \"dpkg-scanpackages', result)
        self.assertIn("Skipping unrequested bootstrap subpackage", result)
        self.assertEqual(result.count("Skipping unrequested bootstrap subpackage"), 1)

    def test_refuses_duplicate_archive_move(self):
        with self.assertRaises(SystemExit):
            patch_text(ARCHIVE_MOVE_ANCHOR + ARCHIVE_MOVE_ANCHOR + ANCHOR)

    def test_refuses_already_redirected_archive(self):
        with self.assertRaises(SystemExit):
            patch_text(ARCHIVE_MOVE_PATCH + ANCHOR)

    def test_runtime_cleanup_removes_files_in_validated_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / ".built-packages"
            target.mkdir()
            marker = target / "existing-package"
            marker.write_text("marker", encoding="utf-8")
            shell_patch = PATCH.replace(EXPECTED_BUILT_PACKAGES_DIRECTORY, str(target))
            env = os.environ.copy()
            env.update({"FORCE_BUILD_PACKAGES": "1", "TERMUX_BUILT_PACKAGES_DIRECTORY": str(target),
                        "TERMUX_BUILT_DEBS_DIRECTORY": str(Path(temp_dir) / "debs")})
            result = subprocess.run(["bash", "-euo", "pipefail", "-c", shell_patch], env=env,
                                     capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(marker.exists())
            self.assertTrue(target.is_dir())

    def test_runtime_guard_rejects_empty_or_unexpected_path(self):
        for configured_path in ("", "/tmp/not-the-build-marker-dir"):
            with self.subTest(configured_path=configured_path):
                env = os.environ.copy()
                env.update({"FORCE_BUILD_PACKAGES": "1", "TERMUX_BUILT_PACKAGES_DIRECTORY": configured_path,
                            "TERMUX_BUILT_DEBS_DIRECTORY": "/tmp/debs"})
                result = subprocess.run(["bash", "-euo", "pipefail", "-c", PATCH], env=env,
                                         capture_output=True, text=True, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Refusing unsafe built-packages cleanup path", result.stderr)

    def test_runtime_guard_rejects_symlinked_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target, elsewhere = root / ".built-packages", root / "elsewhere"
            elsewhere.mkdir()
            target.symlink_to(elsewhere, target_is_directory=True)
            shell_patch = PATCH.replace(EXPECTED_BUILT_PACKAGES_DIRECTORY, str(target))
            env = os.environ.copy()
            env.update({"FORCE_BUILD_PACKAGES": "1", "TERMUX_BUILT_PACKAGES_DIRECTORY": str(target),
                        "TERMUX_BUILT_DEBS_DIRECTORY": str(root / "debs")})
            result = subprocess.run(["bash", "-euo", "pipefail", "-c", shell_patch], env=env,
                                     capture_output=True, text=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Refusing symlinked built-packages cleanup directory", result.stderr)

    def test_patch_dash_source_uses_official_release_archive_with_verified_hash(self):
        snapshot_sha = "7cf031480d46e0dd45a42a7c951e482dc850ae63106dc39821350e133d9fe73e"
        release_sha = "26aac476f476cef391c600cb064417d82a5465d8fc7c4fd56158c276e86538c1"
        source = (
            'TERMUX_PKG_SRCURL="https://git.kernel.org/pub/scm/utils/dash/dash.git/snapshot/dash-${TERMUX_PKG_VERSION}.tar.gz"\n'
            f"TERMUX_PKG_SHA256={snapshot_sha}\n"
        )
        result = patch_dash_source(source)
        self.assertIn('TERMUX_PKG_SRCURL="http://gondor.apana.org.au/~herbert/dash/files/dash-${TERMUX_PKG_VERSION}.tar.gz"', result)
        self.assertIn(f"TERMUX_PKG_SHA256={release_sha}", result)
        self.assertNotIn(snapshot_sha, result)

    def test_patch_dash_source_refuses_checksum_drift(self):
        source = (
            'TERMUX_PKG_SRCURL="https://git.kernel.org/pub/scm/utils/dash/dash.git/snapshot/dash-${TERMUX_PKG_VERSION}.tar.gz"\n'
            "TERMUX_PKG_SHA256=" + "0" * 64 + "\n"
        )
        with self.assertRaises(SystemExit):
            patch_dash_source(source)

    def test_patch_dash_source_refuses_unexpected_source(self):
        with self.assertRaises(SystemExit):
            patch_dash_source('TERMUX_PKG_SRCURL="https://example.com/dash.tar.gz"\n')

    def test_patch_libmd_source_uses_debian_mirror_with_unchanged_hash(self):
        source = (
            'TERMUX_PKG_SRCURL="https://archive.hadrons.org/software/libmd/libmd-${TERMUX_PKG_VERSION}.tar.xz"\n'
            "TERMUX_PKG_SHA256=fc0f1eb6b6766470326f2c014693809190e67dba84274a6fbae9d4912d066706\n"
        )
        result = patch_libmd_source(source)
        self.assertIn(
            'TERMUX_PKG_SRCURL="https://deb.debian.org/debian/pool/main/libm/libmd/libmd_${TERMUX_PKG_VERSION}.orig.tar.xz"',
            result,
        )
        self.assertIn("TERMUX_PKG_SHA256=fc0f1eb6b6766470326f2c014693809190e67dba84274a6fbae9d4912d066706", result)

    def test_patch_libmd_source_refuses_checksum_drift_or_already_applied_source(self):
        with self.assertRaises(SystemExit):
            patch_libmd_source(
                'TERMUX_PKG_SRCURL="https://archive.hadrons.org/software/libmd/libmd-${TERMUX_PKG_VERSION}.tar.xz"\n'
                "TERMUX_PKG_SHA256=" + "0" * 64 + "\n"
            )
        with self.assertRaises(SystemExit):
            patch_libmd_source(
                'TERMUX_PKG_SRCURL="https://deb.debian.org/debian/pool/main/libm/libmd/libmd_${TERMUX_PKG_VERSION}.orig.tar.xz"\n'
                "TERMUX_PKG_SHA256=fc0f1eb6b6766470326f2c014693809190e67dba84274a6fbae9d4912d066706\n"
            )

    def test_patch_nano_source_uses_canonical_gnu_ftp(self):
        for host in ("nano-editor.org", "www.nano-editor.org"):
            with self.subTest(host=host):
                result = patch_nano_source(
                    f'TERMUX_PKG_SRCURL="https://{host}/dist/latest/nano-9.3.tar.xz"\n'
                )
                self.assertIn('TERMUX_PKG_SRCURL="https://ftp.gnu.org/gnu/nano/nano-9.3.tar.xz"', result)
                self.assertNotIn("nano-editor.org", result)

    def test_patch_nano_source_refuses_unexpected_source(self):
        with self.assertRaises(SystemExit):
            patch_nano_source('TERMUX_PKG_SRCURL="https://example.com/nano-9.3.tar.xz"\n')

    def test_termux_tools_exports_custom_prefix_environment(self):
        result = patch_termux_tools_env(_termux_tools_source())
        for marker in (
            'export TERMUX_APP_PACKAGE="$TERMUX_APP__PACKAGE_NAME"',
            'export TERMUX_BASE_DIR="$TERMUX__ROOTFS"',
            'export TERMUX_CACHE_DIR="$TERMUX__CACHE_DIR"',
            'export TERMUX_ANDROID_HOME="$TERMUX__HOME"',
            "export TERMUX_PREFIX",
        ):
            self.assertIn(marker, result)
        self.assertEqual(result.count("export TERMUX_PREFIX"), 1)
        self.assertIn("autoreconf -vfi", result)

    def test_termux_tools_refuses_missing_pre_configure_block(self):
        with self.assertRaises(SystemExit):
            patch_termux_tools_env("# changed upstream source\n")

    def test_termux_tools_refuses_already_exported_environment(self):
        with self.assertRaises(SystemExit):
            patch_termux_tools_env(
                TERMUX_TOOLS_PRE_CONFIGURE_ANCHOR
                + 'export TERMUX_APP_PACKAGE="$TERMUX_APP__PACKAGE_NAME"\n'
            )

    def test_termux_exec_adds_source_prefix_rewrite(self):
        result = patch_termux_exec_prefix(_termux_exec_source())
        self.assertIn("termux_step_post_get_source() {", result)
        self.assertIn('s|/data/data/com.termux/files/usr|$TERMUX_PREFIX|g', result)
        self.assertIn("termux_step_install_license() {", result)
        self.assertEqual(result.count("termux_step_install_license() {"), 1)

    def test_termux_exec_refuses_missing_install_license_block(self):
        with self.assertRaises(SystemExit):
            patch_termux_exec_prefix("# changed upstream source\n")

    def test_termux_exec_refuses_already_patched_source(self):
        with self.assertRaises(SystemExit):
            patch_termux_exec_prefix("termux_step_post_get_source() {\n}\n" + TERMUX_EXEC_INSTALL_LICENSE_ANCHOR)

    def test_refuses_unexpected_source_shape(self):
        with self.assertRaises(SystemExit):
            patch_text("# changed upstream source\n")

    def test_refuses_already_assigned_variable(self):
        with self.assertRaises(SystemExit):
            patch_text(ARCHIVE_MOVE_ANCHOR + 'TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="/tmp"\n' + ANCHOR)


if __name__ == "__main__":
    unittest.main()
