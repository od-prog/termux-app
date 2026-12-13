#!/data/data/com.termux.dev/files/usr/bin/sh
# Install only the verified git archive into the com.termux.dev prefix on a
# phone.  This is intentionally narrower than the CI proof: it uses the real
# custom-prefix dpkg database, does not quarantine anything, and does not
# touch the official com.termux prefix.
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PREFIX=${PREFIX:-/data/data/com.termux.dev/files/usr}
PROOF_DIR=${PROOF_DIR:-$HOME/git-on-device-proof}
. "$SCRIPT_DIR/target.env"

DEB="$SCRIPT_DIR/$TARGET_DEB"
LOG="$PROOF_DIR/install.log"
mkdir -p "$PROOF_DIR"
: > "$LOG"
exec 3>&1
exec >>"$LOG" 2>&1

finish() {
    status=$?
    exec 1>&3 2>&3
    echo "===== git on-device installation log ====="
    cat "$LOG" 2>/dev/null || true
    exit "$status"
}
trap finish EXIT

log() {
    printf '%s\n' "$*"
}

fail() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

EXPECTED_PREFIX=/data/data/com.termux.dev/files/usr
[ "$PREFIX" = "$EXPECTED_PREFIX" ] || fail "Refusing non-custom prefix: $PREFIX"
unset GIT_EXEC_PATH
export PREFIX

