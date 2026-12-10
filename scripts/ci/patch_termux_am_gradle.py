#!/usr/bin/env python3
"""Apply guarded Gradle reliability changes to the pinned termux-am package."""
from __future__ import annotations
import sys
from pathlib import Path

GRADLE_PATCH = '''python3 - "$TERMUX_PKG_SRCDIR/build.gradle" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
source = path.read_text(encoding="utf-8")
if source.count("mavenCentral()") != 2:
    raise SystemExit("Expected exactly two Maven Central declarations")
if "maven.aliyun.com/repository/central" in source:
    raise SystemExit("Maven mirror already configured")
source = source.replace("mavenCentral()", 'maven { url "https://maven.aliyun.com/repository/central" }\\\\n        mavenCentral()', 2)
if source.count('maven { url "https://maven.aliyun.com/repository/central" }') != 2:
    raise SystemExit("Maven mirror insertion validation failed")
path.write_text(source, encoding="utf-8")
PY
'''

RETRY_BLOCK = '''\\tgradle_cmd=("$TERMUX_PKG_TMPDIR/gradle/gradle-$_GRADLE_VERSION/bin/gradle" :app:assembleRelease)
\\tfor attempt in 1 2 3 4; do
\\t\\tlog_file="$TERMUX_PKG_TMPDIR/gradle-attempt-$attempt.log"
\\t\\techo "[termux-am] Gradle attempt $attempt/4"
\\t\\tif "\${gradle_cmd[@]}" >"$log_file" 2>&1; then
\\t\\t\\tcat "$log_file"
\\t\\t\\treturn 0
\\t\\telse
\\t\\t\\tgradle_status=$?
\\t\\tfi
\\t\\tcat "$log_file"
\\t\\tif ! grep -Eq 'status code (429|5[0-9][0-9])|HTTP (429|5[0-9][0-9])' "$log_file"; then
\\t\\t\\techo "[termux-am] Non-transient Gradle failure; not retrying." >&2
\\t\\t\\treturn "$gradle_status"
\\t\\tfi
\\t\\tif [[ "$attempt" -lt 4 ]]; then
\\t\\t\\tdelay=$((10 * (2 ** (attempt - 1))))
\\t\\t\\techo "[termux-am] Transient repository response; retrying in \${delay}s." >&2
\\t\\t\\tsleep "$delay"
\\t\\tfi
\\tdone
\\techo "[termux-am] Gradle dependency resolution failed after four attempts." >&2
\\treturn 1
'''

def patch_text(source: str) -> str:
    source_hook = '\\tsed -i\\'\\' -E -e "s|\\\\@TERMUX_APP_PACKAGE\\\\@|$\{TERMUX_APP_PACKAGE}|g" "$TERMUX_PKG_SRCDIR/app/src/main/java/com/termux/termuxam/FakeContext.java"\\n'
    gradle_command = '''\\t$TERMUX_PKG_TMPDIR/gradle/gradle-$_GRADLE_VERSION/bin/gradle \\\\\\n\\t\\t:app:assembleRelease\\n'''
    if source.count(source_hook) != 1 or source.count("\\texport ANDROID_HOME\\n") != 1 or source.count(gradle_command) != 1:
        raise SystemExit("Pinned termux-am build.sh changed; refusing unsafe patch")
    if "GRADLE_USER_HOME=" in source or "gradle_cmd=(" in source:
        raise SystemExit("Gradle reliability patch appears already applied")
    source = source.replace(source_hook, source_hook + GRADLE_PATCH, 1)
    source = source.replace("\\texport ANDROID_HOME\\n",
        '\\texport ANDROID_HOME\\n\\texport GRADLE_USER_HOME="$TERMUX_PKGS__BUILD__REPO_ROOT_DIR/.ci-gradle-cache"\\n\\tmkdir -p "$GRADLE_USER_HOME"\\n', 1)
    source = source.replace(gradle_command, RETRY_BLOCK, 1)
    if source.count("maven.aliyun.com/repository/central") != 1 or source.count("gradle_cmd=(") != 1:
        raise SystemExit("Gradle patch validation failed")
    return source

def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: patch_termux_am_gradle.py path/to/packages/termux-am/build.sh")
    path = Path(sys.argv[1])
    path.write_text(patch_text(path.read_text(encoding="utf-8")), encoding="utf-8")
    print(f"Patched {path}: mirror/fallback, bounded transient retries, persistent Gradle cache")

if __name__ == "__main__":
    main()
