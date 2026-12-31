#!/usr/bin/env python3
"""Reproducible, isolated developer-toolchain smoke tests for CZ."""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "samples"

def run(label, command, cwd=None, env=None):
    print(f"\n== {label} ==", flush=True)
    print("$ " + " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)

def require(*commands):
    missing = [name for name in commands if shutil.which(name) is None]
    if missing:
        raise RuntimeError("Missing required tools: " + ", ".join(missing))

def python_test():
    require("python3")
    run("Python / unittest", ["python3", "-m", "unittest", "-v", "test_sample.py"], SAMPLES / "python")

def javascript_test():
    require("node", "npm")
    run("JavaScript / Node test runner", ["npm", "test", "--", "--test-reporter=spec"], SAMPLES / "javascript")

def typescript_test():
    require("tsc")
    run("TypeScript / strict compiler", ["tsc", "--project", "tsconfig.json"], SAMPLES / "typescript")

def rust_test():
    require("cargo", "rustc")
    run("Rust / Cargo tests", ["cargo", "test", "--locked"], SAMPLES / "rust")

def cpp_test():
    require("cmake", "c++")
    with tempfile.TemporaryDirectory(prefix="cz-cpp-build-") as temporary:
        build = Path(temporary) / "build"
        run("C++ / CMake configure", ["cmake", "-S", str(SAMPLES / "cpp"), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release"])
        run("C++ / compile", ["cmake", "--build", str(build), "--parallel", "2"])
        run("C++ / CTest", ["ctest", "--test-dir", str(build), "--output-on-failure"])

def git_test():
    require("git")
    with tempfile.TemporaryDirectory(prefix="cz-git-test-") as temporary:
        root = Path(temporary)
        bare, work, clone = root / "remote.git", root / "work", root / "clone"
        run("Git / create isolated bare remote", ["git", "init", "--bare", str(bare)])
        run("Git / initialize sample", ["git", "init", str(work)])
        env = os.environ.copy()
        env.update({"GIT_AUTHOR_NAME": "CZ Toolchain Test", "GIT_AUTHOR_EMAIL": "cz-test@example.invalid",
                    "GIT_COMMITTER_NAME": "CZ Toolchain Test", "GIT_COMMITTER_EMAIL": "cz-test@example.invalid"})
        (work / "README.md").write_text("# CZ Git sample\n", encoding="utf-8")
        run("Git / stage", ["git", "add", "README.md"], work, env)
        run("Git / commit", ["git", "commit", "-m", "test: initial sample"], work, env)
        run("Git / add local remote", ["git", "remote", "add", "origin", str(bare)], work)
        run("Git / push", ["git", "push", "-u", "origin", "HEAD"], work, env)
        run("Git / clone", ["git", "clone", str(bare), str(clone)])
        if (clone / "README.md").read_text(encoding="utf-8") != "# CZ Git sample\n":
            raise RuntimeError("Git clone content mismatch")

def ssh_test():
    require("ssh", "ssh-keygen")
    with tempfile.TemporaryDirectory(prefix="cz-ssh-test-") as temporary:
        root = Path(temporary)
        private = root / "id_ed25519"
        run("SSH / generate disposable Ed25519 key", ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "cz-toolchain-test", "-f", str(private)])
        run("SSH / derive public key", ["ssh-keygen", "-y", "-f", str(private)])
        run("SSH / fingerprint", ["ssh-keygen", "-lf", str(private) + ".pub"])
        config = root / "client_config"
        config.write_text(f"Host cz-toolchain-local\n  HostName 127.0.0.1\n  User nobody\n  IdentityFile {private}\n  IdentitiesOnly yes\n  BatchMode yes\n", encoding="utf-8")
        run("SSH / parse isolated client config", ["ssh", "-G", "-F", str(config), "cz-toolchain-local"])
        sshd = shutil.which("sshd")
        if sshd and (os.geteuid() == 0 or shutil.which("sudo")):
            ssh_loopback_test(root, private, sshd)
        else:
            print("SSH server round-trip: SKIPPED (sshd or privilege escalation unavailable)")

def ssh_loopback_test(root, private, sshd):
    import pwd
    username = f"czg4ssh{os.getpid()}"
    elevated = os.geteuid() != 0
    prefix = ["sudo", "-n"] if elevated else []
    subprocess.run(prefix + ["useradd", "-M", "-s", "/bin/sh", "-p", "x", username],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        account = pwd.getpwnam(username)
        root.chmod(0o755)
        authorized = root / "authorized_keys"
        authorized.write_text(private.with_name(private.name + ".pub").read_text(encoding="utf-8"), encoding="utf-8")
        authorized.chmod(0o644)
        host_key = root / "host_ed25519"
        run("SSH / create disposable host key", ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(host_key)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server_config = root / "sshd_config"
        server_config.write_text(
            f"Port {port}\nListenAddress 127.0.0.1\nHostKey {host_key}\nPidFile {root / 'sshd.pid'}\n"
            f"AuthorizedKeysFile {authorized}\nPubkeyAuthentication yes\n"
            f"PasswordAuthentication no\nKbdInteractiveAuthentication no\nUsePAM no\n"
            f"StrictModes no\nAllowUsers {account.pw_name}\nLogLevel VERBOSE\n", encoding="utf-8")
        # Guard against regressions where escaped backslash-n sequences are written literally.
        first_line = server_config.read_text(encoding="utf-8").splitlines()[0]
        if first_line != f"Port {port}":
            raise RuntimeError(f"Invalid generated sshd_config first line: {first_line!r}")
        run("SSH / validate server config", [sshd, "-t", "-f", str(server_config)])
        process = subprocess.Popen(prefix + [sshd, "-D", "-e", "-f", str(server_config)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    if process.poll() is not None:
                        raise RuntimeError("sshd exited before listening")
                    time.sleep(0.1)
            else:
                raise RuntimeError("sshd did not start")
            result = subprocess.run(["ssh", "-F", "/dev/null", "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes",
                "-o", f"IdentityFile={private}", "-o", "ConnectTimeout=5", "-p", str(port),
                f"{account.pw_name}@127.0.0.1", "printf CZ_SSH_OK"], check=True,
                capture_output=True, text=True, timeout=15)
            if "CZ_SSH_OK" not in result.stdout:
                raise RuntimeError("SSH authenticated command returned unexpected output")
            print("SSH authenticated loopback command: " + result.stdout.strip(), flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    finally:
        subprocess.run(prefix + ["userdel", username], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

TESTS = {"python": python_test, "javascript": javascript_test, "typescript": typescript_test,
         "rust": rust_test, "cpp": cpp_test, "git": git_test, "ssh": ssh_test}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--only", choices=sorted(TESTS))
    args = parser.parse_args()
    if args.all == bool(args.only):
        parser.error("choose exactly one of --all or --only")
    selected = list(TESTS) if args.all else [args.only]
    failed = []
    for name in selected:
        try:
            TESTS[name]()
            print(f"RESULT {name}: PASS", flush=True)
        except (subprocess.CalledProcessError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            failed.append(name)
            print(f"RESULT {name}: FAIL ({error})", file=sys.stderr, flush=True)
    print("\nSUMMARY")
    for name in selected:
        print(f"{name}: {'FAIL' if name in failed else 'PASS'}")
    return 1 if failed else 0

if __name__ == "__main__":
    raise SystemExit(main())
