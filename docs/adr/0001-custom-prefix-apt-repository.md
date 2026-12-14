# ADR 0001: Build custom-prefix APT packages with the upstream identity model

- Status: Accepted
- Date: 2026-12-11
- Issue: #14

## Context

The fork needs a side-by-side Termux installation that uses the Android package
identity `com.termux.dev` and the filesystem prefix
`/data/data/com.termux.dev/files/usr`. The official F-Droid installation
(`com.termux`, `/data/data/com.termux/files/usr`) must remain untouched.

The repository therefore needs a decision on how its APT package archives are
produced. The two broad options are:

1. Build Debian packages with a custom Android identity and prefix from the
   pinned upstream sources.
2. Build official-prefix packages and relocate or rewrite their contents after
   the build.

The decision must cover payload paths, control metadata, maintainer scripts,
conffiles, symlinks, and dependency relationships.

## Pinned inputs

- Upstream source: `termux/termux-packages@4ab6d15787bd8e7bf697f78e73c008bad0037c55`
- Builder image: `ghcr.io/termux/package-builder@sha256:670ab362bcc1d35872370544e2df3d413fb227c9ac15bbb28caa88eb65938dd8`
- Custom identity: Android package `com.termux.dev`
- Custom prefix: `/data/data/com.termux.dev/files/usr`

## Findings

The upstream build system models the Android identity and filesystem layout as
configuration rather than compile-time constants:

- `scripts/properties.sh:467-488` defines `TERMUX_APP__PACKAGE_NAME` and derives
  `TERMUX_APP__DATA_DIR` from it.
- `scripts/properties.sh:786-789` derives `TERMUX__ROOTFS` from the app data
  directory.
- `scripts/properties.sh:863-949` derives `TERMUX__PREFIX` from the rootfs and
  the prefix subdirectory; the documented default is the official
  `com.termux` prefix.
- `scripts/build-bootstraps.sh` builds bootstrap packages from local sources
  using the configured package identity rather than an existing APT repository.
- `scripts/build/termux_step_create_debian_package.sh` creates the package data
  archive from the staging tree and writes conffile paths using the configured
  prefix.

The fork applies guarded patches before invoking those upstream scripts:

- `scripts/ci/patch_upstream_bootstrap.py` redirects bootstrap archives,
  exports the custom `TERMUX_*` identity for `termux-tools`, rewrites
  production-prefix references in `termux-exec` sources, and fails closed on
  unexpected upstream source shapes.
- `scripts/ci/patch_upstream_git_clone_retry.py` bounds transient Git source
  fetch retries without retrying permanent errors.
- `scripts/ci/patch_upstream_deb_cache.py` reuses only a complete, verified deb
  cache and fails closed when the cache is absent or invalid.
- `scripts/ci/prepare_custom_prefix_test.py` prepares the isolated Android
  package identity for the test APK.

The proof package `termux-licenses_2.2_all.deb` was built with the pinned
revision and custom identity. The audit found:

- `payload_root=data/data/com.termux.dev/files/usr`
- `payload_member_count=47`
- `control_files=["control"]`
- `conffiles=[]`
- `official_prefix_occurrences=0`
- `result=PASS`

That package is intentionally simple and has no maintainer scripts or
conffiles. The repository must also prove the paths exercised by packages with
control scripts and conffiles, and by compiled payloads. The verification
workflow audits cached `termux-tools` (maintainer scripts/conffiles) and `bash`
(compiled payload) archives in addition to `termux-licenses`.

Evidence runs:

- Full custom-prefix bootstrap and APK build:
  `https://github.com/od-prog/termux-app/actions/runs/48752348779`
- Custom-prefix deb audit and APK validation:
  `https://github.com/od-prog/termux-app/actions/runs/48826593545`
- Cached-deb verification workflow:
  `https://github.com/od-prog/termux-app/actions/runs/48842669952`

## Verification results

The cached-deb audit workflow passed for all three proof packages:

- `termux-licenses_2.2_all.deb`: 47 payload members, only `control`, no
  conffiles, `official_prefix_occurrences=0`.
- `termux-tools_1.46.0+really1.45.0-1_aarch64.deb`: 130 payload members,
  control files `conffiles`, `control`, `preinst`; conffiles point inside the
  custom prefix; `official_prefix_occurrences=0`.
- `bash_5.3.20_aarch64.deb`: 143 payload members, control files `conffiles`,
  `control`; conffiles point inside the custom prefix;
  `official_prefix_occurrences=0`.

All three reports have `payload_root=data/data/com.termux.dev/files/usr` and
`result=PASS`. The reports also record Debian dependency metadata, including
`termux-tools` depending on `termux-core`, `termux-exec`, and `termux-am`.

## Decision

Build custom-prefix APT packages natively from the pinned upstream revision by
setting the upstream Android identity variables before the build:

