#!/system/bin/sh
# Install and exercise a verified custom-prefix package inside termux-docker.
#
# This script is intentionally run with /system/bin/sh from
# /entrypoint_root.sh.  It installs the archives into
# /data/data/com.termux.dev/files/usr, then quarantines the official package
# subtrees and repeats the functional test.  The official opt/aosp tree is
# preserved because termux-docker links /system to it; that tree is the Android
# runtime, not an official Termux package installation.
set -eu

DEBS_DIR=${DEBS_DIR:-/install-debs}
# termux-docker exports PREFIX as the official prefix for its entrypoint, so
# the proof uses a separate variable for the package tree under test.
CUSTOM_PREFIX=${CUSTOM_PREFIX:-/data/data/com.termux.dev/files/usr}
ADMINDIR=${ADMINDIR:-/data/data/com.termux.dev/dpkg}
PROOF_DIR=${PROOF_DIR:-/proof}
TARGET_PACKAGE=${TARGET_PACKAGE:-git}
OFFICIAL_PREFIX=${OFFICIAL_PREFIX:-/data/data/com.termux/files/usr}
NETWORK_TEST=${NETWORK_TEST:-0}

mkdir -p "$PROOF_DIR"
LOG="$PROOF_DIR/install.log"
: > "$LOG"
exec 3>&1
exec >>"$LOG" 2>&1

finish() {
    status=$?
    exec 1>&3 2>&3
    echo "===== custom-prefix installation proof log ====="
    if [ -f "$LOG" ]; then
        /system/bin/cat "$LOG" 2>/dev/null || cat "$LOG" 2>/dev/null || true
    fi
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

[ "$CUSTOM_PREFIX" = "/data/data/com.termux.dev/files/usr" ] \
    || fail "Refusing unexpected custom prefix: $CUSTOM_PREFIX"
[ "$OFFICIAL_PREFIX" = "/data/data/com.termux/files/usr" ] \
    || fail "Refusing unexpected official prefix: $OFFICIAL_PREFIX"
[ "$ADMINDIR" = "/data/data/com.termux.dev/dpkg" ] \
    || fail "Refusing unexpected isolated dpkg admin directory: $ADMINDIR"

log "date: $(date -u 2>/dev/null || true)"
log "target: $TARGET_PACKAGE"
[ "$TARGET_PACKAGE" = "git" ] || fail "This functional proof is Git-specific; unsupported target: $TARGET_PACKAGE"
log "prefix: $CUSTOM_PREFIX"
log "official prefix: $OFFICIAL_PREFIX"
log "system target: $(readlink /system 2>/dev/null || true)"
log "uname: $(uname -a 2>/dev/null || true)"
log "id: $(id 2>/dev/null || true)"

test -d "$DEBS_DIR" || fail "Missing debs directory: $DEBS_DIR"
test -f "$DEBS_DIR/SHA256SUMS.selected" || fail "Missing selected checksums"
test -x "/system/bin/sh" || fail "Missing Android /system/bin/sh"
test -x "/system/bin/linker64" || fail "Missing Android linker64"
DPKG_BIN=$(command -v dpkg 2>/dev/null || true)
DPKG_QUERY_BIN=$(command -v dpkg-query 2>/dev/null || true)
DPKG_DEB_BIN=$(command -v dpkg-deb 2>/dev/null || true)
[ -n "$DPKG_BIN" ] && [ -x "$DPKG_BIN" ] || fail "dpkg is not available"
[ -n "$DPKG_QUERY_BIN" ] && [ -x "$DPKG_QUERY_BIN" ] || fail "dpkg-query is not available"
[ -n "$DPKG_DEB_BIN" ] && [ -x "$DPKG_DEB_BIN" ] || fail "dpkg-deb is not available"
log "dpkg executable: $DPKG_BIN"
log "dpkg-query executable: $DPKG_QUERY_BIN"
log "dpkg-deb executable: $DPKG_DEB_BIN"

log "=== Validate selected archive manifest and coverage ==="
selected_names=" "
EXPECTED_PACKAGES="$PROOF_DIR/expected-packages.txt"
: > "$EXPECTED_PACKAGES"
set --
while IFS=' ' read -r digest filename extra; do
    [ -n "$digest" ] || continue
    [ -z "${extra:-}" ] || fail "Malformed selected checksum entry: $filename"
    [ "${#digest}" -eq 64 ] || fail "Invalid SHA-256 length for $filename"
    case "$digest" in *[!0-9a-f]*) fail "Invalid SHA-256 digest for $filename" ;; esac
    case "$filename" in
        ""|*/*|.|..) fail "Unexpected selected archive filename: $filename" ;;
    esac
    case "$filename" in *.deb) ;; *) fail "Selected archive is not a .deb: $filename" ;; esac
    case "$selected_names" in *" $filename "*) fail "Duplicate selected archive: $filename" ;; esac
    test -f "$DEBS_DIR/$filename" || fail "Selected archive is missing: $filename"
    selected_names="$selected_names$filename "
    package_name=$("$DPKG_DEB_BIN" --field "$DEBS_DIR/$filename" Package)
    case "$package_name" in ""|*[!a-z0-9+.-]*) fail "Invalid package name in $filename: $package_name" ;; esac
    printf '%s\n' "$package_name" >> "$EXPECTED_PACKAGES"
    set -- "$@" "$DEBS_DIR/$filename"
done < "$DEBS_DIR/SHA256SUMS.selected"
[ "$#" -gt 0 ] || fail "Selected checksum manifest contains no archives"

for deb in "$DEBS_DIR"/*.deb; do
    [ -f "$deb" ] || continue
    filename=${deb##*/}
    case "$selected_names" in
        *" $filename "*) ;;
        *) fail "Unlisted .deb would otherwise be installed: $filename" ;;
    esac
