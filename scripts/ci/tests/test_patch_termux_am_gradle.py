import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from patch_termux_am_gradle import patch_text


def upstream_build_sh():
    return '''termux_step_post_get_source() {
\tsed -i'' -E -e "s|\\@TERMUX_PREFIX\\@|\${TERMUX_PREFIX}|g" "$TERMUX_PKG_SRCDIR/am-libexec-packaged"
\tsed -i'' -E -e "s|\\@TERMUX_APP_PACKAGE\\@|\${TERMUX_APP_PACKAGE}|g" "$TERMUX_PKG_SRCDIR/app/src/main/java/com/termux/termuxam/FakeContext.java"
}

termux_step_make() {
\texport ANDROID_HOME
\texport GRADLE_OPTS="-Dorg.gradle.daemon=false -Xmx1536m"
\t$TERMUX_PKG_TMPDIR/gradle/gradle-$_GRADLE_VERSION/bin/gradle \\
\t\t:app:assembleRelease
}
'''


class TermuxAmGradlePatchTests(unittest.TestCase):
    def test_adds_mirror_fallback_persistent_cache_and_retry(self):
        patched = patch_text(upstream_build_sh())
        self.assertIn("maven.aliyun.com/repository/central", patched)
        self.assertIn("mavenCentral()", patched)
        self.assertIn(
            'GRADLE_USER_HOME="$TERMUX_PKGS__BUILD__REPO_ROOT_DIR/output/.ci-gradle-cache"',
            patched,
        )
        self.assertIn('mkdir -p "$GRADLE_USER_HOME"', patched)
        self.assertNotIn('REPO_ROOT_DIR/.ci-gradle-cache"', patched)
        self.assertIn("for attempt in 1 2 3 4; do", patched)
        self.assertIn("status code (429|5[0-9][0-9])", patched)
        self.assertIn('sleep "$delay"', patched)
        self.assertIn(":app:assembleRelease", patched)
        self.assertIn('if "${gradle_cmd[@]}" >"$log_file" 2>&1; then', patched)
        self.assertIn("retrying in ${delay}s.", patched)
        self.assertNotIn("\\${gradle_cmd[@]}", patched)

    def test_refuses_upstream_source_drift(self):
        with self.assertRaises(SystemExit):
            patch_text("termux_step_make() {}")

    def test_refuses_double_patch(self):
        patched = patch_text(upstream_build_sh())
        with self.assertRaises(SystemExit):
            patch_text(patched)


if __name__ == "__main__":
    unittest.main()
