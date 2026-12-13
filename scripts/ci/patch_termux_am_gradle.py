#!/usr/bin/env python3
"""Guarded CI patch for the pinned termux-am v0.8.1 build script."""
import sys
from pathlib import Path

GRADLE_PATCH = '''\tpython3 - "$TERMUX_PKG_SRCDIR/build.gradle" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
s = p.read_text(encoding="utf-8")
if s.count("mavenCentral()") != 2 or "maven.aliyun.com/repository/central" in s:
    raise SystemExit("Unexpected pinned TermuxAm Gradle repository configuration")
s = s.replace("mavenCentral()", 'maven { url "https://maven.aliyun.com/repository/central" }\\n        mavenCentral()', 2)
if s.count('maven { url "https://maven.aliyun.com/repository/central" }') != 2:
    raise SystemExit("Mirror/fallback insertion validation failed")
p.write_text(s, encoding="utf-8")
PY
'''

GRADLE_CACHE_RELPATH = "output/.ci-gradle-cache"

RETRY_BLOCK = '''\tgradle_cmd=("$TERMUX_PKG_TMPDIR/gradle/gradle-$_GRADLE_VERSION/bin/gradle" :app:assembleRelease)
\tfor attempt in 1 2 3 4; do
\t\tlog_file="$TERMUX_PKG_TMPDIR/gradle-attempt-$attempt.log"
\t\techo "[termux-am] Gradle attempt $attempt/4"
\t\tif "${gradle_cmd[@]}" >"$log_file" 2>&1; then
\t\t\tcat "$log_file"
\t\t\treturn 0
\t\telse
\t\t\tgradle_status=$?
\t\tfi
\t\tcat "$log_file"
\t\tif ! grep -Eq 'status code (429|5[0-9][0-9])|HTTP (429|5[0-9][0-9])' "$log_file"; then
\t\t\techo "[termux-am] Non-transient Gradle failure; not retrying." >&2
\t\t\treturn "$gradle_status"
\t\tfi
\t\tif [[ "$attempt" -lt 4 ]]; then
\t\t\tdelay=$((10 * (2 ** (attempt - 1))))
\t\t\techo "[termux-am] Transient repository response; retrying in ${delay}s." >&2
\t\t\tsleep "$delay"
\t\tfi
\tdone
\techo "[termux-am] Gradle dependency resolution failed after four attempts." >&2
\treturn 1
'''

def patch_text(source):
    lines = source.splitlines(keepends=True)
    hooks = [i for i, line in enumerate(lines) if "FakeContext.java" in line]
    exports = [i for i, line in enumerate(lines) if line == "\texport ANDROID_HOME\n"]
    gradle = [i for i, line in enumerate(lines) if line.startswith("\t$TERMUX_PKG_TMPDIR/gradle/gradle-")]
    if len(hooks) != 1 or len(exports) != 1 or len(gradle) != 1:
        raise SystemExit("Pinned termux-am build.sh changed; refusing unsafe patch")
    if "GRADLE_USER_HOME=" in source or "gradle_cmd=(" in source:
        raise SystemExit("Gradle patch already applied")
    if gradle[0] + 1 >= len(lines) or lines[gradle[0] + 1].strip() != ":app:assembleRelease":
        raise SystemExit("Pinned Gradle invocation changed; refusing patch")
    lines[hooks[0] + 1:hooks[0] + 1] = [GRADLE_PATCH]
    e = next(i for i, line in enumerate(lines) if line == "\texport ANDROID_HOME\n")
    lines[e + 1:e + 1] = [
        '\texport GRADLE_USER_HOME="$TERMUX_PKGS__BUILD__REPO_ROOT_DIR/' + GRADLE_CACHE_RELPATH + '"\n',
        '\tmkdir -p "$GRADLE_USER_HOME"\n'
    ]
    g = next(i for i, line in enumerate(lines) if line.startswith("\t$TERMUX_PKG_TMPDIR/gradle/gradle-"))
    lines[g:g + 2] = [RETRY_BLOCK]
    result = "".join(lines)
    if "maven.aliyun.com/repository/central" not in result or result.count("gradle_cmd=(") != 1:
        raise SystemExit("Gradle reliability patch validation failed")
    expected_cache = 'GRADLE_USER_HOME="$TERMUX_PKGS__BUILD__REPO_ROOT_DIR/' + GRADLE_CACHE_RELPATH + '"'
    if expected_cache not in result:
        raise SystemExit("Gradle cache path is not under the AppArmor-allowed output directory")
    if 'REPO_ROOT_DIR/.ci-gradle-cache' in result:
        raise SystemExit("Gradle cache must not be written at the mounted checkout root")
    if 'mkdir -p "$GRADLE_USER_HOME"' not in result:
        raise SystemExit("Gradle cache directory creation is missing")
    return result

if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: patch_termux_am_gradle.py packages/termux-am/build.sh")
    target = Path(sys.argv[1])
    target.write_text(patch_text(target.read_text(encoding="utf-8")), encoding="utf-8")
    print("Applied termux-am mirror/fallback, bounded retry, and output-directory Gradle cache patch")
