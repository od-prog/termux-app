import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from threading import Thread
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check import endpoint_url, local_http_probe, main, parse_ssh_alias, resources, ssh_preflight


class _ProbeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/missing":
            self.send_response(404)
        elif self.path == "/unavailable":
            self.send_response(503)
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://192.0.2.99/remote")
            self.end_headers()
            return
        elif self.path == "/bad-chunk":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"not-a-chunk" + bytes([13, 10]))
            self.wfile.flush()
            self.close_connection = True
            return
        elif self.path == "/chunk-then-garbage":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"3\r\nabc\r\nnot-a-chunk\r\n")
            self.wfile.flush()
            self.close_connection = True
            return
        elif self.path in ("/short-success", "/short-error"):
            self.send_response(503 if self.path == "/short-error" else 200)
            self.send_header("Content-Length", "10")
            self.end_headers()
            self.wfile.write(b"abc")
            self.wfile.flush()
            self.close_connection = True
            return
        elif self.path == "/slow-trickle":
            self.send_response(200)
            self.send_header("Content-Length", "8")
            self.end_headers()
            try:
                for byte in b"12345678":
                    import time
                    time.sleep(0.25)
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
            except OSError:
                pass
            return
        else:
            self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_args):
        pass


class EndpointPolicyTests(unittest.TestCase):
    def test_ipv4_loopback(self):
        self.assertEqual(endpoint_url("127.0.0.1:11434", 11434), "http://127.0.0.1:11434")

    def test_ipv6_loopback(self):
        self.assertEqual(endpoint_url("[::1]:11434", 11434), "http://[::1]:11434")

    def test_hostname_localhost_is_refused_to_avoid_unverified_resolution(self):
        with self.assertRaises(ValueError):
            endpoint_url("localhost", 11434)

    def test_https_and_other_schemes_are_refused_not_downgraded(self):
        for value in ("https://127.0.0.1:11434", "ftp://127.0.0.1:11434"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                endpoint_url(value, 11434)

    def test_public_ip_refused(self):
        with self.assertRaisesRegex(ValueError, "numeric loopback"):
            endpoint_url("http://203.0.113.8:11434", 11434)

    def test_remote_hostname_refused(self):
        with self.assertRaises(ValueError):
            endpoint_url("ollama.example.com:11434", 11434)

    def test_invalid_port_refused(self):
        for value in ("127.0.0.1:70000", "127.0.0.1:0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                endpoint_url(value, 11434)

    def test_explicit_port_is_not_replaced(self):
        self.assertEqual(endpoint_url("127.0.0.1:11435", 11434), "http://127.0.0.1:11435")


class LocalHttpProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def test_404_is_reachable_with_status_preserved(self):
        result = local_http_probe(self.base, "/missing")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 404)

    def test_503_is_reachable_with_status_preserved(self):
        result = local_http_probe(self.base, "/unavailable")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 503)

    def test_redirect_is_refused_without_following_remote_location(self):
        result = local_http_probe(self.base, "/redirect")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 302)
        self.assertTrue(result["redirect_refused"])

    def test_malformed_chunked_success_response_does_not_crash(self):
        result = local_http_probe(self.base, "/bad-chunk")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 200)
        self.assertTrue(result["body_read_error"])

    def test_incomplete_success_body_preserves_partial_response_bytes(self):
        import http.client
        response = Mock(status=200)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.side_effect = http.client.IncompleteRead(b"abc", 5)
        opener = Mock()
        opener.open.return_value = response
        with patch("check.urllib.request.build_opener", return_value=opener):
            result = local_http_probe("http://127.0.0.1:1", "/")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["response_bytes"], 3)
        self.assertTrue(result["body_read_error"])

    def test_short_success_body_is_reported_as_incomplete(self):
        result = local_http_probe(self.base, "/short-success")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["response_bytes"], 3)
        self.assertTrue(result["body_read_error"])
        self.assertEqual(result["reason"], "IncompleteRead")

    def test_short_http_error_body_is_reported_as_incomplete(self):
        result = local_http_probe(self.base, "/short-error")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 503)
        self.assertEqual(result["response_bytes"], 3)
        self.assertTrue(result["body_read_error"])

    def test_slow_trickle_body_obeys_one_overall_deadline(self):
        import time
        started = time.monotonic()
        result = local_http_probe(self.base, "/slow-trickle", timeout=0.6)
        elapsed = time.monotonic() - started
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 200)
        self.assertTrue(result["body_read_error"])
        self.assertEqual(result["reason"], "TimeoutError")
        self.assertLess(elapsed, 1.5)

    def test_deadline_timer_eof_is_reported_as_timeout(self):
        # Fire the abort timer before the socket timeout so that it always wins.
        import threading
        real_timer = threading.Timer
        with patch("check.Timer", lambda delay, fn: real_timer(delay / 2, fn)):
            result = local_http_probe(self.base, "/slow-trickle", timeout=0.6)
        self.assertTrue(result.get("body_read_error"))
        self.assertEqual(result["reason"], "TimeoutError")

    def test_body_bytes_read_before_a_framing_error_are_counted(self):
        result = local_http_probe(self.base, "/chunk-then-garbage")
        self.assertTrue(result["body_read_error"])
        self.assertEqual(result["response_bytes"], 3)

    def test_non_http_service_response_does_not_crash(self):
        import socket
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        def serve_garbage():
            conn, _ = listener.accept()
            with conn:
                conn.recv(4096)
                conn.sendall(b"THIS IS NOT HTTP" + bytes([13, 10, 13, 10]))
            listener.close()
        worker = Thread(target=serve_garbage, daemon=True)
        worker.start()
        result = local_http_probe(f"http://127.0.0.1:{port}", "/")
        worker.join(timeout=2)
        self.assertEqual(result["status"], "not_running")
        self.assertEqual(result["reason"], "BadStatusLine")

    def test_loopback_probe_ignores_configured_proxy(self):
        with patch.dict(os.environ, {
            "http_proxy": "http://127.0.0.1:1",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "no_proxy": "",
            "NO_PROXY": "",
        }):
            result = local_http_probe(self.base, "/ok")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 200)


