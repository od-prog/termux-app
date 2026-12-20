import gzip
import io
import lzma
import sys
import tarfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import repair_custom_prefix_runtime_metadata as repair


def _ar_header(name: str, size: int) -> bytes:
    header = (
        f"{name:<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{size:<10}`\n"
    ).encode("ascii")
    assert len(header) == 60
    return header


def _build_deb(control_text: str, compression: str = "xz") -> bytes:
    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w:", format=tarfile.GNU_FORMAT) as archive:
        data = control_text.encode("utf-8")
        info = tarfile.TarInfo("./control")
        info.size = len(data)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(data))
    raw_tar = tar_buffer.getvalue()
    if compression == "xz":
        control_name = "control.tar.xz"
        control_data = lzma.compress(raw_tar, format=lzma.FORMAT_XZ, preset=6)
    elif compression == "gz":
        import gzip

        control_name = "control.tar.gz"
        control_data = gzip.compress(raw_tar, mtime=0)
    elif compression == "zst":
        control_name = "control.tar.zst"
        control_data = raw_tar
    else:
        raise AssertionError(compression)
    data_payload = b"opaque-payload-archive-bytes"
    members = [
        ("debian-binary/", b"2.0\n"),
        (control_name + "/", control_data),
        ("data.tar.xz/", data_payload),
    ]
    output = bytearray(b"!<arch>\n")
    for name, payload in members:
        output.extend(_ar_header(name, len(payload)))
        output.extend(payload)
        if len(payload) % 2:
            output.append(0x0A)
    return bytes(output)


def _extract_control(deb_bytes: bytes) -> str:
    for name, _header, payload in repair.parse_ar(deb_bytes):
        stripped = name.rstrip("/")
        if stripped.startswith("control.tar"):
            if stripped.endswith(".gz"):
                raw = gzip.decompress(payload)
            elif stripped.endswith(".xz"):
                raw = lzma.decompress(payload)
            else:
                raw = payload
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
                member = archive.getmember("./control")
                return archive.extractfile(member).read().decode("utf-8")
    raise AssertionError("control member not found")


class RewriteDebTests(unittest.TestCase):
    def test_adds_dependency_and_preserves_payload_bytes(self):
        original = _build_deb(
            "Package: cmake\nVersion: 4.5.1\nArchitecture: aarch64\n"
            "Depends: zlib\nDescription: test\n"
        )
        repaired, _control_archive = repair.rewrite_deb(
            original, ["libandroid-execinfo"]
        )
        self.assertNotEqual(original, repaired)
        original_members = {
            name.rstrip("/"): payload
            for name, _header, payload in repair.parse_ar(original)
        }
        repaired_members = {
            name.rstrip("/"): payload
            for name, _header, payload in repair.parse_ar(repaired)
        }
        self.assertEqual(original_members["data.tar.xz"], repaired_members["data.tar.xz"])
        self.assertEqual(original_members["debian-binary"], repaired_members["debian-binary"])
        control = _extract_control(repaired)
        self.assertIn(
            "Depends: zlib, libandroid-execinfo\n", control
        )
        self.assertEqual(control.count("Depends:"), 1)

    def test_supports_gzip_control_archive(self):
        original = _build_deb(
            "Package: tool\nVersion: 1\nArchitecture: aarch64\nDescription: test\n",
            compression="gz",
        )
        repaired, _control_archive = repair.rewrite_deb(original, ["libfoo"])
        self.assertIn("Depends: libfoo", _extract_control(repaired))

    def test_rejects_unsupported_compression(self):
        with self.assertRaisesRegex(SystemExit, "Unsupported control archive"):
            repair.rewrite_deb(
                _build_deb(
                    "Package: tool\nVersion: 1\nArchitecture: aarch64\nDescription: test\n",
                    compression="zst",
                ),
                ["libfoo"],
            )


if __name__ == "__main__":
    unittest.main()
