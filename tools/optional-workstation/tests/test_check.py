import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check import endpoint_url, local_http_probe, parse_ssh_alias, ssh_preflight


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

    def test_localhost(self):
        self.assertEqual(endpoint_url("localhost", 11434), "http://localhost:11434")

    def test_public_ip_refused(self):
        with self.assertRaises(ValueError):
            endpoint_url("https://203.0.113.8:11434", 11434)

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

    def test_loopback_probe_ignores_configured_proxy(self):
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "HTTP_PROXY": "http://127.0.0.1:1"}):
            result = local_http_probe(self.base, "/ok")
        self.assertEqual(result["status"], "reachable")
        self.assertEqual(result["http_status"], 200)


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

    def test_negative_host_pattern_excludes_alias(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host !work *\n  User fallback\n", encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertNotIn("user", result.get("target_config", {}))

    def test_match_exec_and_include_are_refused(self):
        for directive in ("Match exec touch /tmp/should-not-run", "Include ~/.ssh/extra"):
            with self.subTest(directive=directive), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text(directive + "\n", encoding="utf-8")
                result = parse_ssh_alias("work", config)
                self.assertEqual(result["config_status"], "unsupported_directive")

    def test_invalid_configured_port_is_refused(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host work\n  Port 0\n", encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "invalid_target")

    def test_probe_uses_strict_host_key_checking_and_is_explicit(self):
        completed = Mock(returncode=0, stdout="CZ_REMOTE_OK", stderr="")
        with patch("check.command_version", return_value={"available": True}), patch(
            "check.subprocess.run", return_value=completed
        ) as run:
            result = ssh_preflight("work", True)
        command = run.call_args.args[0]
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertIn("-F", command)
        self.assertEqual(result["probe_status"], "PASS")
        self.assertTrue(result["identity_files_may_be_read"])

    def test_alias_parse_does_not_invoke_ssh(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host work\n  HostName 192.0.2.10\n", encoding="utf-8")
            with patch("check.subprocess.run", side_effect=AssertionError("must not invoke ssh")):
                result = parse_ssh_alias("work", config)
        self.assertEqual(result["config_status"], "parsed")


    def test_ssh_probe_disables_known_hosts_updates_and_stdin(self):
        import subprocess
        completed = Mock(returncode=0, stdout="CZ_REMOTE_OK", stderr="")
        with patch("check.command_version", return_value={"available": True}), patch(
            "check.subprocess.run", return_value=completed
        ) as run:
            result = ssh_preflight("work", True)
        command = run.call_args.args[0]
        self.assertIn("UpdateHostKeys=no", command)
        self.assertIn("-T", command)
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(result["probe_status"], "PASS")

    def test_ssh_config_accepts_both_equals_forms(self):
        for directive in ("HostName=192.0.2.10", "HostName = 192.0.2.10"):
            with self.subTest(directive=directive), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  " + directive + "\n", encoding="utf-8")
                result = parse_ssh_alias("work", config)
                self.assertEqual(result["target_config"]["hostname"], "192.0.2.10")

    def test_unknown_ssh_options_are_refused(self):
        for directive in ("ProxyJump bastion", "ProxyCommand nc %h %p",
                          "HostKeyAlias other", "IdentitiesOnly yes"):
            with self.subTest(directive=directive), TemporaryDirectory() as tmp:
                config = Path(tmp) / "config"
                config.write_text("Host work\n  " + directive + "\n", encoding="utf-8")
                self.assertEqual(parse_ssh_alias("work", config)["config_status"],
                                 "unsupported_directive")

    def test_negation_only_host_pattern_does_not_match(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_text("Host !prod\n  User fallback\n", encoding="utf-8")
            result = parse_ssh_alias("work", config)
        self.assertNotIn("user", result.get("target_config", {}))

    def test_bad_utf8_ssh_config_is_reported_unreadable(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.write_bytes(b"Host work\nUser \\xff\n")
            self.assertEqual(parse_ssh_alias("work", config)["config_status"], "unreadable")


if __name__ == "__main__":
    unittest.main()
