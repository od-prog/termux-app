import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from validate_custom_prefix_deb import (
    CUSTOM_PREFIX,
    MAINTAINER_SCRIPTS,
    link_target_stays_in_prefix,
    split_control_list,
    valid_payload_path,
)


class CustomPrefixDebPathTests(unittest.TestCase):
    def test_maintainer_script_constant_lists_only_script_names(self):
        self.assertEqual(
            MAINTAINER_SCRIPTS,
            {"config", "postinst", "postrm", "preinst", "prerm"},
        )

    def test_splits_folded_control_list(self):
        self.assertEqual(
            split_control_list("libfoo (>= 1.0),\n libbar, "),
            ["libfoo (>= 1.0)", "libbar"],
        )

    def test_accepts_valid_parent_directories_required_by_tar(self):
        for path in (".", "./data", "./data/data",
                     "./data/data/com.termux.dev",
                     "./data/data/com.termux.dev/files"):
            with self.subTest(path=path):
                self.assertTrue(valid_payload_path(path, is_directory=True))

    def test_rejects_parent_directory_as_regular_file(self):
        self.assertFalse(valid_payload_path("data", is_directory=False))

    def test_accepts_prefix_root_only_as_directory(self):
        self.assertTrue(valid_payload_path(CUSTOM_PREFIX, is_directory=True))
        self.assertFalse(valid_payload_path(CUSTOM_PREFIX, is_directory=False))

    def test_accepts_files_inside_custom_prefix(self):
        self.assertTrue(valid_payload_path(CUSTOM_PREFIX + "/share/LICENSES/GPL-3.0.txt"))

    def test_rejects_malicious_outside_prefix_files(self):
        for path in ("etc/profile", "data/data/com.termux/files/usr/bin/sh",
                     "data/data/com.termux.dev/files/usr/../../../../outside"):
            with self.subTest(path=path):
                self.assertFalse(valid_payload_path(path))

    def test_accepts_relative_link_resolving_inside_prefix(self):
        self.assertTrue(link_target_stays_in_prefix(
            CUSTOM_PREFIX + "/share/doc/termux-licenses/copyright",
            "../../LICENSES/GPL-3.0.txt",
        ))

    def test_rejects_relative_link_escaping_prefix(self):
        self.assertFalse(link_target_stays_in_prefix(
            CUSTOM_PREFIX + "/share/doc/termux-licenses/copyright",
            "../../../../../../etc/passwd",
        ))

    def test_accepts_absolute_custom_prefix_link(self):
        self.assertTrue(link_target_stays_in_prefix(
            CUSTOM_PREFIX + "/bin/tool",
            "/data/data/com.termux.dev/files/usr/lib/tool",
        ))

    def test_rejects_official_or_other_absolute_link(self):
        self.assertFalse(link_target_stays_in_prefix(
            CUSTOM_PREFIX + "/bin/tool",
            "/data/data/com.termux/files/usr/lib/tool",
        ))
        self.assertFalse(link_target_stays_in_prefix(
            CUSTOM_PREFIX + "/bin/tool",
            "/system/bin/sh",
        ))

    def test_rejects_nul_in_link_target(self):
        self.assertFalse(link_target_stays_in_prefix(
            CUSTOM_PREFIX + "/bin/tool",
            "/data/data/com.termux.dev/files/usr/lib/tool\x00evil",
        ))


if __name__ == "__main__":
    unittest.main()
