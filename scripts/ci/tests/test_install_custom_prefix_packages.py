import unittest
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1] / "install_custom_prefix_packages.sh"
).read_text(encoding="utf-8")


class CustomPrefixInstallerContractTests(unittest.TestCase):
    def test_captures_dpkg_tools_before_restricting_path_and_quarantines_later(self):
        capture = SCRIPT.index('DPKG_BIN=$(command -v dpkg')
        path_restriction = SCRIPT.index('export PATH="$CUSTOM_PREFIX/bin:/system/bin"')
        unpack = SCRIPT.index('"$DPKG_BIN" --admindir="$ADMINDIR" --force-architecture')
        configure = SCRIPT.index('"$DPKG_BIN" --admindir="$ADMINDIR" --force-confnew --configure -a')
        quarantine = SCRIPT.index('log "=== Quarantining official Termux package subtrees ==="')
        self.assertLess(capture, path_restriction)
        self.assertLess(path_restriction, unpack)
        self.assertLess(unpack, configure)
        self.assertLess(configure, quarantine)

    def test_every_selected_archive_package_is_checked_in_dpkg(self):
        self.assertIn('EXPECTED_PACKAGES="$PROOF_DIR/expected-packages.txt"', SCRIPT)
        self.assertIn('"$DPKG_DEB_BIN" --field "$DEBS_DIR/$filename" Package', SCRIPT)
        self.assertIn('done < "$EXPECTED_PACKAGES"', SCRIPT)
        self.assertIn('Selected archive package is missing from dpkg database', SCRIPT)
        self.assertIn('Selected package is not fully installed', SCRIPT)


if __name__ == "__main__":
    unittest.main()
