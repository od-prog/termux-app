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

## Backup and restore staging

The host-side staging tool validates a snapshot before it is used for recovery. It requires the custom application identity, custom prefix, dpkg executable, dpkg status database and home directory. It records a SHA-256 inventory, preserves file modes and relative symlinks, rejects special files and path traversal, and verifies the restored tree against the manifest.

```sh
python3 tools/recovery/backup_restore.py backup \
  --source path/to/staged-snapshot \
  --archive cz-prefix-backup.tar.gz

python3 tools/recovery/backup_restore.py restore \
  --archive cz-prefix-backup.tar.gz \
  --expected-sha256 BACKUP_SHA256 \
  --destination path/to/empty-restore-test
```

This tool operates only on a staged directory and a host-side archive. It does not connect to Android, read the live app sandbox, uninstall or overwrite an app, or perform a device restore. The final Android backup/restore and rollback acceptance must be performed by the authorised device-validation workflow against a disposable or explicitly approved test target; the user's existing `com.termux.dev` data must never be used as a destructive test fixture.

**Backup confidentiality:** the archive may contain private user files and SSH keys from the staged home directory. The tool does not encrypt backups. Store the archive only in access-controlled, encrypted storage; never commit it to Git or upload it as a public CI artifact.
