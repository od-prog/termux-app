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

## Installation proof

Archive audits verify payload paths and declared dependencies. They cannot prove
that a package actually runs. The **Install custom-prefix package proof**
workflow (`.github/workflows/install_custom_prefix_packages.yml`) downloads a
successful archive run, resolves the real installation closure, installs the
selected archives into `/data/data/com.termux.dev/files/usr`, and exercises the
package with the official Termux package tree quarantined.

The workflow is deliberately separate from the build workflow. It runs
`termux/termux-docker:aarch64` pinned by digest
`sha256:cd3f166fad38077285a087a61564a1f69de87afab90312ee81033050a731f69a`
under QEMU. The container keeps the AOSP runtime in `opt/aosp` because
termux-docker maps `/system` to that directory; it moves the official package
subtrees (`bin`, `lib`, `libexec`, `share`, `etc`, `include`, `var`, `tmp`, and
`home`) aside before the second functional test.

Run **Actions -> Install custom-prefix package proof -> Run workflow** with:

- `package_run_id`: the successful archive run, for example `48967822223`;
- `target_package`: `git` for the representative proof;
- `network_test`: optional HTTPS transport test through custom
  `libcurl`/`OpenSSL`.

The proof artifact contains:
- `closure.json`: selected packages and the reason each was added;
- `dpkg-status.tsv` and `installed-packages.txt`;
- `install.log`, `result.env`, `quarantined-official-dirs.txt`;
- `network-ls-remote.txt` when the network test is enabled.

The resolver is not just a control-dependency walk. It also follows ELF
`DT_NEEDED` entries and maintainer-script shebangs. For the current `git`
closure it found two requirements that the control audit does not express:

- `libcurl` needs `libzstd.so.1` but does not declare a dependency on `zstd`;
  the resolver adds `zstd` and its `liblzma` dependency;
- the `less` maintainer scripts need the custom-prefix `sh`; the resolver adds
  `dash`.

Those additions are installation closure, not a change to the generated package
set. The package archives remain the audited artifacts.

If the QEMU container cannot run the Android/bionic environment on a CI runner,
the workflow must be treated as blocked rather than passing. In that case the
same `install_custom_prefix_packages.sh` can be run on an ARM64 Android device
inside Termux with the selected debs mounted or copied into place; the captured
`result.env` and logs are the required evidence.
### Recorded installation proof

Run [49011456055](https://github.com/od-prog/termux-app/actions/runs/49011456055)
completed successfully at commit `a7f4248d875634302f7f3e07cbf4c9c279b4a488`.
It installed the `git` closure from the successful archive run and produced the
evidence artifact `custom-prefix-install-proof-49011456055-1`
(`16632511840`).

Captured results:

- 17 packages selected, `11,784,660` bytes total;
- every selected package reported `install ok installed`;
- `git --version` reported `git version 2.56.1`;
- `git --exec-path` reported
  `/data/data/com.termux.dev/files/usr/libexec/git-core`;
- commit before quarantine: `8b5121e7f8bd5e0edf940a58499391bd1f3a89c8`;
- commit after quarantine: `f1953295e4bce1b3c6be449b186b309eac1c479e`;
- official package directories quarantined: `bin`, `lib`, `libexec`, `share`,
  `etc`, `include`, `var`, and `tmp`;
- `/system` remained mapped to
  `/data/data/com.termux/files/usr/opt/aosp`, the preserved AOSP runtime.

The after-quarantine commit is the installation proof: the official package
subtrees were unavailable, and the custom-prefix `git` still initialized a
repository, created a commit, passed `git fsck --full`, and reported a clean
working tree.

### On-device installation and the pyunbound disappearance

The same `git` archive was also installed on an ARM64 Android device in the
separate `com.termux.dev` app, using the real
`/data/data/com.termux.dev/files/usr/var/lib/dpkg` database. The CI proof uses
an isolated `dpkg` admin directory; the on-device run intentionally does not.
The small on-device bundle contained only the audited `git` deb and an
installer, not the full closure, because the required dependencies were already
installed.

`git 2.56.1` installed successfully, resolved to
`/data/data/com.termux.dev/files/usr/bin/git`, and passed the same repository
test. During the unpack, however, dpkg reported:

```text
(Noting disappearance of pyunbound, which has been completely replaced.)
```

The package database diff showed exactly two changes: `git` was added and
`pyunbound 1.26.2` was removed. No other package records or versions changed.
`libunbound` and `python` remained installed, but the `pyunbound` dpkg info
files were absent.

This is not caused by the `git` package. `git` declares no `Replaces` or
`Conflicts` for `pyunbound` and contains no pyunbound files. The installed
`pyunbound` package owned no unique files. The current
`pyunbound_1.26.3_aarch64.deb` payload contains only directory entries such as
`./data/data/com.termux/files/usr`; the Python binding is absent from both
`pyunbound` and `libunbound`. The subpackage recipe uses
`TERMUX_SUBPKG_INCLUDE="lib/python*"`, but no binding is built into the package.
Dpkg's `filesavespackage()` logic removes a package when every path it owns is
also owned by the package being installed or a third package, and shared
directories do not save it. `git` ships the custom-prefix root directory, so the
empty `pyunbound` record disappeared by design.

No package files were lost because `pyunbound` shipped no files. Reinstalling
it would restore only another empty package record, which could disappear again
during a future package installation. Fixing this requires an upstream
`termux-packages` change: ship the real Python binding, or remove the empty
subpackage. The on-device Git installation itself is valid.

The on-device artifact was
`custom-prefix-on-device-git-49023372164-1` from run `49023372164`; the installer
verifies the deb SHA-256, checks the required dependency packages, runs
`dpkg --no-act` before installing, and writes its evidence under
`~/git-on-device-proof/`.


## Local checks

On a machine with Python 3 and `dpkg-deb`:

```sh
python3 -m py_compile \
  scripts/ci/seed_custom_prefix_deb_cache.py \
  scripts/ci/validate_custom_prefix_deb.py \
  scripts/ci/validate_custom_prefix_package_set.py \
  scripts/ci/write_custom_prefix_provenance.py \
  scripts/ci/resolve_custom_prefix_package_closure.py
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