done

log "=== Verifying selected archive checksums ==="
(cd "$DEBS_DIR" && sha256sum -c SHA256SUMS.selected)

log "=== Preparing isolated dpkg database ==="
rm -rf "$ADMINDIR"
mkdir -p "$ADMINDIR/info" "$ADMINDIR/updates" "$ADMINDIR/triggers" "$CUSTOM_PREFIX"
: > "$ADMINDIR/status"
: > "$ADMINDIR/diversions"
: > "$ADMINDIR/statoverride"
: > "$ADMINDIR/available"

# Maintainer scripts execute during unpack/configure, so the custom environment
# must be exported before either dpkg operation.
unset GIT_EXEC_PATH
export PREFIX="$CUSTOM_PREFIX"
export HOME="$CUSTOM_PREFIX/home"
export TMPDIR="$CUSTOM_PREFIX/tmp"
export PATH="$CUSTOM_PREFIX/bin:/system/bin"
mkdir -p "$HOME" "$TMPDIR"

log "=== Unpacking only selected custom-prefix archives ==="
"$DPKG_BIN" --admindir="$ADMINDIR" --force-architecture --force-confnew --unpack "$@"

log "=== Configuring custom-prefix archives ==="
"$DPKG_BIN" --admindir="$ADMINDIR" --force-confnew --configure -a

log "=== Installed package status ==="
"$DPKG_QUERY_BIN" --admindir="$ADMINDIR" -W -f='${Package}\t${Version}\t${Status}\n' \
    > "$PROOF_DIR/dpkg-status.tsv"
cat "$PROOF_DIR/dpkg-status.tsv"
status_failure=0
while IFS="$(printf '\t')" read -r package version status; do
    set -- $status
    if [ "${1:-}/${2:-}/${3:-}" != "install/ok/installed" ]; then
        log "Not installed: $package $version ($status)"
        status_failure=1
    fi
done < "$PROOF_DIR/dpkg-status.tsv"
if [ "$status_failure" -ne 0 ]; then
    fail "One or more selected packages are not installed"
fi
log "Checking every selected archive against the dpkg database."
while IFS= read -r package_name; do
    record=$("$DPKG_QUERY_BIN" --admindir="$ADMINDIR" -W -f='${Status}' "$package_name" 2>/dev/null) \
        || fail "Selected archive package is missing from dpkg database: $package_name"
    [ "$record" = "install ok installed" ] \
        || fail "Selected package is not fully installed: $package_name ($record)"
done < "$EXPECTED_PACKAGES"
log "Every selected archive is present and install ok installed."
"$DPKG_QUERY_BIN" --admindir="$ADMINDIR" -W -f='${Package}\n' | sort \
    > "$PROOF_DIR/installed-packages.txt"

unset GIT_EXEC_PATH
export GIT_PAGER=cat
export PAGER=cat
export GIT_TERMINAL_PROMPT=0
export SSL_CERT_FILE="$CUSTOM_PREFIX/etc/tls/cert.pem"

