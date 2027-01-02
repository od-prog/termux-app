#!/usr/bin/env python3
"""Prepare a CI-only Termux side-by-side build without changing tracked source files."""
from pathlib import Path
import re

from repair_custom_prefix_bootstrap_arch import (
    repair_bootstrap,
    sha256_file,
    update_sha256_file,
)

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"

def replace_once(path: Path, old: str, new: str) -> None:
    data = path.read_text()
    count = data.count(old)
    if count != 1:
        raise SystemExit(f"Expected exactly one occurrence in {path.relative_to(ROOT)}; found {count}: {old!r}")
    path.write_text(data.replace(old, new, 1))


def replace_expected(path: Path, old: str, new: str, expected: int) -> None:
    data = path.read_text()
    count = data.count(old)
    if count != expected:
        raise SystemExit(f"Expected {expected} occurrences in {path.relative_to(ROOT)}; found {count}: {old!r}")
    path.write_text(data.replace(old, new))

# Keep the Java namespace/package (com.termux) unchanged. Only Android's install identity
# and Termux's runtime package/prefix identity are changed for this isolated test build.
gradle = APP / "build.gradle"
replace_once(
    gradle,
    '    defaultConfig {\n        minSdkVersion',
    '    defaultConfig {\n        applicationId "com.termux.dev"\n        minSdkVersion',
)
replace_once(
    gradle,
    'manifestPlaceholders.TERMUX_PACKAGE_NAME = "com.termux"',
    'manifestPlaceholders.TERMUX_PACKAGE_NAME = "com.termux.dev"',
)
# Keep the commercial CZ display name in isolated custom-prefix CI builds.
if len(re.findall(r'(?m)^[ \t]*manifestPlaceholders\.TERMUX_APP_NAME = "CZ"[ \t]*$', gradle.read_text())) != 1:
    raise SystemExit("Expected exactly one CZ Android display-name placeholder")
replace_once(
    gradle,
    "include 'x86', 'x86_64', 'armeabi-v7a', 'arm64-v8a'",
    "include 'arm64-v8a'",
)

# The custom-prefix bootstrap is built in the preceding job step. Do not let the
# normal upstream download/checksum task overwrite it with com.termux archives.
data = gradle.read_text()
pattern = re.compile(r'task downloadBootstraps\(\) \{.*?\n\}\n\nafterEvaluate \{', re.S)
replacement = '''task downloadBootstraps() {
    doLast {
        def customBootstrap = new File(projectDir, "src/main/cpp/bootstrap-aarch64.zip")
        if (!customBootstrap.isFile() || customBootstrap.length() == 0) {
            throw new GradleException("Missing custom-prefix ARM64 bootstrap: " + customBootstrap)
        }
        logger.lifecycle("Using custom-prefix bootstrap: " + customBootstrap)
    }
}

afterEvaluate {'''
data, count = pattern.subn(replacement, data, count=1)
if count != 1:
    raise SystemExit("Could not safely replace the upstream downloadBootstraps task")
gradle.write_text(data)

# TermuxConstants controls app-private paths, permissions and provider names.
constants = ROOT / "termux-shared/src/main/java/com/termux/shared/termux/TermuxConstants.java"
replace_once(
    constants,
    'public static final String TERMUX_PACKAGE_NAME = "com.termux";',
    'public static final String TERMUX_PACKAGE_NAME = "com.termux.dev";',
)

# Resource entities drive manifest labels and runtime diagnostics.
app_strings = APP / "src/main/res/values/strings.xml"
replace_once(app_strings, '<!ENTITY TERMUX_PACKAGE_NAME "com.termux">', '<!ENTITY TERMUX_PACKAGE_NAME "com.termux.dev">')
if len(re.findall(r'(?m)^[ \t]*<!ENTITY TERMUX_APP_NAME "CZ">[ \t]*$', app_strings.read_text())) != 1:
    raise SystemExit("Expected exactly one CZ app label entity")

shared_strings = ROOT / "termux-shared/src/main/res/values/strings.xml"
replace_once(shared_strings, '<!ENTITY TERMUX_PACKAGE_NAME "com.termux">', '<!ENTITY TERMUX_PACKAGE_NAME "com.termux.dev">')
replace_once(shared_strings, '<!ENTITY TERMUX_PREFIX_DIR_PATH "/data/data/com.termux/files/usr">',
              '<!ENTITY TERMUX_PREFIX_DIR_PATH "/data/data/com.termux.dev/files/usr">')

# Android static shortcuts do not support manifest placeholders for targetPackage.
shortcuts = APP / "src/main/res/xml/shortcuts.xml"
replace_expected(shortcuts, 'android:targetPackage="com.termux"', 'android:targetPackage="com.termux.dev"', 3)
replace_once(shortcuts, 'android:name="com.termux.app.failsafe_session"',
              'android:name="com.termux.dev.app.failsafe_session"')

# The app's private preference file is package-derived too.
for path in (APP / "src/main/res").rglob("*.xml"):
    original = path.read_text()
    updated = original.replace("com.termux_preferences", "com.termux.dev_preferences")
    if updated != original:
        path.write_text(updated)

# Record the build contract in the CI workspace for artifact inspection.
(ROOT / "custom-prefix-build-info.txt").write_text(
    "application_id=com.termux.dev\n"
    "termux_package_name=com.termux.dev\n"
    "termux_prefix=/data/data/com.termux.dev/files/usr\n"
    "bootstrap_arch=aarch64\n"
    "bootstrap_source=termux/termux-packages:scripts/build-bootstraps.sh\n"
)

upstream_bootstrap = ROOT.parent / "termux-packages" / "output" / "bootstrap-aarch64.zip"
bootstrap_paths = (APP / "src/main/cpp/bootstrap-aarch64.zip", upstream_bootstrap)
repaired = [path for path in bootstrap_paths if path.is_file() and repair_bootstrap(path)]
if repaired:
    digest = sha256_file(upstream_bootstrap if upstream_bootstrap.is_file() else repaired[0])
    for sha_path in (
        ROOT / "bootstrap-aarch64.sha256",
        ROOT.parent / "termux-packages" / "bootstrap-aarch64.sha256",
    ):
        update_sha256_file(sha_path, digest)

print("Prepared isolated application ID and custom Termux prefix: com.termux.dev")
