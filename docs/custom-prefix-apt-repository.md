# Custom-prefix APT repository

This document defines how validated custom-prefix `.deb` archives become the
signed APT repository used by the `com.termux.dev` app. It implements issues
#16 and #17; archive production is covered by
[`custom-prefix-package-archives.md`](custom-prefix-package-archives.md).

## Location and trust root

- Base URL: `https://od-prog.github.io/termux-app/apt`
- Suite/component/architecture: `stable main aarch64`
- Hosting: the `gh-pages` branch of `od-prog/termux-app`; GitHub Pages serves
  the branch root, so the repository lives under `/apt/`.
- Signing key fingerprint:
  `FA3251D5B51174AC7D57F487C6BF919D85CB287B`
- Public keyring:
  `scripts/ci/apt/custom-prefix-archive-keyring.gpg` (committed)
- Private key and passphrase: GitHub Actions secrets `APT_SIGNING_KEY` and
  `APT_SIGNING_PASSPHRASE`. The expected fingerprint is committed in
  `scripts/ci/apt/fingerprint.txt`; the repository variable
  `APT_SIGNING_KEY_FINGERPRINT` is only a fallback if no fingerprint file is
  supplied.

The public keyring is installed by the patched `termux-keyring` package and the
bootstrap `sources.list` scopes trust to it with `signed-by`:

```text
deb [signed-by=/data/data/com.termux.dev/files/usr/etc/apt/trusted.gpg.d/custom-prefix-archive.gpg] https://od-prog.github.io/termux-app/apt stable main
```

Packages are built for the custom prefix; the official `com.termux`
installation and its repository are never modified.

## Repository layout

```text
apt/
  dists/stable/Release
  dists/stable/InRelease
  dists/stable/Release.gpg
  dists/stable/main/binary-aarch64/Packages
  dists/stable/main/binary-aarch64/Packages.gz
  dists/stable/main/binary-aarch64/by-hash/SHA256/<digest>
  pool/main/<package>/<archive>.deb
  custom-prefix-archive-keyring.gpg
  manifest.json
```

- `Packages` and `Release` are generated deterministically: archives are sorted,
  `Packages.gz` uses mtime 0, and `Date` honours `SOURCE_DATE_EPOCH` when set.
- `Release` declares `Acquire-By-Hash: yes` and checksums both indexes.
- Pool filenames are normalized: `%3A`/`:` (including Debian epoch separators)
  become `_` before the first `%`/`:` pass, and any remaining `:` or `%` also
  become `_`, so HTTP and artifact filename restrictions cannot make an index
  entry unfetchable.
- `manifest.json` records the source ref, builder digest, workflow hash, app
  commit, build run, and every published archive's SHA-256.

## Pipeline

`.github/workflows/publish_custom_prefix_apt_repository.yml` is manually
dispatched with the successful build run id and its app commit. It:

1. Verifies the source run succeeded with the expected workflow and event; the
   expected commit is bound by provenance validation rather than run `headSha`.
2. Downloads the archive artifact and validates `SHA256SUMS`, audit coverage,
   provenance records, build-log hashes, and the generated-package allowlist.
3. Re-runs `validate_custom_prefix_deb.py` and the package-set dependency audit
   independently, so the repository does not trust build-time reports alone.
   License verification is not performed (`licenses_check: false`) and is not
   claimed as verified.
4. Generates the repository with `scripts/ci/apt_repository.py generate`.
5. Signs `Release` with `scripts/ci/sign_apt_repository.sh`, which refuses to run
   unless the private key fingerprint matches the committed public keyring.
6. Verifies the signed repository with
   `scripts/ci/apt_repository.py verify --require-signature`.
7. Commits the signed tree atomically to `gh-pages` and waits until the public
   `InRelease` matches the signed staging copy byte for byte.
8. Runs a clean-client job on `ubuntu-24.04-arm` with an empty dpkg status
   database: `apt-get update`, simulation, and `--download-only` of `coreutils`
   must all resolve solely from this repository and key.

Local generation and verification (requires `dpkg-deb` for generation and
`gpg` for signature checks):

```sh
python3 scripts/ci/apt_repository.py generate \
  --debs path/to/debs --out staging/apt \
  --repo-url https://od-prog.github.io/termux-app/apt \
  --source-ref 4ab6d15787bd8e7bf697f78e73c008bad0037c55 \
  --builder-digest sha256:... \
  --workflow-hash <hash> \
  --commit <app-commit> \
  --run-id <run-id> --run-attempt <attempt> \
  --public-key scripts/ci/apt/custom-prefix-archive-keyring.gpg

APT_SIGNING_PASSPHRASE='<passphrase>' \
APT_TRUSTED_FINGERPRINT_FILE=scripts/ci/apt/fingerprint.txt \
bash scripts/ci/sign_apt_repository.sh \
  staging/apt path/to/private-key.asc \
  scripts/ci/apt/custom-prefix-archive-keyring.gpg

python3 scripts/ci/apt_repository.py verify \
  --repo staging/apt --require-signature \
  --keyring scripts/ci/apt/custom-prefix-archive-keyring.gpg
```

The local signing key must match `scripts/ci/apt/fingerprint.txt` and be present
in the committed keyring; the signing script rejects any other key.

## Failure behavior

Publication fails closed when any of the following is true:

- an archive, audit report, provenance record, or build log is missing,
  duplicated, or inconsistent with `SHA256SUMS`;
