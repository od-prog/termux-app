# G6 — Developer toolchain validation

## Objective

Prove practical, reproducible workflows for Python, JavaScript, TypeScript,
Rust, C/C++, Git and SSH. Version banners alone are not acceptance evidence.

## Automated sample coverage

| Toolchain | Sample project | Evidence |
|---|---|---|
| Python | tools/developer-toolchain/samples/python | Standard-library unittest |
| JavaScript | samples/javascript | Node built-in test runner |
| TypeScript | samples/typescript | Strict tsc no-emit compilation |
| Rust | samples/rust | Cargo tests with locked dependencies |
| C/C++ | samples/cpp | C11 and C++17 CMake builds plus CTest |
| Git | generated temporary repositories | init, commit, local push, clone and content verification |
| SSH | generated temporary Ed25519 keys | public-key derivation, fingerprint, client config parse and authenticated loopback when sshd is available |

Run from the repository root:

    python3 tools/developer-toolchain/validate.py --all

Run one suite with --only python, javascript, typescript, rust, cpp, git or ssh.

All build output, repositories, keys and server configuration are temporary.
The validator does not read or replace existing SSH keys/configuration, modify
Git user configuration, touch project files, or write to a Termux prefix.

## CI and Android acceptance

The G6 workflow provisions a clean Linux runner and executes the same checked-in
validator. A hosted Linux pass is not proof that tools are packaged for Android
or work on arm64 inside CZ.

After CI passes, a separate non-destructive CZ device run must:
- Confirm actual CZ APT package availability and record package versions for
  Python, Node.js/npm, TypeScript, Rust/Cargo, C/C++ compiler, CMake, Git,
  OpenSSH client and ssh-keygen.
- Build and run the same sample projects inside the actual CZ prefix.
- Verify Git local operations and SSH key generation plus loopback login.
- Record Android API, ABI, tool versions, output, exit codes, resource and disk
  usage.
- Use disposable test directories only; never modify official Termux, existing
  CZ projects, user SSH keys or personal configuration.

## Acceptance gates

- [ ] G6.1 Python sample tests pass.
- [ ] G6.2 JavaScript and strict TypeScript sample tests pass.
- [ ] G6.3 Rust sample builds and tests pass.
- [ ] G6.4 C/C++ sample builds and CTest passes.
- [ ] G6.5 Git init/commit/push/clone workflow passes.
- [ ] G6.6 SSH key/client checks and authenticated loopback server pass.
- [ ] G6.7 All seven suites pass in clean Linux CI.
- [ ] G6.8 All seven suites pass inside CZ on Android/arm64 with evidence.

G6 remains IN PROGRESS until G6.8 is complete. CI success alone does not
establish an Android/Termux support claim.
