# CZ package support policy

Package presence in the APT repository is not proof of support. The catalogue uses four distinct states:

- **supported** — the exact package version passed the required install, execute, upgrade, remove, rollback and repair checks on a declared CZ Android/arm64 target, against signature-verified repository metadata.
- **experimental** — package is present in the signed index but has no package-specific device acceptance report.
- **unverified** — evidence exists but is incomplete, failed, unsigned, for the wrong app/prefix/architecture, or otherwise cannot establish support.
- **unavailable** — package architecture does not match the requested target.

Generate a conservative catalogue from the Packages index extracted from verified repository evidence:

```sh
python3 scripts/ci/build_custom_prefix_package_support_catalogue.py \
  --packages-index path/to/verified/Packages \
  --architecture aarch64 \
  --output package-support-catalogue.json
```

To promote a package, supply an evidence JSON with:
- target `app_package=com.termux.dev`, exact CZ prefix and `architecture=aarch64`, `abi=arm64-v8a`;
- repository `signature_verified=true` and a 40-character source commit;
- package-specific `result=PASS`, all six lifecycle checks true, a SHA-256 hash of the device report and a test-run reference.

No missing or generic CI evidence can mark a package supported. Packages without evidence remain experimental; failed or mismatched evidence remains unverified. The generator rejects evidence for package names absent from the signed index.
