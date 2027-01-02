import hashlib
import json
import sys
import tempfile
import tarfile
import io
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools" / "recovery"))
from backup_restore import create_backup, restore_backup, APP_ID, PREFIX

def fixture(root):
    (root/"usr/bin").mkdir(parents=True)
    (root/"usr/var/lib/dpkg").mkdir(parents=True)
    (root/"home").mkdir()
    (root/"usr/bin/dpkg").write_text("#!/bin/sh\nexit 0\n")
    (root/"usr/bin/dpkg").chmod(0o755)
    (root/"usr/var/lib/dpkg/status").write_text("Package: base\nStatus: install ok installed\n\n")
    (root/"home/.profile").write_text("export CZ=1\n")
    (root/"usr/bin/dpkg-copy").symlink_to("dpkg")
    (root/"metadata.json").write_text(json.dumps({"application_id":APP_ID,"prefix":PREFIX,"source_commit":"a"*40}))

class BackupRestoreTests(unittest.TestCase):
    def test_round_trip_preserves_files_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/"source"; source.mkdir(); fixture(source)
            archive=root/"backup.tar.gz"; result=create_backup(source,archive)
            restored=root/"restored"
            result2=restore_backup(archive,restored,result["archive_sha256"])
            self.assertEqual(result2["result"],"PASS")
            self.assertEqual((restored/"home/.profile").read_text(),"export CZ=1\n")
            self.assertTrue((restored/"usr/bin/dpkg-copy").is_symlink())
            self.assertEqual((restored/"usr/bin/dpkg-copy").readlink().as_posix(),"dpkg")

    def test_rejects_wrong_archive_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/"source"; source.mkdir(); fixture(source)
            archive=root/"backup.tar.gz"; create_backup(source,archive)
            with self.assertRaisesRegex(ValueError,"SHA-256"):
                restore_backup(archive,root/"restore","0"*64)

    def test_rejects_wrong_application_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/"source"; source.mkdir(); fixture(source)
            (source/"metadata.json").write_text(json.dumps({"application_id":"com.termux","prefix":PREFIX}))
            with self.assertRaisesRegex(ValueError,"does not identify"):
                create_backup(source,root/"backup.tar.gz")

    def test_rejects_nonempty_restore_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/"source"; source.mkdir(); fixture(source)
            archive=root/"backup.tar.gz"; create_backup(source,archive)
            dest=root/"dest"; dest.mkdir(); (dest/"keep").write_text("safe")
            with self.assertRaisesRegex(ValueError,"must be absent or empty"):
                restore_backup(archive,dest)

    def test_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/"source"; source.mkdir(); fixture(source)
            (source/"usr/bin/escape").symlink_to("../../../../outside")
            with self.assertRaisesRegex(ValueError,"escapes"):
                create_backup(source,root/"backup.tar.gz")

    def test_rejects_archive_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); archive=root/"malicious.tar.gz"; dest=root/"restore"
            with tarfile.open(archive,"w:gz") as tar:
                member=tarfile.TarInfo("../outside")
                payload=b"must-not-escape"
                member.size=len(payload)
                tar.addfile(member,io.BytesIO(payload))
            with self.assertRaisesRegex(ValueError,"unsafe archive path"):
                restore_backup(archive,dest)
            self.assertFalse((root/"outside").exists())

if __name__=="__main__":
    unittest.main()
