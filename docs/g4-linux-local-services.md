# G4 — Linux and local services validation

Run the disposable harness from the repository root:

```sh
python3 tools/linux-services/validate.py --all
```

The harness uses temporary directories, isolated database clusters and loopback networking. It does not install packages, modify the Termux prefix, alter host service configuration, or touch user databases.

## Coverage

- SQLite: create/read/update, integrity check and close/reopen persistence.
- Local API: standard-library HTTP service bound only to `127.0.0.1`; health and CRUD endpoints; graceful stop, restart and persisted state.
- Lifecycle/networking: readiness, process exit, loopback binding and occupied-port conflict detection.
- Resource/isolation: temporary-only writes and filesystem capacity readings.
- PostgreSQL: when server binaries are installed and the harness runs unprivileged, create a fresh cluster under a temporary directory, start it on loopback and a dynamically allocated port, execute SQL CRUD, stop/restart and verify persistence, then stop and remove the cluster. If binaries are unavailable or execution is as root, the test reports SKIP rather than touching a system cluster.
- Debian/PRoot: supply a prepared Debian root filesystem with `CZ_G4_DEBIAN_ROOTFS=/path/to/rootfs`; `proot` must be installed. The harness checks Debian identity, command execution, exit-code propagation and release metadata integrity. It does not download or create a rootfs.
- CI provisions PostgreSQL tools, builds upstream PRoot v5.5.0 from the pinned commit `25dc6a3134891f98a79f57ce1c2c1b23ff15cad1`, and creates a temporary Debian Bookworm minbase rootfs using debootstrap. The pinned upstream version avoids relying on the older distribution PRoot binary. The rootfs is isolated under the runner temporary directory and is discarded with the job.

## Result interpretation

`PASS` means the exact local test ran successfully. `SKIP` means a required dependency or safe execution context was absent; it is not a support claim. Hosted Linux results do not establish Android/arm64 support. Android acceptance requires explicit approval and a separate non-destructive run inside the actual CZ prefix.

## Safety

The API and PostgreSQL test bind only to loopback. PostgreSQL data, service processes and test state are temporary. CI provisions its disposable Debian rootfs under the runner's temporary directory. No host package database, system service manager, existing user database, project, SSH key, package state, app identity or Termux installation is modified by the validator itself.
