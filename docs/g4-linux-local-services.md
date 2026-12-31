# G4 — Linux and local services validation

Run the disposable harness from the repository root:

```sh
python3 tools/linux-services/validate.py --all
```

The harness uses only temporary directories and loopback networking. It does not install packages, download root filesystems, modify the Termux prefix, alter service configuration, or touch user databases.

## Coverage

- SQLite: create/read/update, integrity check and close/reopen persistence.
- Local API: a standard-library HTTP service bound only to `127.0.0.1`; health and CRUD endpoints; graceful stop, restart and persisted state.
- Lifecycle: readiness, process exit and restart checks.
- Networking: loopback binding and occupied-port conflict detection.
- Resource/isolation: temporary-only writes and filesystem capacity readings.
- Debian/PRoot: optional. Supply an already prepared Debian root filesystem with `CZ_G4_DEBIAN_ROOTFS=/path/to/rootfs`; `proot` must be installed. The harness never downloads or creates a rootfs.
- PostgreSQL: detected separately; a real isolated PostgreSQL cluster is not yet covered by this first harness.

## Result interpretation

`PASS` means the exact local test ran successfully. `SKIP` means a dependency or prepared rootfs was absent; it is not a support claim. Hosted Linux results do not establish Android/arm64 support. Android acceptance requires explicit approval and a separate non-destructive run inside the actual CZ prefix.

## Safety

The API binds only to loopback. Database files, service processes and test state are temporary. No package manager or service manager is invoked. Existing projects, databases, SSH keys, package state, app identity and both Termux installations are outside the test scope.