class ResourceTests(unittest.TestCase):
    def test_unreadable_meminfo_does_not_abort_resource_report(self):
        with patch("check.Path.is_file", return_value=True), patch(
            "check.Path.read_text", side_effect=PermissionError
        ), patch("check.shutil.disk_usage", return_value=SimpleNamespace(total=100, free=40)):
            result = resources()
        self.assertEqual(result["memory_status"], "unavailable")
        self.assertEqual(result["home_storage_status"], "available")
        self.assertEqual(result["home_storage_free_bytes"], 40)

    def test_unreadable_home_does_not_abort_memory_observation(self):
        with patch("check.Path.is_file", return_value=True), patch(
            "check.Path.read_text",
            return_value="MemTotal: 100 kB\nMemAvailable: 50 kB\n",
        ), patch("check.shutil.disk_usage", side_effect=PermissionError):
            result = resources()
        self.assertEqual(result["memory_status"], "available")
        self.assertEqual(result["memtotal"], 102400)
        self.assertEqual(result["home_storage_status"], "unavailable")
        self.assertNotIn("home_storage_free_bytes", result)

    def test_home_resolution_runtime_error_does_not_abort_resources(self):
        with patch("check.Path.is_file", return_value=False), patch(
            "check.Path.home", side_effect=RuntimeError("home unavailable")
        ):
            result = resources()
        self.assertEqual(result["home_storage_status"], "unavailable")
        self.assertEqual(result["cpu_count"], os.cpu_count() or 0)


