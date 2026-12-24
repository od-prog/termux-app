import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collect_custom_prefix_apt_device_diagnostics import (
    CommandResult,
    collect_diagnostics,
    filter_logcat,
    run_command,
    sanitize,
)

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "ci" / "run_custom_prefix_apt_device_test.sh"
WORKFLOW = REPO / ".github" / "workflows" / "custom_prefix_apt_device_test.yml"
SERIAL = "FAKESERIAL123456"
EMAIL = "person@example.com"
TOKEN = "ghp_" + "A" * 36


def find_bash() -> str | None:
    if os.name == "nt":
        for candidate in (
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files\Git\usr\bin\bash.exe",
        ):
            if Path(candidate).is_file():
                return candidate
        return None
    return shutil.which("bash")


BASH = find_bash()


class SanitizeTests(unittest.TestCase):
    def test_redacts_serial_tokens_credentials_and_personal_identifiers(self):
        text = "\n".join(
            [
                f"device_serial={SERIAL}",
                f"email={EMAIL}",
                f"token={TOKEN}",
                "Authorization: Basic dXNlcjpwYXNz",
                "Bearer abcdefghijklmnop",
                "https://user:password@example.invalid/repo",
                "phone=+254712345678",
                r"C:\Users\alice\project",
                "/home/alice/.ssh/id_ed25519",
                "https://od-prog.github.io/termux-app/apt stable main",
                "package=com.termux.dev",
            ]
        )
        cleaned = sanitize(text, (SERIAL,))
        for secret in (
            SERIAL,
            EMAIL,
            TOKEN,
            "dXNlcjpwYXNz",
            "abcdefghijklmnop",
            "user:password",
            "+254712345678",
            "alice",
        ):
            self.assertNotIn(secret, cleaned)
        self.assertIn("https://od-prog.github.io/termux-app/apt", cleaned)
        self.assertIn("package=com.termux.dev", cleaned)

    def test_redaction_is_idempotent_and_preserves_benign_text(self):
        once = sanitize(f"serial {SERIAL} email={EMAIL}", (SERIAL,))
        twice = sanitize(once, (SERIAL,))
        self.assertEqual(once, twice)
        self.assertIn("serial <redacted-serial>", once)


class LogcatFilterTests(unittest.TestCase):
    def test_keeps_target_failure_signals_and_drops_unrelated_noise(self):
        output = "\n".join(
            [
                "12-23 10:48:40.000  1676  1676 I am_proc_start: [0,100,10345,com.termux.dev]",
                "12-23 10:48:59.000   501   501 I lowmemorykiller: Kill 'com.termux.dev' (1234), uid 10345",
                "12-23 10:49:00.000  1676  1676 I am_kill: [0,1234,com.termux.dev,400,low memory,12345]",
                "12-23 10:49:01.000  1676  1676 E PackageManager: Failed to install com.termux.dev",
                "12-23 10:49:02.000   501   501 I lowmemorykiller: TranMemoryInfo: kswapd reclaim amount : 12213 pages",
                "12-23 10:49:03.000  1676  1676 I am_proc_died: [0,999,com.other.app,400,10]",
                "12-23 10:49:04.000  1676  1676 I ActivityManager: Start proc com.other.app",
                "12-23 10:49:05.000  1676  1676 E AndroidRuntime: Process: com.termux.dev, PID: 1234",
                "12-23 10:49:06.000   999   999 I other: email person@example.com",
            ]
        )
        oldest, newest, total, relevant, matched = filter_logcat(
            output, "com.termux.dev"
        )
        self.assertEqual(oldest, "12-23 10:48:40.000")
        self.assertEqual(newest, "12-23 10:49:06.000")
        self.assertEqual(total, 9)
        self.assertEqual(matched, 4)
        self.assertEqual(len(relevant), 4)
        joined = "\n".join(relevant)
        self.assertIn("lowmemorykiller: Kill 'com.termux.dev'", joined)
        self.assertIn("am_kill", joined)
        self.assertIn("PackageManager: Failed to install com.termux.dev", joined)
        self.assertIn("AndroidRuntime: Process: com.termux.dev", joined)
        self.assertNotIn("com.other.app", joined)
        self.assertNotIn("TranMemoryInfo", joined)
        self.assertNotIn("person@example.com", joined)

    def test_caps_emitted_relevant_lines(self):
        lines = [
            f"12-23 10:49:{index % 60:02d}.000 1 1 I am_kill: [0,{index},com.termux.dev,400,low memory,1]"
            for index in range(250)
        ]
        *_, relevant, matched = filter_logcat("\n".join(lines), "com.termux.dev")
        self.assertEqual(matched, 250)
        self.assertEqual(len(relevant), 200)


