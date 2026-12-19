import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from patch_upstream_apt_sources import (
    APT_SOURCES_BLOCK,
    KEYRING_ANCHOR,
    PACKAGE_MANAGER_LINE,
    PROPERTIES_ANCHOR,
    patch_apt_sources,
    patch_keyring_install,
    patch_package_manager,
    validate_repository_url,
)


class AptSourcesPatchTests(unittest.TestCase):
    def test_replaces_official_sources_with_signed_custom_repository(self):
        patched = patch_apt_sources(APT_SOURCES_BLOCK, "https://example.test/apt")
        self.assertIn("The custom com.termux.dev repository", patched)
        self.assertIn(
            "deb [signed-by=$TERMUX_PREFIX/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg] "
            "https://example.test/apt stable main",
            patched,
        )
        self.assertNotIn("packages-cf.termux.dev", patched)

    def test_sources_patch_is_idempotent(self):
        once = patch_apt_sources(APT_SOURCES_BLOCK, "https://example.test/apt")
        self.assertEqual(patch_apt_sources(once, "https://example.test/apt"), once)

    def test_refuses_to_patch_changed_upstream_text(self):
        with self.assertRaisesRegex(SystemExit, "apt sources.list anchor"):
            patch_apt_sources("completely different build script\n", "https://example.test/apt")

    def test_refuses_partial_custom_sources_marker(self):
        partial = (
            "# The custom com.termux.dev repository\n"
            "deb https://attacker.test/apt stable main\n"
        )
        with self.assertRaisesRegex(SystemExit, "expected signed"):
            patch_apt_sources(partial, "https://example.test/apt")

    def test_refuses_mixed_custom_and_official_sources(self):
        once = patch_apt_sources(APT_SOURCES_BLOCK, "https://example.test/apt")
        with self.assertRaisesRegex(SystemExit, "official sources block"):
            patch_apt_sources(once + APT_SOURCES_BLOCK, "https://example.test/apt")

    def test_repository_url_rejects_shell_metacharacters(self):
        self.assertEqual(
            validate_repository_url("https://example.test/apt/"),
            "https://example.test/apt",
        )
        for bad in (
            "http://example.test/apt",
            "https://example.test/apt;touch /tmp/x",
            "https://example.test/apt\nfake",
            "https://example.test/apt\"x",
            "https://example.test/apt?x=1",
        ):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(SystemExit, "plain HTTPS URL"):
                    validate_repository_url(bad)


class KeyringPatchTests(unittest.TestCase):
    def test_installs_custom_key_before_symlink_creation(self):
        source = "termux_step_make_install() {\n" + KEYRING_ANCHOR + "\tfor GPG_FILE in *; do :; done\n}\n"
        patched = patch_keyring_install(source)
        key_line = 'install -Dm600 "$TERMUX_PKG_BUILDER_DIR/custom-prefix-archive.gpg"'
        self.assertIn(key_line, patched)
        self.assertLess(patched.index(key_line), patched.index(KEYRING_ANCHOR))
        self.assertEqual(patch_keyring_install(patched), patched)

    def test_refuses_to_patch_changed_keyring_script(self):
        with self.assertRaisesRegex(SystemExit, "keyring anchor"):
            patch_keyring_install("no anchor here\n")


class BootstrapPatchTests(unittest.TestCase):
    def test_defaults_package_manager_to_apt(self):
        patched = patch_package_manager(PROPERTIES_ANCHOR + "next\n")
        self.assertEqual(
            patched,
            PROPERTIES_ANCHOR
            + 'export TERMUX_PACKAGE_MANAGER="${TERMUX_PACKAGE_MANAGER:-apt}"\n'
            + "next\n",
        )

    def test_bootstrap_patch_is_idempotent(self):
        once = patch_package_manager(PROPERTIES_ANCHOR)
        self.assertEqual(patch_package_manager(once), once)

    def test_bootstrap_patch_allows_existing_upstream_references(self):
        source = (
            PROPERTIES_ANCHOR
            + '\tsed -e "s|@TERMUX_PACKAGE_MANAGER@|${TERMUX_PACKAGE_MANAGER}|g"\n'
        )
        patched = patch_package_manager(source)
        self.assertIn(PACKAGE_MANAGER_LINE, patched)
        self.assertEqual(patch_package_manager(patched), patched)

    def test_refuses_to_overwrite_unexpected_package_manager_setting(self):
        with self.assertRaisesRegex(SystemExit, "unexpected text"):
            patch_package_manager(
                PROPERTIES_ANCHOR + 'export TERMUX_PACKAGE_MANAGER="${TERMUX_PACKAGE_MANAGER:-pacman}"\n'
            )

    def test_refuses_missing_bootstrap_anchor(self):
        with self.assertRaisesRegex(SystemExit, "bootstrap package manager anchor"):
            patch_package_manager("unrelated script\n")


if __name__ == "__main__":
    unittest.main()
