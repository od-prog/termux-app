#!/usr/bin/env bash
# Sign the custom-prefix APT Release metadata with the CI signing key.
#
# Usage: sign_apt_repository.sh <repo-dir> <private-key-file> <trusted-public-keyring>
#
# Environment:
#   APT_SIGNING_PASSPHRASE       passphrase for the private key (required)
#   APT_TRUSTED_FINGERPRINT_FILE committed fingerprint file (preferred)
#   APT_SIGNING_KEY_FINGERPRINT  expected fingerprint when no file is supplied
#
# The signing key must be present in the public keyring committed to the
# repository and match the pinned fingerprint; this prevents a misconfigured
# secret from publishing archives the app will not trust.
set -euo pipefail

repo_dir=${1:?repository directory is required}
private_key=${2:?private key file is required}
trusted_keyring=${3:?trusted public keyring is required}

if [[ ! -f "$repo_dir/dists/stable/Release" ]]; then
  echo "Release metadata is missing from $repo_dir" >&2
  exit 1
fi
if [[ ! -f "$private_key" ]]; then
  echo "Signing key file does not exist: $private_key" >&2
  exit 1
fi
if [[ ! -f "$trusted_keyring" ]]; then
  echo "Trusted public keyring does not exist: $trusted_keyring" >&2
  exit 1
fi
if [[ -z "${APT_SIGNING_PASSPHRASE:-}" ]]; then
  echo "APT_SIGNING_PASSPHRASE is not set" >&2
  exit 1
fi

gnupg_home=$(mktemp -d)
passphrase_file=$(mktemp)
cleanup() {
  gpgconf --homedir "$gnupg_home" --kill all >/dev/null 2>&1 || true
  rm -rf "$gnupg_home" "$passphrase_file"
}
trap cleanup EXIT
chmod 700 "$gnupg_home"
chmod 600 "$passphrase_file"
printf '%s' "$APT_SIGNING_PASSPHRASE" > "$passphrase_file"

export GNUPGHOME="$gnupg_home"

fingerprints() {
  gpg --batch --with-colons --import-options show-only --import "$1" 2>/dev/null \
    | awk -F: '$1 == "fpr" { print $10 }'
}

if [[ -n "${APT_TRUSTED_FINGERPRINT_FILE:-}" ]]; then
  if [[ ! -f "$APT_TRUSTED_FINGERPRINT_FILE" ]]; then
    echo "Trusted fingerprint file does not exist: $APT_TRUSTED_FINGERPRINT_FILE" >&2
    exit 1
  fi
  expected_fingerprint=$(tr -d '[:space:]' < "$APT_TRUSTED_FINGERPRINT_FILE")
else
  expected_fingerprint=${APT_SIGNING_KEY_FINGERPRINT:-}
fi
if [[ -z "$expected_fingerprint" ]]; then
  echo "Set APT_TRUSTED_FINGERPRINT_FILE or APT_SIGNING_KEY_FINGERPRINT" >&2
  exit 1
fi
if [[ ! "$expected_fingerprint" =~ ^[0-9A-Fa-f]{40}$ && ! "$expected_fingerprint" =~ ^[0-9A-Fa-f]{64}$ ]]; then
  echo "Expected signing fingerprint is not a valid OpenPGP fingerprint" >&2
  exit 1
fi

mapfile -t trusted_fingerprints < <(fingerprints "$trusted_keyring")
mapfile -t signing_fingerprints < <(fingerprints "$private_key")
if [[ ${#trusted_fingerprints[@]} -eq 0 || ${#signing_fingerprints[@]} -eq 0 ]]; then
  echo "Unable to read signing or trusted key fingerprint" >&2
  exit 1
fi
signing_fingerprint=${signing_fingerprints[0]}
if ! printf '%s\n' "${signing_fingerprints[@]}" | grep -qxF "$expected_fingerprint"; then
  echo "Signing key does not match expected fingerprint $expected_fingerprint" >&2
  exit 1
fi
if ! printf '%s\n' "${trusted_fingerprints[@]}" | grep -qxF "$expected_fingerprint"; then
  echo "Trusted keyring does not contain expected fingerprint $expected_fingerprint" >&2
  exit 1
fi
signing_fingerprint=$expected_fingerprint

gpg --batch --import "$private_key"
gpg --batch --import "$trusted_keyring"

release="$repo_dir/dists/stable/Release"
gpg --batch --yes --pinentry-mode loopback --passphrase-file "$passphrase_file" \
  --local-user "$signing_fingerprint" --armor --detach-sign \
  --output "$repo_dir/dists/stable/Release.gpg" "$release"
gpg --batch --yes --pinentry-mode loopback --passphrase-file "$passphrase_file" \
  --local-user "$signing_fingerprint" --clearsign \
  --output "$repo_dir/dists/stable/InRelease" "$release"

gpg --batch --verify --no-default-keyring --keyring "$trusted_keyring" \
  "$repo_dir/dists/stable/Release.gpg" "$release" >/dev/null
gpg --batch --verify --no-default-keyring --keyring "$trusted_keyring" \
  "$repo_dir/dists/stable/InRelease" >/dev/null

echo "Signed repository with key $signing_fingerprint"
