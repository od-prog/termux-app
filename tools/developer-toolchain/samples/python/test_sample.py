import unittest

def normalize_name(value: str) -> str:
    return " ".join(value.strip().split()).title()

class NormalizeNameTests(unittest.TestCase):
    def test_collapses_whitespace_and_normalizes_case(self):
        self.assertEqual(normalize_name("  cZ   developer  "), "Cz Developer")

    def test_empty_input_is_stable(self):
        self.assertEqual(normalize_name("  "), "")

if __name__ == "__main__":
    unittest.main()
