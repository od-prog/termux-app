#!/usr/bin/env bash
# Sign the custom-prefix APT Release metadata with the CI signing key.
#
# Usage: sign_apt_repository.sh <repo-dir> <private-key-file> <trusted-public-keyring>
#
# Environment:
#   APT_SIGNING_PASSPHRASE  passphrase for the private key (required)
#
# The signing key must match the public keyring committed to the repository;
# this prevents a misconfigured secret from publishing archives the app will
# not trust.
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

fingerprint() {
  gpg --batch --with-colons --import-options show-only --import "$1" 2>/dev/null \
    | awk -F: '$1 == "fpr" { print $10; exit }'
}

signing_fingerprint=$(fingerprint "$private_key")
trusted_fingerprint=$(fingerprint "$trusted_keyring")
if [[ -z "$signing_fingerprint" || -z "$trusted_fingerprint" ]]; then
  echo "Unable to read signing or trusted key fingerprint" >&2
  exit 1
fi
if [[ "$signing_fingerprint" != "$trusted_fingerprint" ]]; then
  echo "Signing key $signing_fingerprint does not match trusted key $trusted_fingerprint" >&2
  exit 1
fi
if [[ -n "${APT_SIGNING_KEY_FINGERPRINT:-}" && "$APT_SIGNING_KEY_FINGERPRINT" != "$signing_fingerprint" ]]; then
  echo "Signing key $signing_fingerprint does not match expected $APT_SIGNING_KEY_FINGERPRINT" >&2
  exit 1
fi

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
