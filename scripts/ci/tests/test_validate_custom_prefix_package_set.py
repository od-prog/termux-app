import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from validate_custom_prefix_package_set import (
    alternative_satisfied,
    validate_audit_coverage,
    parse_dependency_field,
    parse_provides,
    verify_audit,
    version_satisfies,
)


class DependencyParsingTests(unittest.TestCase):
    def test_parses_alternatives_and_version_constraints(self):
        parsed = parse_dependency_field(
            "libc++, libffi (>= 1.0), foo | bar (<< 2.0), baz:any"
        )
        self.assertEqual(parsed, [
            [("libc++", None, None, None)],
            [("libffi", None, ">=", "1.0")],
            [("foo", None, None, None), ("bar", None, "<<", "2.0")],
            [("baz", "any", None, None)],
        ])

    def test_preserves_explicit_architecture_qualifiers(self):
        self.assertEqual(
            parse_dependency_field("libfoo:any, libbar:armhf, libbaz:native"),
            [[
                ("libfoo", "any", None, None),
            ], [
                ("libbar", "armhf", None, None),
            ], [
                ("libbaz", "native", None, None),
            ]],
        )

    def test_strips_architecture_restrictions_and_build_profiles(self):
        self.assertEqual(
            parse_dependency_field("libfoo [arm64] <stage1>"),
            [[("libfoo", None, None, None)]],
        )

    def test_folds_control_field_line_wrapping(self):
        self.assertEqual(
            parse_dependency_field("libfoo (>= 1.0),\n libbar"),
            [[("libfoo", None, ">=", "1.0")], [("libbar", None, None, None)]],
        )

    def test_parses_versioned_provides(self):
        self.assertEqual(
            parse_provides("python3 (= 3.14.10), awk"),
            [("python3", "3.14.10"), ("awk", None)],
        )

    def test_rejects_unparseable_dependency(self):
        with self.assertRaises(SystemExit):
            parse_dependency_field("not a package")


