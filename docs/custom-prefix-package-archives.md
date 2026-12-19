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
`proof/custom-prefix-package-archives`. The ARM64 build is an explicit manual
dispatch because a cold build can take several hours. Pull requests run the fast
Python, shell-syntax, package-set, and diff validation jobs when the PR
changes this workflow or files under `scripts/ci/**`; documentation-only changes
do not trigger that workflow. PR validation does not start a full package build.

The workflow:

1. Checks out the app fork and the pinned `termux-packages` revision.
2. Uses the builder image pinned to
   `ghcr.io/termux/package-builder@sha256:670ab362bcc1d35872370544e2df3d413fb227c9ac15bbb28caa88eb65938dd8`.
3. Patches the upstream package identity from `com.termux` to
   `com.termux.dev`, then applies the guarded `termux-tools` environment and
   `termux-exec` source-prefix patches used by the bootstrap proof.
4. Patches the pinned `termux-am` Gradle build to prefer the Aliyun mirror,
   retain Maven Central as a fallback, and retry transient repository
   responses. A persistent Gradle dependency cache is restored and saved under
   the AppArmor-allowed `output/.ci-gradle-cache` directory.
5. Restores a deb cache only when its manifest matches the source revision,
   builder digest, architecture, app identity, package-set hash, and workflow
   hash.
6. Seeds valid cached debs into the builder container and writes built-package
   markers.
7. Builds the target closure with `build-package.sh -a aarch64`.
8. Replaces Debian epoch colons in generated archive filenames with `%3A` so
   the GitHub artifact uploader accepts them; the control `Version` metadata is
   unchanged.
9. Audits every generated `.deb` for custom-prefix payload paths and forbidden
   official-prefix paths.
10. Verifies that every generated package dependency resolves within the
    generated package set.
11. Writes per-package provenance and split build logs. Cached packages retain their original build provenance and original package logs; current-run reuse and audit evidence are recorded separately.
12. Uploads archives, audit reports, provenance, logs, and SHA-256 sums.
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
- workflow, resolver, upstream patch-script, and audit-script hash.

A cache is reusable only when it contains `DEB_CACHE_COMPLETE`,
`sha256sums`, and a matching `cache-manifest.json`. The seed script verifies
the archive checksums, exact checksum coverage, and every `.deb` architecture.
CI also runs the custom-prefix audit against every cached archive before
extracting it into the container. The cache includes the original per-package
provenance records and split package logs. Before seeding, CI verifies exact
archive-to-provenance coverage, archive hashes, build identity, and each
preserved log hash. On a cache hit, the provenance writer carries the original
build commit/run and log forward, marks the package `build_origin: cached`, and
adds the current run's reuse and audit evidence. Packages built during a partial
cache hit receive new `build_origin: built` records tied to the current run.

A full cache hit is allowed to have no new package build sections; it does not
invent build-log output. Missing, mismatched, or corrupt cached provenance fails
the job rather than relabelling reused archives as newly built.

The Gradle dependency cache used by `termux-am` is separate from the deb cache.
It is stored at `termux-packages/output/.ci-gradle-cache` and keyed by the
runner OS, architecture, custom app identity, pinned `termux-packages` revision,
the SHA-256 of the unpatched `packages/termux-am/build.sh`, and the SHA-256 of
`scripts/ci/patch_termux_am_gradle.py`. The key is computed before the Gradle
patch is applied so restore and save always agree. `restore-keys` may fall back
to an older Gradle dependency cache for the same pinned revision even when the
patch-script hash differs; the cache holds only downloaded Gradle dependencies,
not package archives. A missing cache only causes Gradle to re-download
dependencies; it never blocks reuse of valid deb archives.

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