class CommandTimeoutTests(unittest.TestCase):
    def test_timeout_is_recorded_without_raising(self):
        expired = subprocess.TimeoutExpired(
            ["adb", "shell"], 1.5, output=b"partial out", stderr=b"partial err"
        )
        with mock.patch(
            "collect_custom_prefix_apt_device_diagnostics.subprocess.run",
            side_effect=expired,
        ):
            result = run_command(["adb", "shell"], 1.5)
        self.assertEqual(result.returncode, 124)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.stdout, "partial out")
        self.assertIn("timed out after 1.5s", result.stderr)
        self.assertIn("partial err", result.stderr)


class CollectorTests(unittest.TestCase):
    def test_refuses_existing_diagnostics_directory_without_deleting_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            diag = root / "diagnostics"
            diag.mkdir()
            old_evidence = diag / "old-evidence.txt"
            old_evidence.write_text("preserve me\n", encoding="utf-8")
            with mock.patch(
                "collect_custom_prefix_apt_device_diagnostics.run_command"
            ) as mocked_run:
                with self.assertRaises(FileExistsError):
                    collect_diagnostics(
                        root,
                        app_package="com.termux.dev",
                        prefix="/data/data/com.termux.dev/files/usr",
                        exit_status=1,
                        timeout=1,
                    )
            mocked_run.assert_not_called()
            self.assertEqual(
                old_evidence.read_text(encoding="utf-8"), "preserve me\n"
            )
            self.assertEqual(
                sorted(path.name for path in diag.iterdir()), ["old-evidence.txt"]
            )

    def _fake_run(self, calls):
        def run(argv, timeout, input_text=None):
            calls.append((list(argv), input_text))
            if argv[-2:] == ["devices", "-l"]:
                return CommandResult(
                    list(argv),
                    0,
                    "List of devices attached\n"
                    f"{SERIAL}\tdevice product:fake model:fake device:fake transport_id:1\n",
                    "",
                )
            if argv[-1] == "get-state":
                return CommandResult(list(argv), 0, "device\n", "")
            if "logcat" in argv:
                return CommandResult(
                    list(argv),
                    0,
                    "\n".join(
                        [
                            "12-23 10:48:58.000  1676  1676 I lowmemorykiller: Kill 'com.termux.dev' (1234), uid 10345",
                            "12-23 10:48:59.000  1676  1676 I am_proc_died: [0,999,com.other.app,400,10]",
                            f"12-23 10:49:00.000  1676  1676 E PackageManager: Failed com.termux.dev email={EMAIL}",
                        ]
                    )
                    + "\n",
                    "",
                )
            if "shell" in argv:
                script = input_text or ""
                if "sys.usb.state" in script:
                    return CommandResult(list(argv), 0, "sys.usb.state=mtp,adb\n", "")
                if "dpkg --audit" in script:
                    return CommandResult(
                        list(argv),
                        0,
                        f"=== dpkg --audit ===\ndpkg_audit_rc=0\nserial={SERIAL}\n"
                        f"email={EMAIL}\nAuthorization: Basic dXNlcjpwYXNz\n",
                        "",
                    )
                if "sources.list" in script:
                    return CommandResult(
                        list(argv),
                        0,
                        "deb https://od-prog.github.io/termux-app/apt stable main\n"
                        "https://user:password@example.invalid/repo\n"
                        f"email={EMAIL}\n",
                        "",
                    )
                if "df -h" in script:
                    return CommandResult(
                        list(argv),
                        0,
                        "/dev/block/dm-79 106G 99G 6.2G 95% /data/user/0\n",
                        "",
                    )
            raise AssertionError(f"unexpected adb call: {argv!r}")

        return run

    def test_report_is_redacted_read_only_and_records_exit_status(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            calls = []
            with mock.patch(
                "collect_custom_prefix_apt_device_diagnostics.run_command",
                side_effect=self._fake_run(calls),
            ):
                summary = collect_diagnostics(
                    root,
                    app_package="com.termux.dev",
                    prefix="/data/data/com.termux.dev/files/usr",
                    exit_status=255,
                    adb="adb",
                    timeout=2,
                )
            diag = root / "diagnostics"
            self.assertTrue((diag / "summary.json").is_file())
            self.assertEqual(
                (diag / "exit-status.txt").read_text(encoding="utf-8"),
                "exit_status=255\n",
            )
            self.assertTrue(summary["read_only"])
            self.assertEqual(summary["exit_status"], 255)
            self.assertTrue(summary["device_online"])
            self.assertEqual(summary["files"], sorted(summary["files"]))
            self.assertIn("storage.txt", summary["files"])
            self.assertIn("dpkg-state.txt", summary["files"])
            self.assertIn("apt-configuration.txt", summary["files"])
            self.assertIn("logcat-relevant.txt", summary["files"])

            all_report = "\n".join(
                path.read_text(encoding="utf-8")
                for path in sorted(diag.iterdir())
                if path.is_file()
            )
            for secret in (
                SERIAL,
                EMAIL,
                TOKEN,
                "dXNlcjpwYXNz",
                "user:password",
            ):
                self.assertNotIn(secret, all_report)
            self.assertIn("https://od-prog.github.io/termux-app/apt", all_report)
            self.assertIn("Kill 'com.termux.dev'", all_report)
            self.assertIn("PackageManager: Failed com.termux.dev", all_report)
            self.assertNotIn("com.other.app", all_report)

            allowed_top = {"devices", "get-state", "shell", "logcat"}
            for argv, _ in calls:
                self.assertEqual(argv[0], "adb")
                self.assertIn(argv[1], allowed_top)
            for entry in summary["commands"]:
                command = entry["command"]
                for forbidden in (
                    " install",
                    " uninstall",
                    " apt-get",
                    " dpkg --configure",
                    " reconfigure",
                    " push",
                    " monkey",
                ):
                    self.assertNotIn(forbidden, command)

    def test_offline_device_skips_remote_commands_but_writes_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            calls = []

            def fake_run(argv, timeout, input_text=None):
                calls.append((list(argv), input_text))
                if argv[-2:] == ["devices", "-l"]:
                    return CommandResult(list(argv), 0, "List of devices attached\n", "")
                if argv[-1] == "get-state":
                    return CommandResult(list(argv), 1, "", "error: no devices/emulators found\n")
                raise AssertionError(f"unexpected call for offline device: {argv!r}")

            with mock.patch(
                "collect_custom_prefix_apt_device_diagnostics.run_command",
                side_effect=fake_run,
            ):
                summary = collect_diagnostics(
                    root,
                    app_package="com.termux.dev",
                    prefix="/data/data/com.termux.dev/files/usr",
                    exit_status=42,
                    timeout=1,
                )
            self.assertFalse(summary["device_online"])
            self.assertTrue(summary["logcat"]["skipped"])
            self.assertEqual(summary["exit_status"], 42)
            self.assertEqual(len(calls), 2)
            diag = root / "diagnostics"
            self.assertIn(
                "skipped",
                (diag / "storage.txt").read_text(encoding="utf-8"),
            )
            self.assertEqual(
                (diag / "exit-status.txt").read_text(encoding="utf-8"),
                "exit_status=42\n",
            )


class ScriptAndWorkflowContractTests(unittest.TestCase):
    def test_script_collects_on_failure_and_preserves_original_status(self):
        text = SCRIPT.read_text(encoding="utf-8")
        trap_index = text.index("trap on_exit EXIT")
        wait_index = text.index("\nwait_for_device\n", trap_index)
        self.assertLess(trap_index, wait_index)
        self.assertIn('local original_status=$?', text)
        self.assertIn('collect_failure_diagnostics "$original_status"', text)
        self.assertIn('exit "$original_status"', text)
        self.assertIn("collect_custom_prefix_apt_device_diagnostics.py", text)
        self.assertIn("timeout --kill-after=1s 5s env true", text)
        self.assertIn("timeout --kill-after=5s 15s", text)
        self.assertIn("Refusing to overwrite existing diagnostics directory", text)
        self.assertIn("set +e", text[text.index("on_exit()"):text.index("trap on_exit EXIT")])
        self.assertLess(
            text.index("collect_failure_diagnostics \"$original_status\""),
            text.index("cleanup_device\n  exit \"$original_status\""),
        )

    def test_upload_runs_even_when_device_test_fails(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        proof = text.index("name: Run clean-device APT proof")
        upload = text.index("name: Upload device proof logs and diagnostics")
        self.assertLess(proof, upload)
        upload_section = text[upload:]
        self.assertIn("if: always()", upload_section)
        self.assertIn("path: device-apt-report", upload_section)

    @unittest.skipUnless(BASH, "bash is not available")
    def test_script_and_collector_pass_bash_and_python_syntax_checks(self):
        syntax = subprocess.run(
            [BASH, "-n", str(SCRIPT)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        collector = REPO / "scripts" / "ci" / "collect_custom_prefix_apt_device_diagnostics.py"
        compile(source=collector.read_text(encoding="utf-8"), filename=str(collector), mode="exec")

    @unittest.skipUnless(BASH, "bash is not available")
    def test_bash_runner_supports_cleanup_timeout_and_env(self):
        probe = subprocess.run(
            [
                BASH,
                "--noprofile",
                "--norc",
                "-c",
                "timeout --kill-after=1s 5s env true",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)


FAKE_ADB_SOURCE = r'''import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if args[:1] == ["-s"]:
    args = args[2:]
log_path = Path(os.environ["FAKE_ADB_LOG"])
with log_path.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")

command = args[0] if args else ""
if command == "devices":
    print("List of devices attached")
    print("FAKESERIAL123456\tdevice product:KM5 model:TECNO_KM5 device:TECNO-KM5 transport_id:1")
    sys.exit(0)
if command == "get-state":
    print("device")
    sys.exit(0)
if command in ("uninstall", "install", "push"):
    if command == "install":
        print("Performing Streamed Install")
    print("Success")
    sys.exit(0)
if command == "monkey":
    print("Events injected: 1")
    sys.exit(0)
if command == "logcat":
    print("12-23 10:48:59.000  1676  1676 I lowmemorykiller: Kill 'com.termux.dev' (1234), uid 10345")
    print("12-23 10:49:00.000  1676  1676 I am_proc_died: [0,999,com.other.app,400,10]")
    print("12-23 10:49:01.000  1676  1676 E PackageManager: Failed com.termux.dev email=person@example.com")
    sys.exit(0)
if command == "shell":
    rest = args[1:]
    joined = " ".join(rest)
    if "custom-prefix-test.sh" in joined:
        print("=== apt-get update ===")
        print("Get:2 https://od-prog.github.io/termux-app/apt libllvm aarch64 [30.9 MB]")
        sys.exit(int(os.environ.get("FAKE_APT_STATUS", "42")))
    if any(token in joined for token in ("stayon", "keyevent", "dismiss-keyguard")):
        sys.exit(0)
    if "test -x" in joined:
        sys.exit(0)
    if "getprop" in joined:
        print("fake-prop")
        sys.exit(0)
    if rest and rest[-1] == "/system/bin/sh":
        script = sys.stdin.read()
        if "=== dpkg --audit ===" in script:
            print("=== dpkg --audit ===")
            print("dpkg_audit_rc=0")
            print("serial=FAKESERIAL123456 email=person@example.com token=ghp_" + "A" * 36)
            sys.exit(0)
        if "sources.list" in script:
            print("deb https://od-prog.github.io/termux-app/apt stable main")
            print("Authorization: Basic dXNlcjpwYXNz")
            print("C:\\Users\\alice\\secret.txt")
            sys.exit(0)
        if "df -h" in script:
            print("/dev/block/dm-79 106G 99G 6.2G 95% /data/user/0")
            sys.exit(0)
        if "sys.usb.state" in script:
            print("sys.usb.state=mtp,adb")
            sys.exit(0)
    print("unexpected fake adb shell call: " + joined)
    sys.exit(0)
print("unexpected fake adb call: " + repr(args))
sys.exit(0)
'''


class FailureTrapIntegrationTests(unittest.TestCase):
    def _run_failure_script(self, root: Path) -> subprocess.CompletedProcess:
        fake_py = root / "fake_adb.py"
        fake_py.write_text(FAKE_ADB_SOURCE, encoding="utf-8")
        if os.name == "nt":
            fake_adb = root / "fake-adb.cmd"
            fake_adb.write_text(
                f'@echo off\r\n"{sys.executable}" "{fake_py}" %*\r\n',
                encoding="utf-8",
            )
        else:
            fake_adb = root / "fake-adb"
            fake_adb.write_text(
                "#!/usr/bin/env python3\n" + FAKE_ADB_SOURCE, encoding="utf-8"
            )
            fake_adb.chmod(0o755)
        apk = root / "fake.apk"
        apk.write_bytes(b"fake-apk")
        log_path = root / "fake-adb.log"
        env = os.environ.copy()
        env.update(
            {
                "ADB": fake_adb.as_posix(),
                "FAKE_ADB_LOG": str(log_path),
                "FAKE_APT_STATUS": "42",
                "EXPECTED_COMMIT": "c" * 40,
                "BOOTSTRAP_WAIT_ATTEMPTS": "1",
                "BOOTSTRAP_WAIT_SECONDS": "0",
                "ADB_WAIT_ATTEMPTS": "1",
                "ADB_WAIT_SECONDS": "0",
                "DIAGNOSTICS_TIMEOUT_SECONDS": "2",
                "ANDROID_SERIAL": "",
            }
        )
        return subprocess.run(
            [
                BASH,
                SCRIPT.as_posix(),
                apk.as_posix(),
                "device-apt-report",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    @unittest.skipUnless(BASH, "bash is not available")
    def test_failure_writes_diagnostics_preserves_status_and_redacts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            completed = self._run_failure_script(root)
            self.assertEqual(
                completed.returncode,
                42,
                f"stdout={completed.stdout}\nstderr={completed.stderr}",
            )
            report = root / "device-apt-report"
            diagnostics = report / "diagnostics"
            self.assertTrue((diagnostics / "summary.json").is_file(), completed.stderr)
            self.assertEqual(
                (diagnostics / "exit-status.txt").read_text(encoding="utf-8"),
                "exit_status=42\n",
            )
            summary = json.loads(
                (diagnostics / "summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(summary["exit_status"], 42)
            self.assertTrue(summary["read_only"])
            self.assertTrue(summary["device_online"])
            all_report = "\n".join(
                path.read_text(encoding="utf-8")
                for path in sorted(diagnostics.iterdir())
                if path.is_file()
            )
            for secret in (
                SERIAL,
                EMAIL,
                TOKEN,
                "dXNlcjpwYXNz",
                "alice",
            ):
                self.assertNotIn(secret, all_report)
            self.assertIn("Kill 'com.termux.dev'", all_report)
            self.assertNotIn("com.other.app", all_report)
            for entry in summary["commands"]:
                for forbidden in (
                    " install",
                    " uninstall",
                    " apt-get",
                    " dpkg --configure",
                    " reconfigure",
                    " push",
                    " monkey",
                ):
                    self.assertNotIn(forbidden, entry["command"])

    @unittest.skipUnless(BASH, "bash is not available")
    def test_existing_diagnostics_are_preserved_on_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            diagnostics = root / "device-apt-report" / "diagnostics"
            diagnostics.mkdir(parents=True)
            old_evidence = diagnostics / "old-evidence.txt"
            old_evidence.write_text("preserve me\n", encoding="utf-8")
            completed = self._run_failure_script(root)
            self.assertEqual(
                completed.returncode,
                42,
                f"stdout={completed.stdout}\nstderr={completed.stderr}",
            )
            self.assertEqual(
                old_evidence.read_text(encoding="utf-8"), "preserve me\n"
            )
            self.assertEqual(
                sorted(path.name for path in diagnostics.iterdir()),
                ["old-evidence.txt"],
            )
            self.assertIn(
                "Refusing to overwrite existing diagnostics directory",
                completed.stderr,
            )


if __name__ == "__main__":
    unittest.main()
