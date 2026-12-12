# Custom-prefix package archives

This document describes the CI proof for issue #15: building and validating
ARM64 Debian archives for a representative custom-prefix package closure.

The proof builds packages natively with the custom Android identity
`com.termux.dev` and the prefix `/data/data/com.termux.dev/files/usr`. It does
not relocate official-prefix packages. The ADR in
`docs/adr/0001-custom-prefix-apt-repository.md` records that decision.

## Scope

The package set is defined in `scripts/ci/custom-prefix-package-set.txt`:

- `libllvm`, which also produces `clang`, `libcompiler-rt`, `lld`, and `llvm`
- `ndk-sysroot`, required by the `clang` runtime dependencies
- `git`
- `python`
- `make`
- `cmake`

There is no standalone `clang` package directory upstream. Targeting
`libllvm` is required to produce the `clang` subpackage.

The workflow also builds the transitive dependencies of these targets from the
pinned upstream source. It does not install official packages from the Termux
repository.

## Cost and runner limits

The `libllvm`/`clang` closure is large. A cold build can take several hours and
consume substantial disk space. The job timeout is six hours. The cache exists
to make later runs practical, but the first cold run should be treated as an
expensive CI experiment rather than a quick check.

Use the `force_rebuild` workflow input only when a clean source build is needed.
It bypasses the package-deb cache.

## Workflow

Run **Actions → Build custom-prefix package archives → Run workflow** on branch
`proof/custom-prefix-package-archives`, or push to that branch. Pull requests
run only the fast Python validation job.

The workflow:

1. Checks out the app fork and the pinned `termux-packages` revision.
2. Resolves and pins the builder image by digest.
3. Patches the upstream package identity from `com.termux` to
   `com.termux.dev`, then applies the guarded `termux-tools` environment and
   `termux-exec` source-prefix patches used by the bootstrap proof.
4. Restores a cache only when its manifest matches the source revision, builder
   digest, architecture, app identity, package-set hash, and workflow hash.
5. Seeds valid cached debs into the builder container and writes built-package
   markers.
6. Builds the target closure with `build-package.sh -a aarch64`.
7. Replaces Debian epoch colons in generated archive filenames with `%3A` so
   the GitHub artifact uploader accepts them; the control `Version` metadata is
   unchanged.
8. Audits every generated `.deb` for custom-prefix payload paths and forbidden
   official-prefix paths.
9. Verifies that every generated package dependency resolves within the
   generated package set.
10. Writes per-package provenance and split build logs.
11. Uploads archives, audit reports, provenance, logs, and SHA-256 sums.
    Candidate archives are also uploaded when a later audit step fails, so a
    failure can be reproduced without rebuilding the full closure.

AppArmor and seccomp are not disabled. The workflow fails if the AppArmor
profile files or Docker security options are missing, and it records an
`execve` trace for diagnostics.

## Cache contract

The package-deb cache is stored at
`termux-packages/output/.ci-deb-cache` and is keyed by:

- runner OS and architecture (`aarch64`);
- custom app identity (`com.termux.dev`);
- pinned `termux-packages` revision;
- resolved builder image digest;
- package-set file hash;
- workflow and audit-script hash.

A cache is reusable only when it contains `DEB_CACHE_COMPLETE`,
`sha256sums`, and a matching `cache-manifest.json`. The seed script verifies
the archive checksums, exact checksum coverage, and every `.deb` architecture.
CI also runs the custom-prefix audit against every cached archive before
extracting it into the container. An invalid cache fails the job instead of
silently mixing incompatible packages.

`build-package.sh` does not accept `-i` for this setup because the upstream
package name and the Android app package differ. Dependencies must therefore be
built from source or restored from the verified custom-prefix cache.

## Verification artifacts

The build artifact includes:

- all generated `.deb` archives;
- `output/audits/*.json` per package;
- `output/audits/audit.log`;
- `output/package-set-audit.json`;
- `output/provenance/*.json` and package logs;
- `output/logs/build.log`;
- `output/SHA256SUMS`.

A passing package-set report has `"result": "PASS"`, an empty
`unresolved_dependencies` list, and an audit report for every archive. Every
per-package audit must report `official_prefix_occurrences: 0`.

## Local checks

On a machine with Python 3 and `dpkg-deb`:

```sh
python3 -m py_compile \
  scripts/ci/seed_custom_prefix_deb_cache.py \
  scripts/ci/validate_custom_prefix_deb.py \
  scripts/ci/validate_custom_prefix_package_set.py \
  scripts/ci/write_custom_prefix_provenance.py
python3 -m unittest discover -s scripts/ci/tests -p 'test_*.py'
```

On Windows, the four shell/symlink tests in
`test_patch_upstream_bootstrap.py` fail unless the environment provides a
working WSL `/bin/bash` and symlink creation privileges. Those failures are
environmental; the package-archive and validator tests pass.

Audit a single archive locally:

```sh
python3 scripts/ci/validate_custom_prefix_deb.py path/to/package.deb \
  --report report.json \
  --expected-package PACKAGE \
  --expected-architecture aarch64 \
  --skip-licenses-check
```

This proof validates archives; it does not yet publish an APT repository.
