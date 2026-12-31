import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check import endpoint_url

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
        with self.assertRaises(ValueError):
            endpoint_url("127.0.0.1:70000", 11434)

if __name__ == "__main__":
    unittest.main()
