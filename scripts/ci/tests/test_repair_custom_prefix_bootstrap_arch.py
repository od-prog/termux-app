import hashlib
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import repair_custom_prefix_bootstrap_arch as repair


class RepairBootstrapArchTests(unittest.TestCase):
    def _zip(self, root: Path, second_stage: str) -> Path:
        path = root / "bootstrap-aarch64.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("etc/apt/sources.list", "deb test\n")
            archive.writestr(
                "etc/termux-bootstrap/second-stage/termux-bootstrap-second-stage.sh",
                second_stage,
            )
        return path

    def test_repairs_empty_architecture_and_preserves_other_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._zip(
                Path(temp),
                '#!/bin/bash\nexport TERMUX_PACKAGE_ARCH=""\necho ok\n',
            )
            self.assertTrue(repair.repair_bootstrap(path))
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(
                    archive.read("etc/apt/sources.list"), b"deb test\n"
                )
                text = archive.read(
                    "etc/termux-bootstrap/second-stage/termux-bootstrap-second-stage.sh"
                ).decode()
            self.assertIn('export TERMUX_PACKAGE_ARCH="aarch64"', text)
            self.assertNotIn('export TERMUX_PACKAGE_ARCH=""', text)
            self.assertTrue(text.endswith("echo ok\n"))

    def test_leaves_already_correct_bootstrap_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._zip(
                Path(temp),
                '#!/bin/bash\nexport TERMUX_PACKAGE_ARCH="aarch64"\n',
            )
            before = path.read_bytes()
            self.assertFalse(repair.repair_bootstrap(path))
            self.assertEqual(path.read_bytes(), before)

    def test_rejects_bootstrap_without_architecture_assignment(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self._zip(Path(temp), "#!/bin/bash\necho missing\n")
            with self.assertRaises(SystemExit):
                repair.repair_bootstrap(path)

    def test_updates_sha256_file_and_preserves_declared_name(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = self._zip(
                root, '#!/bin/bash\nexport TERMUX_PACKAGE_ARCH=""\n'
            )
            sha_path = root / "bootstrap-aarch64.sha256"
            sha_path.write_text("old  output/bootstrap-aarch64.zip\n")
            self.assertTrue(repair.repair_bootstrap(path))
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            repair.update_sha256_file(sha_path, digest)
            self.assertEqual(
                sha_path.read_text(),
                f"{digest}  output/bootstrap-aarch64.zip\n",
            )


if __name__ == "__main__":
    unittest.main()
