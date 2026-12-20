import unittest
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1] / "install_custom_prefix_packages.sh"
).read_text(encoding="utf-8")


class CustomPrefixInstallerContractTests(unittest.TestCase):
    def test_captures_dpkg_tools_before_restricting_path_and_quarantines_later(self):
        capture = SCRIPT.index('DPKG_BIN=$(command -v dpkg')
        dpkg_path = SCRIPT.index('export PATH="$dpkg_helper_dir:/system/bin"')
        unpack = SCRIPT.index('"$DPKG_BIN" --admindir="$ADMINDIR" --force-architecture')
        configure = SCRIPT.index('"$DPKG_BIN" --admindir="$ADMINDIR" --force-confnew --configure -a')
        before_proof = SCRIPT.index(
            'export PATH="$CUSTOM_PREFIX/bin:$dpkg_helper_dir:/system/bin"\n'
            'proof_before='
        )
        quarantine = SCRIPT.index('log "=== Quarantining official Termux package subtrees ==="')
        restricted_after = SCRIPT.index(
            'export PATH="$CUSTOM_PREFIX/bin:/system/bin"\nproof_after='
        )
        self.assertLess(capture, dpkg_path)
        self.assertLess(dpkg_path, unpack)
        self.assertLess(unpack, configure)
        self.assertLess(configure, before_proof)
        self.assertLess(before_proof, quarantine)
        self.assertLess(quarantine, restricted_after)

    def test_every_selected_archive_package_is_checked_in_dpkg(self):
        self.assertIn('EXPECTED_PACKAGES="$PROOF_DIR/expected-packages.txt"', SCRIPT)
        self.assertIn('"$DPKG_DEB_BIN" --field "$DEBS_DIR/$filename" Package', SCRIPT)
        self.assertIn('done < "$EXPECTED_PACKAGES"', SCRIPT)
        self.assertIn('Selected archive package is missing from dpkg database', SCRIPT)
        self.assertIn('Selected package is not fully installed', SCRIPT)


if __name__ == "__main__":
    unittest.main()
