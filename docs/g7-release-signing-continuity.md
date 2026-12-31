# G7 — Release identity and signing continuity

A release-ready APK must satisfy all of the following:

1. The APK manifest identity is exactly `com.termux.dev`.
2. The bootstrap and signed APT evidence match the expected commit, repository and custom prefix.
3. The APK signature verifies with Android `apksigner`.
4. The signing certificate SHA-256 fingerprint matches the established CZ signing certificate.
5. The release report records SHA-256 checksums for the APK and bootstrap and the associated source/evidence references.
6. Device evidence is mandatory for a workstation-ready release and must identify the same APK hash, commit, custom package, custom prefix and ARM64 ABI.

Run signer continuity verification:

```sh
python3 scripts/ci/verify_apk_signing_continuity.py \
  --apk path/to/cz.apk \
  --expected-sha256 ESTABLISHED_CERTIFICATE_SHA256
```

The expected fingerprint must come from the already-established signing certificate. Never generate a replacement key to satisfy this check. A mismatch is a hard release blocker, not a reason to rotate signing keys.

Hosted tests use only disposable fixture keys. They prove the verifier works, not that the user's established key is present. No device installation, upgrade, rollback or data migration is performed by this gate.
