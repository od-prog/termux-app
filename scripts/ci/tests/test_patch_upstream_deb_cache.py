import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from patch_upstream_deb_cache import patch_text


def upstream_build_sh():
    return '''build_package() {

\tlocal return_value

\tlocal TERMUX_ARCH="$1"
\tlocal package_name="$2"

\tlocal build_output

\t# Build package from source
\tcd "$TERMUX_PACKAGES_DIRECTORY"
\techo "[*] Building '$package_name'..."
}
'''


class DebCachePatchTests(unittest.TestCase):
    def test_inserts_guarded_reuse_block(self):
        patched = patch_text(upstream_build_sh())
        self.assertIn('"$TERMUX_BUILT_DEBS_DIRECTORY/.reuse-debs"', patched)
        self.assertIn("find \"$TERMUX_BUILT_DEBS_DIRECTORY\"", patched)
        self.assertIn("dpkg-deb --info", patched)
        self.assertIn("Reusing cached deb(s) for", patched)
        self.assertEqual(patched.count("return 0"), 1)
        self.assertLess(
            patched.index('.reuse-debs'),
            patched.index('echo "[*] Building'),
        )

    def test_refuses_upstream_source_drift(self):
        with self.assertRaises(SystemExit):
            patch_text("build_package() {}\n")

    def test_refuses_double_patch(self):
        patched = patch_text(upstream_build_sh())
        with self.assertRaises(SystemExit):
            patch_text(patched)


if __name__ == "__main__":
    unittest.main()