- `TERMUX_APP__PACKAGE_NAME=com.termux.dev`
- `TERMUX_APP__DATA_DIR=/data/data/com.termux.dev`
- `TERMUX__ROOTFS=/data/data/com.termux.dev/files`
- `TERMUX__PREFIX=/data/data/com.termux.dev/files/usr`

Publish the resulting `.deb` files as the separate custom-prefix repository.
Do not relocate, rewrite, or re-sign packages that were built for the official
`com.termux` prefix.

The decision is conditional on the archive audit passing for simple packages,
script-bearing packages, and compiled packages. Any hard-coded official-prefix
path, escaping symlink, unsafe conffile, or payload path outside the custom
prefix blocks repository publication.

## Rejected alternatives

### Post-build relocation

Rejected. Rewriting paths after the build would have to handle ELF RPATHs,
interpreter paths, shebangs, absolute symlinks, maintainer scripts, conffiles,
embedded strings, and package metadata. A missed path would produce an
archive that passes a superficial check but fails at runtime or writes outside
the custom prefix.

### Reusing the official APT repository

Rejected. Official packages are built for `com.termux` and
`/data/data/com.termux/files/usr`. Installing them under a different Android
identity would either require relocation or would break package ownership and
path assumptions.

### Runtime-only prefix overrides

Rejected. Environment overrides cannot change the payload paths stored in
already-built Debian archives, conffiles, or maintainer scripts.

### Patching individual packages without a general audit

Rejected. Per-package fixes do not scale and do not prove that future packages
inherit the custom identity. The audit and fail-closed patches are the
repository-level controls.

## Risks and mitigations

- Maintainer scripts may contain official-prefix paths. The audit scans all
  control files; `termux-tools` provides script-bearing coverage.
- Conffiles may point at the official prefix. The audit requires conffile paths
  to start with the custom absolute prefix.
- Symlinks may escape the prefix. The audit resolves relative and absolute link
  targets and rejects targets outside the custom prefix.
- Compiled payloads may embed the official prefix. The audit scans payload file
  bytes for the official prefix; `bash` provides compiled-package coverage.
- Dependency metadata may assume the official repository. Packages are built
  together from the same pinned revision and published as one repository; the
  audit records dependency metadata for review.
- Cache reuse may restore stale debs. The cache requires a completion marker
  and verified SHA-256 sums, and its key includes the identity, pinned revision,
  builder digest, and patch hashes.
- Upstream drift may invalidate the patches. The pinned revision is verified
  before patching, and patch scripts fail closed on unexpected source shapes.

## Consequences

- The custom repository must be rebuilt from the pinned source whenever the
  upstream revision, builder digest, identity, or relevant patch changes.
- The audit is a release gate, not an optional report.
- The official F-Droid package and repository remain independent and
  untouched.
- The verification workflow is intentionally separate from the main build
  workflow so that running the audit does not invalidate the cached bootstrap
  debs.

## Proof of concept

Run `.github/workflows/verify_custom_prefix_debs.yml`. It restores the verified
custom-prefix deb cache and audits:

- `termux-licenses` for the expected simple payload and licenses tree
- `termux-tools` for maintainer-script and conffile behavior
- `bash` for a compiled payload

Each report must contain `result=PASS`, `payload_root` must equal
`data/data/com.termux.dev/files/usr`, and `official_prefix_occurrences` must be
zero. The reports and `SHA256SUMS` are uploaded as workflow artifacts.

The same checks can be run locally with `dpkg-deb` installed:

```bash
python3 scripts/ci/validate_custom_prefix_deb.py path/to/package.deb --report report.json
```

Use `--expected-package`, `--expected-architecture`, and
`--skip-licenses-check` for packages other than the licenses proof package.

The broader closure proof is `.github/workflows/build_custom_prefix_packages.yml`.
It builds `libllvm` (including `clang`), `ndk-sysroot`, `git`, `python`, `make`,
and `cmake`, then audits every generated archive and verifies dependency
resolution across the generated package set. It also applies the same guarded
`termux-tools` and `termux-exec` source patches used by the bootstrap proof
before building. See
[`custom-prefix-package-archives.md`](../custom-prefix-package-archives.md).

## Repository publication (issues #16 and #17)

Validated archives are published by
`.github/workflows/publish_custom_prefix_apt_repository.yml` to
`https://od-prog.github.io/termux-app/apt` from the `gh-pages` branch. The
repository is signed with the key whose fingerprint is
`FA3251D5B51174AC7D57F487C6BF919D85CB287B`; only the corresponding public
keyring is committed. The patched `packages/apt/build.sh` scopes trust to that
keyring with `signed-by`, and the patched `packages/termux-keyring/build.sh`
installs the key under the custom prefix. The private key and passphrase exist
only as GitHub Actions secrets. Publication is a separate gate: it re-verifies
checksums, audits, provenance, dependency closure, and the signature before an
atomic `gh-pages` commit, then proves resolution with a clean ARM64 apt client.
See [`custom-prefix-apt-repository.md`](../custom-prefix-apt-repository.md).
