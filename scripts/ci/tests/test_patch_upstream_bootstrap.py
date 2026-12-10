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
    ARCHIVE_MOVE_PATCH,
    EXPECTED_BUILT_PACKAGES_DIRECTORY,
    PATCH,
    patch_nano_source,
    patch_text,
)


def _base_source() -> str:
    return "# preamble\n" + ARCHIVE_MOVE_ANCHOR + "\n" + ANCHOR + "# trailing\n"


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

    def test_refuses_unexpected_source_shape(self):
        with self.assertRaises(SystemExit):
            patch_text("# changed upstream source\n")

    def test_refuses_already_assigned_variable(self):
        with self.assertRaises(SystemExit):
            patch_text(ARCHIVE_MOVE_ANCHOR + 'TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="/tmp"\n' + ANCHOR)


if __name__ == "__main__":
    unittest.main()