test -x "$CUSTOM_PREFIX/bin/git" || fail "Git was not installed at the custom prefix"
git_bin="$(command -v git)"
test "$git_bin" = "$CUSTOM_PREFIX/bin/git" || fail "Git resolves outside the custom prefix: $git_bin"

log "=== Installed git binary ==="
log "git path: $git_bin"
log "git version: $(git --version)"
compiled_git_exec_path="$(git --exec-path)"
test "$compiled_git_exec_path" = "$CUSTOM_PREFIX/libexec/git-core" \
    || fail "Git compiled-in exec path is outside the custom prefix: $compiled_git_exec_path"
export GIT_EXEC_PATH="$CUSTOM_PREFIX/libexec/git-core"
log "git compiled-in exec path: $compiled_git_exec_path"
log "git effective exec path: $(git --exec-path)"
log "git runpath check: $(readlink -f "$git_bin")"

run_git_proof() {
    label=$1
    work="$CUSTOM_PREFIX/home/git-proof-$label"
    rm -rf "$work"
    mkdir -p "$work"
    cd "$work" || fail "Cannot enter $work"
    git init --initial-branch=main repo >>"$LOG" 2>&1
    cd repo || fail "Cannot enter git repository"
    git config user.name "Custom Prefix Installation Proof"
    git config user.email "custom-prefix-proof@example.invalid"
    printf 'custom-prefix installation proof: %s\n' "$label" > README.md
    git add README.md
    git commit -m "prove custom-prefix git installation ($label)" >>"$LOG" 2>&1
    commit=$(git rev-parse HEAD)
    git fsck --full >>"$LOG" 2>&1
    status=$(git status --porcelain)
    test -z "$status" || fail "Repository is not clean after $label commit"
    printf '%s\n' "$commit"
    return 0
}

log "=== Functional git test before official-prefix quarantine ==="
commit_before=$(run_git_proof before)
test -n "$commit_before" || fail "Could not create the before-quarantine commit"
log "before commit: $commit_before"

if [ "$NETWORK_TEST" = "1" ]; then
    log "=== HTTPS transport test with custom libcurl/OpenSSL ==="
    if git ls-remote https://github.com/git/git.git HEAD \
        > "$PROOF_DIR/network-ls-remote.txt" 2>&1; then
        log "HTTPS ls-remote passed."
    else
        fail "HTTPS ls-remote failed; see network-ls-remote.txt"
    fi
fi

log "=== Quarantining official Termux package subtrees ==="
QUARANTINE_ROOT="$OFFICIAL_PREFIX.disabled-by-install-proof"
rm -rf "$QUARANTINE_ROOT"
/system/bin/mkdir -p "$QUARANTINE_ROOT"
: > "$PROOF_DIR/quarantined-official-dirs.txt"
for name in bin lib libexec share etc include var tmp home; do
    if [ -e "$OFFICIAL_PREFIX/$name" ]; then
        /system/bin/mv "$OFFICIAL_PREFIX/$name" "$QUARANTINE_ROOT/$name"
        printf '%s\n' "$name" >> "$PROOF_DIR/quarantined-official-dirs.txt"
    fi
done
if [ -e "$OFFICIAL_PREFIX/opt/aosp" ]; then
    log "Preserved official opt/aosp because /system resolves to it."
    readlink -f /system > "$PROOF_DIR/system-target.txt" 2>/dev/null || true
fi
test ! -e "$OFFICIAL_PREFIX/bin/git" || fail "Official git is still accessible"
test -x "$CUSTOM_PREFIX/bin/git" || fail "Custom git disappeared during quarantine"

log "=== Functional git test after official-prefix quarantine ==="
commit_after=$(run_git_proof after)
test -n "$commit_after" || fail "Could not create the after-quarantine commit"
log "after commit: $commit_after"

git_version=$(git --version)
git_exec_path=$(git --exec-path)
{
    printf 'target_package=%s\n' "$TARGET_PACKAGE"
    printf 'git_version=%s\n' "$git_version"
    printf 'git_exec_path=%s\n' "$git_exec_path"
    printf 'before_commit=%s\n' "$commit_before"
    printf 'after_commit=%s\n' "$commit_after"
    printf 'network_test=%s\n' "$NETWORK_TEST"
    printf 'official_prefix_quarantined=%s\n' "$QUARANTINE_ROOT"
    printf 'system_target=%s\n' "$(readlink -f /system 2>/dev/null || true)"
} > "$PROOF_DIR/result.env"

log "=== Installation proof completed ==="
log "custom prefix works before and after official-prefix quarantine"
