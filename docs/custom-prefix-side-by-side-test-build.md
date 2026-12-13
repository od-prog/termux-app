# Custom-prefix side-by-side Termux test build

This is an experimental CI-only build path. It does not replace or modify the normal `com.termux` build.

## Identity and isolation

The workflow creates an ARM64 APK with Android application ID `com.termux.dev` and the matching Termux runtime package identity. Its private data and prefix are therefore expected under:

```text
/data/data/com.termux.dev/files/usr
```

The Java namespace remains `com.termux`; changing it would unnecessarily move application classes and break the established source/package layout.

The bootstrap is built from the pinned `termux/termux-packages` revision using its own `scripts/run-docker.sh` and `scripts/build-bootstraps.sh` scripts. The workflow changes `TERMUX_APP__PACKAGE_NAME` in that checkout before building, forces package rebuilds, and checks the resulting archive for the custom prefix before the app build consumes it.

## Run

After this PR is merged, open **Actions → Custom Prefix Side-by-Side Test Build → Run workflow**. The default upstream package-source revision is pinned to:

`4ab6d15787bd8e7bf697f78e73c008bad0037c55`

Keep the full commit SHA pinned for reproducibility. The workflow builds only ARM64 because the target device is ARM64. Artifacts are retained for 14 days and are not releases.

## Important package-repository limitation

This workflow builds the bootstrap for the custom prefix; it does **not** create and host a complete custom Termux package repository. Official Termux repository packages are compiled for the official `com.termux` prefix and must not be installed into this custom-prefix environment.

Until a separately built and maintained custom package repository is provided, use this APK to validate installation, first-launch bootstrap extraction, terminal startup and isolation only. Do not run `pkg upgrade` or install packages from the official Termux mirrors in this test app. The F-Droid `com.termux` installation remains the supported daily environment.

See [`custom-prefix-package-archives.md`](custom-prefix-package-archives.md) for the separate proof that builds and audits a representative custom-prefix package closure, including `clang`, `git`, `python`, `make`, and `cmake`. That proof does not publish an APT repository.

## Safety

- Never uninstall the F-Droid Termux app to install this test APK.
- Never change the official app's application ID, signing key or data directory.
- Do not publish this custom-prefix APK as a production release.
- Remove only the `com.termux.dev` test app if the experiment is no longer needed; its own app data will be removed with it.


## Pinned-upstream bootstrap compatibility patch

The pinned upstream revision `4ab6d15787bd8e7bf697f78e73c008bad0037c55` references
`TERMUX_BUILT_PACKAGES_DIRECTORY_FOR_ARCH` in the forced-build cleanup block without
initializing it. The sourced `termux_step_handle_buildarch` helper does not define
that variable. With an empty value, the cleanup glob can expand to filesystem-root
entries.

Before running the upstream bootstrap builder, CI applies the narrowly scoped
`scripts/ci/patch_upstream_bootstrap.py` compatibility patch to the checked-out
copy of `scripts/build-bootstraps.sh`. It:

- requires exactly one expected upstream cleanup block and refuses source drift or an existing assignment;
- aliases the missing cleanup variable to the configured
  `TERMUX_BUILT_PACKAGES_DIRECTORY` only inside the forced-build cleanup block;
- requires the configured value to be non-empty and exactly
  `/data/data/.built-packages`, rejects a symlinked target, creates the directory,
  and verifies it is a real directory before deleting marker files;
- redirects the final `bootstrap-aarch64.zip` move into the build output
  directory, because the restricted AppArmor profile loaded by `run-docker.sh`
  denies writes to other paths in the mounted checkout, and fails the build if
  the archive was not actually moved;
- pins the nano source URL to `https://ftp.gnu.org/gnu/nano/`, because the
  `ftpmirror.gnu.org` redirect can land on a mirror with a certificate that does
  not match the mirror hostname;
- exports the custom Termux identity variables required by the pinned
  `termux-tools` autotools configure script, which otherwise falls back to the
  production `com.termux` prefix for its generated login, package-manager, and
  maintenance scripts;
- adds a guarded `termux-exec` source rewrite that replaces production-prefix
  examples in its installed headers and helper scripts with the custom prefix;
- leaves the pinned upstream commit unchanged and records the patched script SHA-256
  as a build artifact.

The patch is applied only inside the ephemeral Actions checkout. It does not modify
the upstream repository or the pinned revision. Tests cover source-drift and
duplicate-assignment refusal, the single archive-move redirection into the output
directory, the custom-prefix environment export, the termux-exec source rewrite,
plus shell-level checks that a valid temporary directory is cleaned and empty,
unexpected, or symlinked targets are rejected before cleanup.

## Gradle dependency cache

The pinned `termux-am` package builds with Gradle, which downloads dependencies at
build time. CI stores that download cache and reuses it across workflow runs.

The cache is kept at `output/.ci-gradle-cache` inside the pinned checkout. The
restricted AppArmor profile loaded by `run-docker.sh` only permits writes under
`/home/builder/termux-packages/output`; a cache at the checkout root fails with
`Permission denied` even when the host directory is world-writable. The leading
dot also keeps the directory out of the coarse `rm -f output/*` bootstrap cleanup.

Before the full bootstrap build, CI creates and widens the cache directory, then
runs a short container-side write probe using the same restricted profile. A
permission or profile regression therefore fails in seconds instead of after a long
package build. The `actions/cache` key includes the runner OS, architecture, custom
package identity, pinned upstream revision, and hashes of the relevant build-script
inputs.

## Cached custom-built packages

The bootstrap build compiles the dependency tree from the pinned sources, which is
the slowest part of the job. When the cache is valid, CI reuses the `.deb` files
produced by a previous successful build instead of recompiling them.

The cache key includes the runner OS, architecture, custom package identity, pinned
`termux-packages` revision, the resolved digest of the builder image, and hashes of
the workflow and patch scripts. The builder image is pulled and pinned by digest for
the run, so a toolchain change invalidates the cache instead of mixing artifacts.

Cached debs are stored under `output/.ci-deb-cache` with a SHA-256 manifest and a
completeness marker. Before reuse, CI verifies the manifest and the deb files; if the
cache is missing, incomplete, or corrupt, the job falls back to a full source build.
The `.reuse-debs` marker is created only after that validation, and the patched
bootstrap script skips a package only when its deb passes `dpkg-deb` validation.

Use the `force_rebuild` workflow input to ignore the cache and force the previous
build-everything behavior (`-f`). If a cache entry is corrupt and repeated runs keep
restoring it, delete that cache entry in the Actions cache list, or bump the
`termux-debs-v1` key version in the workflow, and re-run.
