import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from patch_upstream_git_clone_retry import patch_text


def upstream_source():
    return '''termux_git_clone_src() {
\tlocal TMP_CHECKOUT="$TERMUX_PKG_CACHEDIR/tmp-checkout"
\tlocal TMP_CHECKOUT_VERSION="$TERMUX_PKG_CACHEDIR/tmp-checkout-version"
\tlocal termux_pkg_srcurl="${TERMUX_PKG_SRCURL:4}"
\tlocal -a termux_pkg_branch_flags=()
\t\trm -rf "$TMP_CHECKOUT"
\t\tgit clone \\
\t\t\t--depth 1 \\
\t\t\t"${termux_pkg_branch_flags[@]}" \\
\t\t\t"$termux_pkg_srcurl" \\
\t\t\t"$TMP_CHECKOUT"
}
'''


class GitCloneRetryPatchTests(unittest.TestCase):
    def test_adds_four_bounded_attempts_and_backoff(self):
        patched = patch_text(upstream_source())
        self.assertIn("local clone_max_attempts=4", patched)
        self.assertIn("local clone_delay=2", patched)
        self.assertIn("clone_delay=$((clone_delay * 2))", patched)
        self.assertIn("Transient Git source-fetch failure", patched)
        self.assertIn("HTTP (429|500|502|503|504)", patched)
        self.assertIn('return "$clone_status"', patched)
        self.assertIn('"$termux_pkg_srcurl"', patched)
        self.assertIn('"$TMP_CHECKOUT"', patched)

    def test_does_not_retry_permanent_git_errors(self):
        patched = patch_text(upstream_source())
        self.assertIn("if (( clone_attempt >= clone_max_attempts )) || ! grep -Eiq", patched)
        self.assertIn("return \"$clone_status\"", patched)

    def test_refuses_upstream_source_drift(self):
        with self.assertRaises(SystemExit):
            patch_text("termux_git_clone_src() {}")

    def test_refuses_double_patch(self):
        patched = patch_text(upstream_source())
        with self.assertRaises(SystemExit):
            patch_text(patched)


if __name__ == "__main__":
    unittest.main()
