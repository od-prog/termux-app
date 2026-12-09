import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from patch_upstream_bootstrap import ANCHOR, PATCH, patch_text


class BootstrapCompatibilityPatchTests(unittest.TestCase):
    def test_inserts_initialization_and_exact_path_guard(self):
        source = "# preamble\n" + ANCHOR + "\t\tfi\n"
        result = patch_text(source)
        self.assertIn('TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="$TERMUX_BUILT_PACKAGES_DIRECTORY"', result)
        self.assertIn('!= "/data/data/.built-packages"', result)
        self.assertIn('mkdir -p -- "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"', result)
        self.assertEqual(result.count('rm -f "$TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH"/*'), 1)

    def test_refuses_unexpected_source_shape(self):
        with self.assertRaises(SystemExit):
            patch_text("# changed upstream source\n")

    def test_refuses_already_assigned_variable(self):
        with self.assertRaises(SystemExit):
            patch_text('TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH="/tmp"\n' + ANCHOR)

if __name__ == "__main__":
    unittest.main()
