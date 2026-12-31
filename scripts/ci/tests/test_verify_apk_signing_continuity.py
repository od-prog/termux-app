import sys
from pathlib import Path
import subprocess
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import verify_apk_signing_continuity as verifier

class SignerContinuityTests(unittest.TestCase):
    def test_normalizes_colon_separated_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            apk.write_bytes(b"fixture")
            digest = "ab" * 32
            completed = subprocess.CompletedProcess([], 0,
                stdout="Verifies\nSigner #1 certificate SHA-256 digest: " + ":".join(digest[i:i+2] for i in range(0,64,2)),
                stderr="")
            with mock.patch.object(verifier.subprocess, "run", return_value=completed):
                self.assertEqual(verifier.signer_digest(apk), digest)

    def test_rejects_invalid_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            apk.write_bytes(b"fixture")
            completed = subprocess.CompletedProcess([], 1, stdout="", stderr="DOES NOT VERIFY")
            with mock.patch.object(verifier.subprocess, "run", return_value=completed):
                with self.assertRaisesRegex(ValueError, "signature verification failed"):
                    verifier.signer_digest(apk)

    def test_rejects_missing_certificate_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app.apk"
            apk.write_bytes(b"fixture")
            completed = subprocess.CompletedProcess([], 0, stdout="Verifies", stderr="")
            with mock.patch.object(verifier.subprocess, "run", return_value=completed):
                with self.assertRaisesRegex(ValueError, "no signer certificate"):
                    verifier.signer_digest(apk)

    def test_missing_apk_rejected_before_tool_invocation(self):
        with self.assertRaisesRegex(ValueError, "does not exist"):
            verifier.signer_digest(Path("missing.apk"))

if __name__ == "__main__":
    unittest.main()
