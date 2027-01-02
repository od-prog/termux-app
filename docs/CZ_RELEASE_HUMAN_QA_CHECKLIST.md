# CZ release — human QA and acceptance checklist

This checklist is a release gate, not a claim that the items have already passed. Complete it against the exact APK candidate and retain the evidence with the release.

## Candidate identity

- [ ] APK artifact URL and producing workflow run recorded.
- [ ] APK SHA-256 recorded.
- [ ] Android application ID verified from the built APK as `com.termux.dev`.
- [ ] User-visible application label is `CZ`.
- [ ] ABI verified as `arm64-v8a`.
- [ ] App version/versionCode and source commit recorded.
- [ ] APK signature passes `apksigner verify`.
- [ ] Signer SHA-256 matches the established CZ certificate fingerprint.
- [ ] Bootstrap and signed APT repository metadata are tied to the same release source commit.
- [ ] Release report, test artifacts and known limitations are attached.

## Installation and coexistence

Perform only on an approved disposable or explicitly approved test device/profile.

- [ ] Install CZ as `com.termux.dev`.
- [ ] Confirm official `com.termux` remains installed and untouched.
- [ ] Confirm CZ prefix is `/data/data/com.termux.dev/files/usr`.
- [ ] Confirm CZ HOME is `/data/data/com.termux.dev/files/home`.
- [ ] Launch CZ, open multiple sessions and execute basic shell commands.
- [ ] Confirm no official Termux paths, databases or app data are changed.
- [ ] Verify launcher label, adaptive icon, monochrome themed icon and legacy icon fallback.

## Upgrade, package and recovery

- [ ] Upgrade the existing CZ build in place without clearing app data.
- [ ] Confirm signing-certificate continuity and package identity across upgrade.
- [ ] Run APT update and dependency consistency checks.
- [ ] Install, execute, upgrade, downgrade and remove a representative supported package.
- [ ] Verify interrupted-update recovery, repair and rollback using a disposable test package set.
- [ ] Create a staged backup and record its SHA-256.
- [ ] Restore into a separate empty test destination and verify manifest, dpkg status, files and permissions.
- [ ] Confirm original app data remains unchanged during restore testing.

## Mobile workstation experience

- [ ] Terminal input, selection, copy/paste and scrolling behave correctly.
- [ ] Hardware keyboard, extra keys, modifier combinations and function keys work.
- [ ] Resource dashboard reports CPU, memory and storage without crashing when values are unavailable.
- [ ] Android lifecycle, background/foreground and session restoration behave correctly.
- [ ] Accessibility labels, focus order, contrast and font scaling are acceptable.

## Linux, local services and developer tools

- [ ] Run the approved Android/arm64 developer-toolchain acceptance suite.
- [ ] Start and stop the optional Linux/PRoot environment without affecting the Android host.
- [ ] Validate loopback API and temporary PostgreSQL service lifecycle.
- [ ] Confirm storage pressure and missing optional dependencies produce clear errors.
- [ ] Confirm optional local AI runtime absence does not affect terminal/APT/package management.
- [ ] Confirm AI endpoints are local-only and no cloud fallback occurs.
- [ ] Confirm SSH remote development is opt-in and host-key verification remains enabled.

## Evidence and release decision

- [ ] Attach hosted CI run URLs and full result artifacts.
- [ ] Attach Android device/API/ABI, CZ app ID, prefix and test-run metadata.
- [ ] Attach APK hash, signer fingerprint, bootstrap hash and repository metadata verification.
- [ ] List every skipped test and external blocker; do not convert skips into passes.
- [ ] Record known limitations and unsupported packages.
- [ ] Human QA owner records date, device/profile, result and sign-off.

## Non-negotiable safety rules

- Never uninstall CZ, clear app data, reset its prefix or remove packages from the user's existing installation as a test.
- Never alter the official `com.termux` installation or its prefix.
- Never replace or rotate the established CZ signing key to make a release check pass.
- Destructive upgrade/rollback/restore tests require a disposable fixture or explicit approval for the exact device operation.
- Never publish backup archives or private SSH keys as CI artifacts; staged backups may contain sensitive home-directory content and must be stored encrypted.
