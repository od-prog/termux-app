import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from validate_custom_prefix_package_set import (
    alternative_satisfied,
    parse_dependency_field,
    parse_provides,
)


class DependencyParsingTests(unittest.TestCase):
    def test_parses_alternatives_and_version_constraints(self):
        parsed = parse_dependency_field(
            "libc++, libffi (>= 1.0), foo | bar (<< 2.0), baz:any"
        )
        self.assertEqual(parsed, [
            [("libc++", None, None)],
            [("libffi", ">=", "1.0")],
            [("foo", None, None), ("bar", "<<", "2.0")],
            [("baz", None, None)],
        ])

    def test_strips_architecture_restrictions_and_build_profiles(self):
        self.assertEqual(
            parse_dependency_field("libfoo [arm64] <stage1>"),
            [[("libfoo", None, None)]],
        )

    def test_folds_control_field_line_wrapping(self):
        self.assertEqual(
            parse_dependency_field("libfoo (>= 1.0),\n libbar"),
            [[("libfoo", ">=", "1.0")], [("libbar", None, None)]],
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
            "libffi": {"name": "libffi", "version": "3.4.6"},
            "python": {"name": "python", "version": "3.14.10"},
        }
        self.virtual = {
            "python3": [(self.packages["python"], None)],
            "awk": [(self.packages["python"], None)],
        }

    def test_accepts_real_package_and_provides(self):
        self.assertTrue(alternative_satisfied(("libffi", None, None), self.packages, self.virtual))
        self.assertTrue(alternative_satisfied(("python3", None, None), self.packages, self.virtual))

    def test_rejects_missing_package(self):
        self.assertFalse(alternative_satisfied(("missing", None, None), self.packages, self.virtual))

    @mock.patch("validate_custom_prefix_package_set.version_satisfies")
    def test_checks_versions_when_constraint_is_present(self, compare):
        compare.return_value = True
        self.assertTrue(
            alternative_satisfied(("libffi", ">=", "3.4"), self.packages, self.virtual)
        )
        compare.assert_called_once_with("3.4.6", ">=", "3.4")

    def test_rejects_versioned_virtual_provider_without_version(self):
        self.assertFalse(
            alternative_satisfied(("python3", ">=", "3.12"), self.packages, self.virtual)
        )


if __name__ == "__main__":
    unittest.main()