The workflow is deliberately separate from the build workflow. After a
successful package-archive workflow run on this branch, the installation proof
uses that exact `workflow_run.id`; it no longer downloads a hardcoded historical
archive run. A manual dispatch is also supported when a successful
`package_run_id` is supplied. The isolated installer defaults to a Git proof and
also supports a Coreutils proof (see [Coreutils installation proof](#coreutils-installation-proof-issue-23));
the on-device bundle path remains Git-specific. It runs
`termux/termux-docker:aarch64` pinned by digest
`sha256:cd3f166fad38077285a087a61564a1f69de87afab90312ee81033050a731f69a`
under QEMU. The container keeps the AOSP runtime in `opt/aosp` because
termux-docker maps `/system` to that directory; it moves the official package
subtrees (`bin`, `lib`, `libexec`, `share`, `etc`, `include`, `var`, `tmp`, and
`home`) aside before the second functional test.

For a manual run, use **Actions -> Install custom-prefix package proof -> Run
workflow** and supply the successful `package_run_id`. The supported
`target_package` values are `git` (default) and `coreutils`; `network_test` is
only supported with `git` and optionally exercises HTTPS transport through
custom `libcurl`/`OpenSSL`.

The proof artifact contains:
- `closure.json`: selected packages and the reason each was added;
- `dpkg-status.tsv` and `installed-packages.txt`;
- `install.log`, `result.env`, `quarantined-official-dirs.txt`;
- `network-ls-remote.txt` when the network test is enabled.

The resolver is not just a control-dependency walk:

- ELF `DT_NEEDED` entries are read from `PT_DYNAMIC` and the mapped dynamic
  string table, so ELF files without section headers are still inspected.
  Malformed dynamic metadata fails closed.
- A symlink counts as a package-provided soname only when its target resolves to
  a regular file inside that same package payload. A symlink target name by
  itself is not evidence of a provider.
- Direct and virtual dependencies honor Debian version constraints. Architecture
  qualifiers are preserved: `:native` matches the target architecture,
  explicit qualifiers must match, and `:any` requires `Multi-Arch: allowed`.
- Maintainer-script interpreter discovery includes `config` as well as
  `preinst`, `postinst`, `prerm`, and `postrm`. Interpreter resolution uses
  the complete custom-prefix-relative path, not only its basename.

For the current `git` closure, the resolver found two requirements that the
control audit does not express:

- `libcurl` needs `libzstd.so.1` but does not declare a dependency on `zstd`;
  the resolver adds `zstd` and its `liblzma` dependency;
- the `less` maintainer scripts need the custom-prefix `bin/sh`; the resolver
  adds `dash`.

Those additions are installation closure, not a change to the generated package
set. The package archives remain the audited artifacts.

The CI installer accepts only the archive names and checksums in
`SHA256SUMS.selected`, rejects extra `.deb` files, and exports `PREFIX`,
`HOME`, `TMPDIR`, and `PATH` before dpkg runs maintainer scripts. The Git
functional proof clears inherited `GIT_EXEC_PATH` before verifying Git's
compiled-in exec directory. The on-device installer additionally refuses any
prefix other than the exact `com.termux.dev` prefix and requires a non-empty,
well-formed SHA-256 value that matches `SHA256SUMS.target`.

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
  `etc`, `include`, `var`, `tmp`, and `home`;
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
`/data/data/com.termux.dev/files/usr/bin/git`, and passed the repository test.
However, the dpkg transaction was not clean. During unpack, dpkg reported:

```text
(Noting disappearance of pyunbound, which has been completely replaced.)
```

The before/after package database diff showed exactly two package-record
changes: `git` was added and `pyunbound 1.26.2` disappeared. No other package
records or versions changed. `libunbound` and `python` remained installed, but
the `pyunbound` dpkg info files were absent.

The evidence does **not** establish why dpkg considered `pyunbound` completely
replaced:

- The installed `git` package metadata declares no `Replaces` or
  `Conflicts` relationship with `pyunbound`.
- The inspected `git` payload contains no pyunbound-named path.
- The original `pyunbound 1.26.2` archive was not recovered, so its exact
  payload and file ownership cannot be reconstructed from the available
  evidence.
- A later `pyunbound 1.26.3` archive was inspected and appeared to contain only
  directory entries, but that is a different version and does not prove what
  `1.26.2` shipped.
- The dpkg message and status-file diff establish the disappearance, not the
  underlying ownership collision or replacement decision.

Accordingly, do not describe `pyunbound 1.26.2` as an empty package, claim that
no files were lost, or attribute the removal to a particular dpkg ownership
rule without recovering and inspecting the exact archive. Do not restore only
the old status file, reinstall `pyunbound`, or run autoremove as a workaround:
the missing package files and the dpkg status record must be reconciled
together after the root cause is established.

The on-device Git functional test succeeded, but this remains a package
transaction anomaly that must be explained before treating the installation
path as clean. The on-device artifact was
`custom-prefix-on-device-git-49023372164-1` from run `49023372164`; it
verifies the Git deb SHA-256, checks the required dependency packages, runs
`dpkg --no-act` before installing, and writes evidence under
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
sh -n scripts/ci/install_custom_prefix_packages.sh
sh -n scripts/ci/install_custom_prefix_git_on_device.sh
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

This document covers archive production and its evidence chain. The validated
archives are published as a signed APT repository by
[`publish_custom_prefix_apt_repository.yml`](../.github/workflows/publish_custom_prefix_apt_repository.yml);
see [`custom-prefix-apt-repository.md`](custom-prefix-apt-repository.md) for the
repository layout, signing key, trust configuration, and failure rules.

## Coreutils installation proof (issue #23)

The isolated install proof supports `TARGET_PACKAGE=coreutils` in addition to
`git`. Dispatch `.github/workflows/install_custom_prefix_packages.yml` with
`target_package=coreutils` and the archive build run id. The job resolves the
Coreutils dependency closure from the verified archives, then installs and
configures it with `dpkg` into an empty admin database at
`/data/data/com.termux.dev/dpkg`, installing into the prefix
`/data/data/com.termux.dev/files/usr`, inside the pinned ARM64 Termux Docker
image under QEMU.

The script exercises `ls --version`, `sort`, `cp`/`cmp`, `sha256sum`, and
`find`, then moves the official `com.termux` subtrees aside and repeats the same
commands, proving the installed utilities and their dynamic libraries do not
resolve through the official prefix. It records `install.log`,
`dpkg-status.tsv`, `installed-packages.txt`, quarantined directories, and
`result.env` in the `custom-prefix-install-proof-*` artifact.

Coreutils is part of the bootstrap, so the on-device bundle path remains
Git-specific; the Coreutils proof is the isolated empty-database installation.
Licence checks are intentionally skipped (`licenses_check: false`) and are not
claimed as verified. Archive inspection and audit reports are still not a
substitute for the installation command above.
