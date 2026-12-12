import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from write_custom_prefix_provenance import sha256_file, split_log


class ProvenanceLogTests(unittest.TestCase):
    def test_splits_build_log_by_package(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            build_log = root / "build.log"
            build_log.write_text(
                "termux - building libllvm for arch aarch64...\n"
                "clang output\n"
                "termux - build of 'libllvm' done.\n"
                "termux - building git for arch aarch64...\n"
                "git output\n"
                "termux - build of 'git' done.\n",
                encoding="utf-8",
            )
            logs = split_log(build_log, root / "logs")
            self.assertEqual(sorted(logs), ["git", "libllvm"])
            self.assertIn("clang output", logs["libllvm"].read_text())
            self.assertIn("git output", logs["git"].read_text())

    def test_sha256_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "artifact"
            path.write_bytes(b"custom-prefix")
            self.assertEqual(
                sha256_file(path),
                "3441eadc9110d99fd4cfea4bbc3685ffe9f322b5e4d0594083c55501382171c4",
            )


if __name__ == "__main__":
    unittest.main()