- a provenance record names a different source ref, builder digest, commit, or
  prefix than the requested run;
- a package architecture is not `aarch64` or `all`;
- a `Packages` entry points outside `pool/main/`, is duplicated, or has a
  size/hash mismatch;
- a pool archive is not indexed;
- a dependency clause has no satisfying package or virtual provider;
- `Release` fields are missing, a checksum does not match, or the signature is
  missing or made by a key other than the committed fingerprint.

The previous published repository remains in place when generation, signing, or
verification fails because the gh-pages commit is only created after all checks
pass.

## Key rotation

1. Generate a new key offline and protect it with a passphrase.
2. Commit the new public keyring and fingerprint, replacing the old files.
3. Update the `APT_SIGNING_KEY`, `APT_SIGNING_PASSPHRASE`, and
   `APT_SIGNING_KEY_FINGERPRINT` values.
4. Run the publish workflow; the signing script verifies the new private key
   matches the committed public key before signing.
5. Rebuild the bootstrap/APK so the new keyring ships inside `termux-keyring`.
6. Keep the previous public key in the keyring during a transition if clients
   must verify both old and new metadata; remove it only after all supported
   installs have updated.

A repository signed with an uncommitted key is rejected by both the workflow
verification step and the on-device `signed-by` configuration.

## Clean-device proof (issue #19)

`.github/workflows/custom_prefix_apt_device_test.yml` runs on a self-hosted
runner labelled `self-hosted, android, arm64` with adb access to an ARM64
device. It installs the custom APK, waits for first-run bootstrap, then runs
inside the app:

- `apt-get update` and `apt-get check`
- install of `clang`, `git`, `python`, `make`, and `cmake`
- version/executable checks for all five
- a genuine downgrade-to-upgrade transition for Git (the installed fixture
  version is lower than the repository version, and APT must report an upgrade)
- `dpkg -L` verification that installed paths stay under the custom prefix
- rejection of any official Termux repository reference in `etc/apt`

It records device properties, the APK hash, package-manager output, and a
`device-report.json`. The successful acceptance run
[50687602634](https://github.com/od-prog/termux-app/actions/runs/50687602634)
tested the TECNO KM5 (Android 15, ARM64), installed clang/git/python/make/cmake,
and upgraded Git from `2.56.1-1~downgradeproof` to `2.56.1-1` (`1 upgraded`).
Its device report artifact is 17391148704 with SHA-256
`ea38084dcd0efb8c654a63f603908b8931b1190b9e57cc6c0141bb113e163ea8`.
The run used APK build 50428110334 at app commit
`1a6c1efd25969c9397ee96253ed793f5b6ff98dd`, reusable workflow
`master@905dc31`, and device script
`fix/genuine-upgrade-proof-20261221@bda031b`. Preserve these source refs when
citing or reproducing the result; a passing run does not imply every workstation
profile has been validated.

## Release gate (issue #20)

`.github/workflows/custom_prefix_release_gate.yml` must pass before an APK is
marked workstation-ready. It checks:

- APK package identity is exactly `com.termux.dev` (via `aapt`) and the binary
  manifest contains the custom identity.
- The embedded bootstrap has exactly one active `sources.list` entry, scoped with
  `signed-by` to the committed key, pointing only at the custom repository, with
  `stable main`; the architecture is checked via `TERMUX_PACKAGE_ARCH=aarch64`
  in the second-stage script.
- The bootstrap keyring matches the committed public keyring byte for byte and
  the second-stage script has no unsubstituted placeholders and initializes
  `TERMUX_PACKAGE_MANAGER=apt` / `TERMUX_PACKAGE_ARCH=aarch64`.
- APT evidence manifest matches the requested repository, commit, and source
  ref; `InRelease` verifies against the committed keyring; Release index
  checksums, manifest-to-index archive hashes, required packages, and index
  coverage all match.
- A clean-device report exists with an ARM64/aarch64 ABI and all installation,
  dependency, binary, upgrade, prefix, and official-repository checks passing.

Unsigned metadata (when `InRelease` does not verify against the committed
keyring), checksum-invalid indexes or manifest-to-index archive hashes,
official-prefix repository references, unexpected suite/component/architecture/
prefix/key values, and missing provenance fields or device evidence fail the
job. The gate writes a report artifact with the APK and bootstrap SHA-256 plus
the pinned source revision. The recorded release gate passed in
[run 50651358248](https://github.com/od-prog/termux-app/actions/runs/50651358248)
for app candidate `1a6c1efd25969c9397ee96253ed793f5b6ff98dd`.


## Workstation integration

The [Termux mobile workstation repository](https://github.com/od-prog/Termux-as-a-mobile-Linux-development-workstation)
owns product-level setup, package profiles, workspace behavior, device support
claims, and workstation release evidence. This repository owns the
`com.termux.dev` app, custom-prefix bootstrap and packages, signed APT
repository, and app-level acceptance.

Use the workstation's
[cross-repository delivery crosswalk](https://github.com/od-prog/Termux-as-a-mobile-Linux-development-workstation/blob/main/docs/delivery-crosswalk.md)
as the shared ownership/evidence index. Keep implementation and acceptance
criteria in the owning repository's existing issues; link across repositories
rather than duplicating issues. For a handoff, include exact app/package source
revisions, artifact IDs and hashes, workflow runs, device profile, and any
remaining untested workstation criteria.