class DependencyResolutionTests(unittest.TestCase):
    def setUp(self):
        self.packages = {
            "libffi": {"name": "libffi", "version": "3.4.6", "architecture": "aarch64", "multi_arch": ""},
            "python": {"name": "python", "version": "3.14.10", "architecture": "aarch64", "multi_arch": ""},
        }
        self.virtual = {
            "python3": [(self.packages["python"], None)],
            "awk": [(self.packages["python"], None)],
        }

    def test_accepts_real_package_and_provides(self):
        self.assertTrue(alternative_satisfied(("libffi", None, None, None), self.packages, self.virtual))
        self.assertTrue(alternative_satisfied(("python3", None, None, None), self.packages, self.virtual))

    def test_rejects_missing_package(self):
        self.assertFalse(alternative_satisfied(("missing", None, None, None), self.packages, self.virtual))

    @mock.patch("validate_custom_prefix_package_set.version_satisfies")
    def test_checks_versions_when_constraint_is_present(self, compare):
        compare.return_value = True
        self.assertTrue(
            alternative_satisfied(("libffi", None, ">=", "3.4"), self.packages, self.virtual)
        )
        compare.assert_called_once_with("3.4.6", ">=", "3.4")

    def test_explicit_architecture_accepts_architecture_all_package(self):
        candidate = {
            "name": "data-package",
            "version": "1.0",
            "architecture": "all",
            "multi_arch": "",
        }
        self.assertTrue(
            alternative_satisfied(
                ("data-package", "arm64", None, None),
                {"data-package": candidate},
                {},
                "aarch64",
            )
        )

    def test_any_requires_multi_arch_allowed(self):
        candidate = {
            "name": "libffi",
            "version": "3.4.6",
            "architecture": "aarch64",
            "multi_arch": "",
        }
        self.assertFalse(
            alternative_satisfied(
                ("libffi", "any", None, None),
                {"libffi": candidate},
                {},
                "aarch64",
            )
        )
        candidate["multi_arch"] = "allowed"
        self.assertTrue(
            alternative_satisfied(
                ("libffi", "any", None, None),
                {"libffi": candidate},
                {},
                "aarch64",
            )
        )

    def test_explicit_architecture_qualifier_must_match(self):
        candidate = self.packages["libffi"]
        self.assertFalse(
            alternative_satisfied(
                ("libffi", "armhf", None, None),
                {"libffi": candidate},
                {},
                "aarch64",
            )
        )
        self.assertTrue(
            alternative_satisfied(
                ("libffi", "aarch64", None, None),
                {"libffi": candidate},
                {},
                "aarch64",
            )
        )

    def test_audit_coverage_rejects_extra_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deb = root / "app.deb"
            audits = root / "audits"
            audits.mkdir()
            (audits / "app.deb.json").write_text("{}")
            (audits / "stale.deb.json").write_text("{}")
            with self.assertRaisesRegex(SystemExit, "extra"):
                validate_audit_coverage([deb], audits)

    def test_audit_coverage_rejects_missing_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            audits = Path(temp)
            (audits / "app.deb.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(SystemExit):
                validate_audit_coverage(
                    [Path("app.deb"), Path("git.deb")], audits
                )

    def test_audit_payload_root_uses_configured_prefix(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            audits = directory / "audits"
            audits.mkdir()
            deb = directory / "app.deb"
            package = {
                "deb": deb.name,
                "name": "app",
                "architecture": "aarch64",
                "multi_arch": "",
                "version": "1.0",
            }
            report = {
                "deb": deb.name,
                "package": "app",
                "architecture": "aarch64",
                "multi_arch": "",
                "version": "1.0",
                "payload_root": "custom/root/usr",
                "result": "PASS",
                "official_prefix_occurrences": 0,
            }
            (audits / "app.deb.json").write_text(json.dumps(report))
            self.assertEqual(
                verify_audit(deb, audits, package, "custom/root/usr"),
                report,
            )

    def test_rejects_non_custom_prefix(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            debs = directory / "debs"
            audits = directory / "audits"
            debs.mkdir()
            audits.mkdir()
            args = [
                "validate_custom_prefix_package_set.py",
                "--debs", str(debs),
                "--audits", str(audits),
                "--report", str(directory / "report.json"),
                "--prefix", "data/data/com.termux/files/usr",
            ]
            from validate_custom_prefix_package_set import main
            with mock.patch("sys.argv", args), self.assertRaisesRegex(
                SystemExit, "Unsupported package prefix"
            ):
                main()

    def test_rejects_versioned_virtual_provider_without_version(self):
        self.assertFalse(
            alternative_satisfied(("python3", None, ">=", "3.12"), self.packages, self.virtual)
        )


class VersionComparisonTests(unittest.TestCase):
    def test_reports_missing_dpkg_prerequisite(self):
        with mock.patch(
            "validate_custom_prefix_package_set.subprocess.run",
            side_effect=FileNotFoundError(2, "The system cannot find the file specified"),
        ):
            with self.assertRaisesRegex(SystemExit, "prerequisite 'dpkg' is unavailable"):
                version_satisfies("1.0", ">=", "1.0")

    def test_uses_dpkg_compare_versions_exit_status(self):
        for returncode, expected in ((0, True), (1, False)):
            with self.subTest(returncode=returncode), mock.patch(
                "validate_custom_prefix_package_set.subprocess.run",
                return_value=mock.Mock(returncode=returncode),
            ) as run:
                self.assertEqual(version_satisfies("1.0", ">=", "1.0"), expected)
                run.assert_called_once_with(
                    ["dpkg", "--compare-versions", "1.0", ">=", "1.0"],
                    check=False,
                    stdout=mock.ANY,
                    stderr=mock.ANY,
                )


if __name__ == "__main__":
    unittest.main()