class SshConfigTests(unittest.TestCase):
    def test_simple_host_alias_is_parsed_without_ssh_execution(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text(
                "Host work\n  HostName 192.0.2.10\n  User wesley\n  Port 2222\n"
                "Host *\n  User fallback\n",
                encoding="utf-8",
            )
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "parsed")
        self.assertEqual(
            result["target_config"],
            {"hostname": "192.0.2.10", "user": "wesley", "port": "2222"},
        )

    def test_oversized_ssh_config_is_refused_without_reading_entire_file(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host work\n" + ("# large config padding\n" * 4096),
                              encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "too_large")

    def test_symlinked_ssh_config_is_refused(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            sensitive = root / "private-key"
            sensitive.write_text("PRIVATE KEY MATERIAL\n", encoding="utf-8")
            config = root / "config"
            try:
                config.symlink_to(sensitive)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are unavailable on this platform")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "symlink_refused")

    def test_ssh_alias_rejects_option_like_leading_hyphen(self):
        for alias in ("-F", "-oProxyCommand=touch", "--config"):
            with self.subTest(alias=alias):
                self.assertEqual(parse_ssh_alias(alias)["config_status"], "invalid_alias")

    def test_unavailable_home_resolution_is_reported_for_ssh_config(self):
        with patch("check.Path.home", side_effect=RuntimeError("home unavailable")):
            result = parse_ssh_alias("work")
        self.assertEqual(result["config_status"], "unreadable")
        self.assertEqual(result["reason"], "RuntimeError")

    def test_ssh_alias_rejects_wildcards_and_unsupported_syntax(self):
        for alias in ("work*", "work?", "work[1]", "work,prod", "work/name"):
            with self.subTest(alias=alias):
                self.assertEqual(parse_ssh_alias(alias)["config_status"], "invalid_alias")

    def test_ssh_user_rejects_whitespace_wildcards_and_unsupported_syntax(self):
        for user in ("alice bob", "alice*", "alice?", "alice@example", "alice\\bob"):
            with self.subTest(user=user), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  User " + user + "\n", encoding="utf-8")
                self.assertNotEqual(parse_ssh_alias("work", config)["config_status"],
                                    "parsed")

    def test_nul_and_control_characters_in_ssh_targets_are_refused(self):
        cases = ("HostName bad" + chr(0) + "host", "User bad" + chr(0) + "user",
                 "HostName bad" + chr(127) + "host", "User bad" + chr(31) + "user")
        for directive in cases:
            with self.subTest(directive=repr(directive)), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  " + directive + "\n", encoding="utf-8")
                result = parse_ssh_alias("work", config)
                self.assertEqual(result["config_status"], "invalid_target")

    def test_ssh_port_requires_ascii_decimal_digits(self):
        for value in ("2_2", "+22", "22x", "２２"):
            with self.subTest(value=value), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  Port " + value + "\n", encoding="utf-8")
                self.assertEqual(parse_ssh_alias("work", config)["config_status"],
                                 "invalid_target")

    def test_extremely_long_digit_only_ssh_port_is_invalid_not_an_exception(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host work\n  Port " + ("9" * 5000) + "\n",
                              encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "invalid_target")

    def test_negative_host_pattern_excludes_alias(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host !work *\n  User fallback\n", encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "parsed")
        self.assertNotIn("user", result.get("target_config", {}))

    def test_quoted_unsupported_directive_is_refused(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host work" + chr(10) + '  "ProxyJump" bastion' + chr(10), encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "unsupported_directive")
        self.assertEqual(result["directive"], "proxyjump")

    def test_quoted_host_keyword_starts_new_host_section(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text(
                "Host work" + chr(10)
                + '  "Host" other' + chr(10) + "  HostName other.example" + chr(10),
                encoding="utf-8",
            )
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "parsed")
        # If the quoted Host directive were ignored, this would resolve to
        # other.example instead of leaving the alias as the target hostname.
        self.assertEqual(result["target_config"]["hostname"], "work")

    def test_host_pattern_matching_is_case_sensitive(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host Work" + chr(10) + "  HostName upper.example" + chr(10), encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["target_config"]["hostname"], "work")

    def test_match_exec_and_include_are_refused(self):
        for directive in ("Match exec touch /tmp/should-not-run", "Include ~/.ssh/extra"):
            with self.subTest(directive=directive), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text(directive + "\n", encoding="utf-8")
                result = parse_ssh_alias("work", config)
                self.assertEqual(result["config_status"], "unsupported_directive")

    def test_ssh_config_refuses_backslashes_and_mid_word_comments(self):
        cases = (
            "User bob#1",
            "HostName a#b",
            r"User DOM\\bob",
        )
        for directive in cases:
            with self.subTest(directive=directive), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  " + directive + "\n", encoding="utf-8")
                self.assertEqual(parse_ssh_alias("work", config)["config_status"],
                                 "unsupported_syntax")

    def test_ssh_config_refuses_missing_or_extra_values(self):
        cases = ("User", "User bob extra", "HostName", "HostName a b",
                 "Port", "Port 22 extra")
        for directive in cases:
            with self.subTest(directive=directive), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  " + directive + "\n", encoding="utf-8")
                self.assertEqual(parse_ssh_alias("work", config)["config_status"],
                                 "unsupported_syntax")

    def test_invalid_configured_port_is_refused(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host work\n  Port 0\n", encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "invalid_target")

    def test_probe_uses_strict_host_key_checking_and_is_explicit(self):
        completed = Mock(returncode=0)
        with patch("check.command_version", return_value={"available": True}), patch(
            "check.parse_ssh_alias",
            return_value={"config_status": "parsed", "target_config": {"hostname": "work"}},
        ), patch("check.subprocess.run", return_value=completed) as run:
            result = ssh_preflight("work", True)
        command = run.call_args.args[0]
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertIn("UpdateHostKeys=no", command)
        self.assertIn("BatchMode=yes", command)
        self.assertIn("-T", command)
        self.assertEqual(command[command.index("-F") + 1], os.devnull)
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["timeout"], 8)
        self.assertIn("ConnectTimeout=5", command)
        self.assertEqual(result["probe_status"], "PASS")
        self.assertTrue(result["identity_files_may_be_read"])

    def test_alias_parse_does_not_invoke_ssh(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host work\n  HostName 192.0.2.10\n", encoding="utf-8")
            with patch("check.subprocess.run", side_effect=AssertionError("must not invoke ssh")):
                result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "parsed")


    def test_ssh_config_accepts_equals_syntax(self):
        for option in ("HostName=192.0.2.10", "HostName = 192.0.2.10", "HostName =192.0.2.10"):
            with self.subTest(option=option), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  " + option + "\n", encoding="utf-8")
                result = parse_ssh_alias("work", config)
                self.assertEqual(result["target_config"]["hostname"], "192.0.2.10")

    def test_unsupported_ssh_directives_are_refused(self):
        for option in ("ProxyJump bastion", "ProxyCommand nc %h %p",
                       "HostKeyAlias other", "IdentitiesOnly yes"):
            with self.subTest(option=option), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  " + option + "\n", encoding="utf-8")
                self.assertEqual(parse_ssh_alias("work", config)["config_status"],
                                 "unsupported_directive")

    def test_negation_only_host_pattern_does_not_match(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host !prod\n  User fallback\n", encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "parsed")
        self.assertNotIn("user", result.get("target_config", {}))

    def test_bracket_host_pattern_is_not_treated_as_wildcard(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host work[1]\n  User fallback\n", encoding="utf-8")
            result = parse_ssh_alias("work1", config)
        self.assertEqual(result["config_status"], "parsed")
        self.assertNotIn("user", result.get("target_config", {}))

    def test_invalid_utf8_ssh_config_is_reported(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_bytes(b"Host work\nUser " + bytes([255]) + b"\n")
            self.assertEqual(parse_ssh_alias("work", config)["config_status"], "unreadable")

    def test_http_error_body_read_failure_preserves_status(self):
        from urllib.error import HTTPError
        import http.client
        error = HTTPError("http://127.0.0.1", 503, "Unavailable", {}, None)
        error.read = Mock(side_effect=http.client.IncompleteRead(b""))
        error.close = Mock()
        with patch("check.urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = error
            result = local_http_probe("http://127.0.0.1:1", "/")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 503)
        self.assertTrue(result["body_read_error"])

    def test_main_passes_validated_endpoint_to_ollama_subprocess(self):
        completed = Mock(returncode=0, stdout="ollama version test", stderr="")
        with patch("check.sys.argv", ["check.py", "--ollama-endpoint", "127.0.0.1:11435"]), patch(
            "check.shutil.which", return_value="/usr/bin/ollama"
        ), patch("check._run_bounded_command", return_value=(0, b"ollama version test")) as run, patch(
            "check.resources", return_value={"cpu_count": 1}
        ), patch("check.local_http_probe", return_value={"status": "not_running"}), patch(
            "check.ssh_preflight", return_value={
                "ssh": {"available": False}, "scp": {"available": False}
            }
        ), patch("builtins.print"):
            self.assertEqual(main(), 0)
        ollama_call = next(
            call for call in run.call_args_list
            if call.args[0] == ["/usr/bin/ollama", "--version"]
        )
        self.assertEqual(
            ollama_call.args[1]["OLLAMA_HOST"],
            "http://127.0.0.1:11435",
        )

    def test_command_version_bounds_combined_stdout_and_stderr(self):
        from check import command_version
        # Each stream is below 64 KiB, but their combined output exceeds the shared cap.
        code = "import sys; sys.stdout.write('o' * 40000); sys.stderr.write('e' * 40000)"
        with patch("check.shutil.which", return_value=sys.executable):
            result = command_version("ollama", ["-c", code])
        self.assertEqual(result, {"available": True, "error": "_OutputLimitExceeded"})

    def test_ollama_version_command_receives_validated_loopback_environment(self):
        from check import command_version
        with patch("check.shutil.which", return_value="/usr/bin/ollama"), patch(
            "check._run_bounded_command",
            return_value=(0, b"ollama"),
        ) as run:
            command_version("ollama", ["--version"], env={
                **os.environ, "OLLAMA_HOST": "http://127.0.0.1:11435"
            })
        self.assertEqual(run.call_args.args[1]["OLLAMA_HOST"],
                         "http://127.0.0.1:11435")

    def test_text_report_includes_ssh_probe_status(self):
        from check import _text_report
        report = {
            "resources": {
                "cpu_count": 1,
                "memtotal": 102400,
                "memavailable": 51200,
                "home_storage_free_bytes": 4096,
            },
            "runtimes": {
                "ollama_local_api": {"status": "not_running"},
                "llama_server_local_api": {"status": "not_running"},
            },
            "remote_development": {
                "ssh": {"available": True}, "scp": {"available": True},
                "config_status": "parsed", "probe_status": "FAIL",
                "identity_files_may_be_read": True,
            },
        }
        rendered = _text_report(report)
        self.assertIn("Memory total bytes: 102400", rendered)
        self.assertIn("Memory available bytes: 51200", rendered)
        self.assertIn("Home storage free bytes: 4096", rendered)
        self.assertIn("SSH probe: FAIL", rendered)
        self.assertIn("SSH config: parsed", rendered)
        self.assertIn("may read default identity files", rendered)

    def test_aliases_with_user_prefix_url_or_control_syntax_are_refused(self):
        for alias in ("me@work", "ssh://work", "bad" + chr(0), "bad" + chr(127)):
            with self.subTest(alias=alias):
                self.assertEqual(parse_ssh_alias(alias)["config_status"], "invalid_alias")

    def test_non_probe_ssh_preflight_never_runs_connection_command(self):
        with patch("check.command_version", return_value={"available": True}), patch(
            "check.parse_ssh_alias",
            return_value={"config_status": "parsed", "target_config": {"hostname": "work"}},
        ), patch("check.subprocess.run") as run:
            result = ssh_preflight("work", False)
        run.assert_not_called()
        self.assertFalse(result["connection_attempted"])
        self.assertNotIn("probe_status", result)

    def test_main_empty_probe_target_is_a_failure_not_a_skipped_success(self):
        with patch("check.sys.argv", ["check.py", "--probe-ssh", ""]), patch(
            "check.command_version", return_value={"available": True}
        ), patch("check.resources", return_value={"cpu_count": 1}), patch(
            "check.local_http_probe", return_value={"status": "not_running"}
        ), patch("builtins.print"):
            self.assertEqual(main(), 1)

    def test_main_returns_failure_when_explicit_probe_fails_or_is_skipped(self):
        for status in ("FAIL", "SKIP: SSH alias cannot be safely resolved"):
            with self.subTest(status=status), patch(
                "check.sys.argv", ["check.py", "--probe-ssh", "work"]
            ), patch("check.command_version", return_value={"available": True}), patch(
                "check.resources", return_value={"cpu_count": 1}
            ), patch("check.local_http_probe", return_value={"status": "not_running"}), patch(
                "check.ssh_preflight",
                return_value={"ssh": {"available": True}, "scp": {"available": True},
                              "probe_status": status},
            ), patch("builtins.print"):
                self.assertEqual(main(), 1)



class BoundedRunnerTests(unittest.TestCase):
    def test_grandchild_holding_pipes_cannot_outlast_the_timeout(self):
        import subprocess
        import time
        from check import _run_bounded_command
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            _run_bounded_command(["/bin/sh", "-c", "sleep 10 & echo v1"], None, timeout=0.5)
        self.assertLess(time.monotonic() - started, 5)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires mkfifo")
    def test_fifo_ssh_config_is_refused_without_blocking(self):
        import subprocess
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            os.mkfifo(config)
            code = ("import sys; from pathlib import Path; import check; "
                    "print(check.parse_ssh_alias('work', Path(sys.argv[1]))['config_status'])")
            result = subprocess.run(
                [sys.executable, "-c", code, str(config)],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.stdout.strip(), "unreadable")


if __name__ == "__main__":
    unittest.main()