[ "$TARGET_PACKAGE" = "git" ] || fail "This on-device installer supports only the Git proof"
case "$TARGET_DEB" in
    ""|*/*|.|..) fail "Unsafe target archive filename: $TARGET_DEB" ;;
    *.deb) ;;
    *) fail "Target archive is not a .deb: $TARGET_DEB" ;;
esac

case "$TARGET_SHA256" in
    ""|*[!0-9a-f]*) fail "TARGET_SHA256 is missing or malformed" ;;
esac
[ "${#TARGET_SHA256}" -eq 64 ] || fail "TARGET_SHA256 must contain exactly 64 hex characters"

log "date: $(date -u 2>/dev/null || true)"
log "target: $TARGET_PACKAGE $TARGET_DEB"
log "prefix: $PREFIX"
log "proof dir: $PROOF_DIR"
log "id: $(id 2>/dev/null || true)"
log "uname: $(uname -a 2>/dev/null || true)"

[ "$(dpkg --print-architecture)" = "aarch64" ] || fail "dpkg architecture is not aarch64"
[ -f "$DEB" ] || fail "Missing archive: $DEB"
[ -f "$SCRIPT_DIR/dependencies.tsv" ] || fail "Missing dependencies.tsv"
[ -f "$SCRIPT_DIR/SHA256SUMS.target" ] || fail "Missing SHA256SUMS.target"
expected_manifest_line="$TARGET_SHA256  $TARGET_DEB"
actual_manifest_line=$(cat "$SCRIPT_DIR/SHA256SUMS.target")
[ "$actual_manifest_line" = "$expected_manifest_line" ] || fail "SHA256SUMS.target does not match target.env"
[ -w "$PREFIX" ] || fail "Custom prefix is not writable: $PREFIX"
[ -w "$PREFIX/var/lib/dpkg/status" ] || fail "dpkg status is not writable"

log "=== Verify archive checksum ==="
actual_sha256=""
if command -v sha256sum >/dev/null 2>&1; then
    hash_line=$(sha256sum "$DEB")
    actual_sha256=${hash_line%% *}
elif command -v openssl >/dev/null 2>&1; then
    hash_line=$(openssl dgst -sha256 "$DEB")
    actual_sha256=${hash_line##* }
elif command -v toybox >/dev/null 2>&1; then
    hash_line=$(toybox sha256sum "$DEB")
    actual_sha256=${hash_line%% *}
fi
[ "$actual_sha256" = "$TARGET_SHA256" ] || fail "Archive checksum mismatch: expected $TARGET_SHA256, found ${actual_sha256:-NO SHA256 TOOL}"

log "=== Verify package identity ==="
test "$(dpkg-deb --field "$DEB" Package)" = "git" || fail "Archive is not git"
test "$(dpkg-deb --field "$DEB" Architecture)" = "aarch64" || fail "Archive is not aarch64"
test "$(dpkg-deb --field "$DEB" Version)" = "$TARGET_VERSION" || fail "Archive version mismatch"

if dpkg-query -W -f='${db:Status-Abbrev}' git 2>/dev/null | grep -q '^ii'; then
    fail "git is already installed; refusing to overwrite it"
fi
if [ -e "$PREFIX/bin/git" ] || [ -L "$PREFIX/bin/git" ]; then
    fail "A git executable already exists: $PREFIX/bin/git"
fi

log "=== Verify installed dependency packages ==="
while IFS="$(printf '\t')" read -r package version; do
    status=$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)
    installed=$(dpkg-query -W -f='${Version}' "$package" 2>/dev/null || true)
    if [ "$status" != "install ok installed" ]; then
        fail "Missing dependency package: $package (status: ${status:-NOT INSTALLED})"
    fi
    if [ "$installed" != "$version" ]; then
        log "NOTE: $package is $installed; audited closure used $version"
    fi
done < "$SCRIPT_DIR/dependencies.tsv"

log "=== dpkg database health before install ==="
dpkg --audit

force_not_root=""
if dpkg --force-help 2>/dev/null | grep -q 'not-root'; then
    force_not_root="--force-not-root"
fi

log "=== Simulate install for dependency resolution ==="
dpkg $force_not_root --no-act -i "$DEB"

log "=== Back up dpkg state ==="
cp "$PREFIX/var/lib/dpkg/status" "$PROOF_DIR/status.before"
dpkg-query -W -f='${binary:Package}\t${Version}\n' > "$PROOF_DIR/packages.before.tsv"

log "=== Install git only ==="
dpkg $force_not_root --force-confnew -i "$DEB"

log "=== Verify installed git ==="
dpkg-query -W -f='${Package}\t${Version}\t${Status}\n' git
export PATH="$PREFIX/bin:/system/bin:$PATH"
git_bin=$(command -v git)
test "$git_bin" = "$PREFIX/bin/git" || fail "git resolves outside the custom prefix: $git_bin"
git_version=$(git --version)
unset GIT_EXEC_PATH
compiled_git_exec_path=$(git --exec-path)
test "$compiled_git_exec_path" = "$PREFIX/libexec/git-core" \
    || fail "Git compiled-in exec path is outside the custom prefix: $compiled_git_exec_path"
test -d "$compiled_git_exec_path" || fail "Git exec directory is missing: $compiled_git_exec_path"
export GIT_EXEC_PATH="$PREFIX/libexec/git-core"
git_exec_path=$(git --exec-path)
log "git path: $git_bin"
log "git version: $git_version"
log "git compiled-in exec path: $compiled_git_exec_path"
log "git effective exec path: $git_exec_path"

log "=== Functional repository test ==="
work="$PROOF_DIR/repo-parent"
rm -rf "$work"
mkdir -p "$work"
cd "$work"
git init --initial-branch=main repo
cd repo
git config user.name "Custom Prefix On-Device Proof"
git config user.email "custom-prefix-proof@example.invalid"
printf 'on-device custom-prefix proof\n' > README.md
git add README.md
git -c commit.gpgsign=false commit -m "prove custom-prefix git installation on device"
commit=$(git rev-parse HEAD)
git fsck --full
status=$(git status --porcelain)
test -z "$status" || fail "Repository is not clean after commit"

{
    printf 'target_package=%s\n' "$TARGET_PACKAGE"
    printf 'deb=%s\n' "$TARGET_DEB"
    printf 'deb_sha256=%s\n' "$TARGET_SHA256"
    printf 'prefix=%s\n' "$PREFIX"
    printf 'git_path=%s\n' "$git_bin"
    printf 'git_version=%s\n' "$git_version"
    printf 'git_exec_path=%s\n' "$git_exec_path"
    printf 'commit=%s\n' "$commit"
    printf 'dpkg_status.before=%s\n' "$PROOF_DIR/status.before"
} > "$PROOF_DIR/result.env"

log "=== On-device git installation proof completed ==="
log "Rollback if needed: dpkg $force_not_root -r git"
