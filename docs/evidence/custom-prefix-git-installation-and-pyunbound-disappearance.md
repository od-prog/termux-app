# Custom-Prefix Git Installation and pyunbound Disappearance

**Repository:** `od-prog/termux-app`  
**Environment:** Android / Termux, ARM64 (`aarch64`)  
**Investigation date:** 15 December 2026  
**Git package:** `git_2.56.1-1_aarch64.deb`  
**Successful workflow:** [GitHub Actions run 49289236309](https://github.com/od-prog/termux-app/actions/runs/49289236309)

## Executive summary

The custom-prefix Git installation was successfully completed and verified on-device without root privileges.

During the same dpkg transaction, dpkg reported:

```text
(Noting disappearance of pyunbound, which has been completely replaced.)
```

These are two separate outcomes:

1. **Installation milestone:** successful, verified non-root installation of Git into the Termux custom prefix.
2. **Package database anomaly:** the previously installed `pyunbound` record disappeared during the transaction. The behavior is consistent with dpkg's package-disappearance algorithm and may involve overlapping directory ownership, but the historical payload needed to prove the precise cause is unavailable.

The anomaly should not be described as a confirmed dpkg defect or a confirmed Git package regression.

## 1. Successful Git installation

### Package identity and environment

| Property | Verified value |
|---|---|
| Package | `git` |
| Version | `2.56.1-1` |
| Architecture | `aarch64` |
| Prefix | `/data/data/com.termux.dev/files/usr` |
| Installation UID | `10275` |
| dpkg version | `1.22.6-dirty` |

### Integrity evidence

Git archive SHA256:

```text
16831c8575e18903c1b833f11a869ea55476a6e9f2cdeab3d74a11f59b1020c7
```

Installed Git executable SHA256:

```text
3476382abed2fcb07b9796baf23cdfb8397bc4e1c965d5550bddc8375880c5ab
```

The installed executable hash matches the executable extracted from the package archive.

### Functional verification

The on-device proof recorded:

- `git --version` returned `git version 2.56.1`.
- Repository initialization succeeded.
- A commit was created successfully.
- `git fsck` passed.
- The worktree was clean.
- `dpkg --audit` was clean.

The proof artifacts were preserved under:

```text
$HOME/git-on-device-proof/result.env
$HOME/git-on-device-proof/install.log
```

The installation milestone is considered successful.

## 2. pyunbound disappearance evidence

Before the Git transaction, the package database recorded:

```text
Package: pyunbound
Status: install ok installed
Architecture: aarch64
Version: 1.26.2
Depends: python, libunbound (= 1.26.2)
```

After the transaction:

- `dpkg-query` no longer finds `pyunbound`.
- The before/after package TSV diff contains exactly two package-record changes: Git added and pyunbound removed.
- `python`, `libunbound`, and `unbound` remain installed.
- The current `pyunbound.list` and related package metadata files are absent.
- The installation log contains the complete-replacement message quoted above.

The old package control record remains available in:

```text
$PREFIX/var/lib/dpkg/status-old
$HOME/git-on-device-proof/status.before
```

These records preserve package metadata, not the original pyunbound file manifest.

## 3. Git archive inspection

The Git archive and installed manifest were inspected:

- The archive contains 484 entries.
- Its payload is rooted under the Termux custom prefix.
- It contains no Python, Unbound, pyunbound, or site-packages paths.
- Git's package control metadata declares no `Conflicts`, `Replaces`, or `Breaks` relationship involving pyunbound.

There is no evidence that the Git archive directly supplied or replaced pyunbound's Python binding files.

## 4. dpkg replacement algorithm

The exact Debian dpkg 1.22.6 source was inspected at:

- `src/main/unpack.c` — `pkg_disappear_others()`
- `src/main/archives.c` — `filesavespackage()`

The algorithm examines the file list of previously installed packages during unpacking. A package can be marked as disappeared when none of its recorded files preserve its ownership: files may be supplied by the incoming package or be owned by other installed packages. The algorithm also skips packages whose file lists contain only the root entry.

Consequently, shared directory entries do not necessarily preserve a package's installed record.

### Termux dpkg patches

The Termux dpkg recipe and selected patches were inspected:

- `packages/dpkg/build.sh`
- `dbmodify_dont_require_root.patch`
- `src-archives.c.patch`
- `lib-dpkg-path-remove.c.patch`
- `lib-dpkg-atomic-file.c.patch`

The inspected patches address Android-specific root checks, archive extraction, file removal, and atomic-file handling. None of the inspected patches directly modifies `pkg_disappear_others()` or `filesavespackage()`.

This is limited to the inspected recipe and patches; it is not a claim that every historical dpkg build has been audited.

## 5. Termux pyunbound subpackage generation

The current Termux package recipe was inspected:

- `packages/libunbound/build.sh`
- `packages/libunbound/pyunbound.subpackage.sh`
- `scripts/build/termux_create_debian_subpackages.sh`

The pyunbound subpackage definition is:

```bash
TERMUX_SUBPKG_INCLUDE="lib/python*"
TERMUX_SUBPKG_DESCRIPTION="Python bindings for Unbound"
TERMUX_SUBPKG_DEPENDS="python"
```

The parent build enables:

```text
--with-pyunbound
--without-pythonmodule
```

The subpackage-generation script expands the include pattern and moves matching paths into the subpackage staging directory. Its empty-file check applies only when the subpackage architecture is `all`. An architecture-specific subpackage can therefore be generated without regular files if its staging directory contains entries.

This makes a very small, directory-only subpackage technically possible. It does not establish that the historical 1.26.2 package actually had that content.

## 6. Python directory ownership evidence

The current installation contains:

```text
$PREFIX/lib/python3.14
$PREFIX/lib/python3.14/site-packages
```

Current package manifests show overlapping ownership:

| Package | Relevant ownership |
|---|---|
| `python` | Python version directory, standard library, and site-packages directory |
| `libxml2-python` | site-packages directory and libxml2 Python modules |
| `util-linux` | site-packages directory and libmount Python modules |
| `python-ensurepip-wheels` | ensurepip directories and bundled wheel |

The current site-packages directory is shared by `python`, `libxml2-python`, and `util-linux`. It currently contains no Unbound Python module.

This ownership arrangement makes a directory-only historical pyunbound package plausible. Current manifests cannot, however, reconstruct the files pyunbound owned before its disappearance.

## 7. Working hypothesis — not proven

The leading hypothesis is:

1. The historical pyunbound subpackage included Python directory paths through the `lib/python*` pattern.
2. Its archive may have contained only directories or entries also owned by other installed packages.
3. During the Git transaction, dpkg evaluated pyunbound's recorded files.
4. No unique file remained to preserve the pyunbound package record.
5. Dpkg therefore marked pyunbound as completely replaced.

This hypothesis is consistent with the dpkg message, current directory ownership, and the inspected dpkg source. It is not a proven reconstruction of the historical transaction.

## 8. Evidence limitations

The following historical evidence could not be recovered:

- `pyunbound_1.26.2_aarch64.deb`
- The original `pyunbound.list`
- The original `pyunbound.md5sums`
- The original `pyunbound.conffiles`
- Complete historical Termux package-repository Git history

External package indexes listed the historical 1.26.2 archive as 788 bytes, but the archive itself was not obtained or inspected. Archive size alone cannot establish its payload.

The local Termux package-repository clone is shallow, so its available Git history cannot establish when or why the subpackage definition changed.

## 9. Safety and follow-up

No package reinstallation or package-database restoration was performed to test the hypothesis.

The investigation deliberately avoided:

- Reinstalling pyunbound.
- Restoring `status.before` over the live dpkg status database.
- Removing the working Git installation.
- Running another bootstrap.
- Repeating the Git installation transaction.

The current package database reports a clean dpkg audit.

If the historical archive or manifest becomes available, it can be inspected offline to determine whether pyunbound contained unique files or only shared directory entries.

## 10. Final disposition

| Finding | Assessment |
|---|---|
| Non-root custom-prefix Git installation | **Proven successful** |
| Installed Git binary matches archive binary | **Verified** |
| Git functional tests | **Passed** |
| Git archive contains Python/Unbound files | **Not present in inspected payload** |
| pyunbound disappeared during Git transaction | **Confirmed** |
| dpkg replacement algorithm can explain the event | **Confirmed by source inspection** |
| Shared-directory ownership explains this specific event | **Plausible, unproven** |
| Historical pyunbound payload | **Unavailable** |

**Conclusion:** Accept the custom-prefix Git installation milestone as successful. Record the pyunbound disappearance as a separate package-database anomaly with a plausible dpkg replacement explanation and an explicit historical-evidence limitation. Do not characterize this incident as a confirmed dpkg defect or a confirmed Git package regression.
