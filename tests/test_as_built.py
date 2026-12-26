"""The as-built pages (docs/as-built/): one entry for each feature in smpldoc/features.json, at the version that is
built, naming the tests that are expected to prove it. This keeps the pages, the register and the tests in step."""
import ast
import json
import re
import unittest
from itertools import zip_longest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "docs" / "as-built"
ENTRY = re.compile(r"^### `([a-z0-9-]+)` (\d+\.\d+\.\d+)$", re.M)
SINCE = re.compile(r"^\*Since \d+\.\d+\.\d+\.\* \S", re.M)
TESTS = re.compile(r"^- `((?:tests|scripts)/[a-z0-9_]+\.py)` \(([^)]+)\): \S", re.M)
HEADING = "**Expected tests**"


def entries():
    """[(feature, version, the entry's text)] over every page."""
    found = []
    for page in sorted(PAGES.glob("*.md")):
        text = page.read_text()
        heads = list(ENTRY.finditer(text))
        for head, after in zip_longest(heads, heads[1:]):
            body = text[head.end():after.start() if after else len(text)]
            found.append((head[1], head[2], re.split(r"^## ", body, flags=re.M)[0]))
    return found


def named_tests(text):
    """[(file, [class, ...])] from the lines under "Expected tests"."""
    return [(path, re.findall(r"`(\w+)`", classes)) for path, classes in TESTS.findall(text)]


def classes_with_tests(path):
    """The classes that hold tests of their own, or run a shared contract (tests/contracts.py)."""
    tree = ast.parse((ROOT / path).read_text())
    return {c.name for c in tree.body if isinstance(c, ast.ClassDef)
            and (any(isinstance(m, ast.FunctionDef) and m.name.startswith("test_") for m in c.body)
                 or any(isinstance(b, ast.Name) and b.id.endswith("Contract") for b in c.bases))}


class AsBuiltTest(unittest.TestCase):
    def setUp(self):
        self.features = json.loads((ROOT / "smpldoc" / "features.json").read_text())["features"]
        self.entries = entries()

    def test_every_feature_has_one_entry_at_the_version_that_is_built(self):
        self.assertEqual(sorted((name, version) for name, version, _ in self.entries),
                         sorted((name, f["version"]) for name, f in self.features.items()))

    def test_every_entry_says_since_when_what_it_does_and_which_tests_prove_it(self):
        for name, _, text in self.entries:
            with self.subTest(feature=name):
                self.assertRegex(text, SINCE)
                before, _, after = text.partition(HEADING)
                self.assertIn("\n- ", before, "facts about how it is built")
                self.assertTrue(named_tests(after), "no expected tests")
                self.assertEqual(after.count("\n- "), len(named_tests(after)), "a line that does not name a file, its classes and what is expected")

    def test_every_feature_has_a_unit_test_and_every_named_test_exists(self):
        for name, _, text in self.entries:
            named = named_tests(text)
            with self.subTest(feature=name):
                self.assertTrue(any(path.startswith("tests/") for path, _ in named), "no unit test")
                for path, classes in named:
                    self.assertTrue((ROOT / path).is_file(), path)
                    self.assertTrue(classes, path)
                    self.assertLessEqual(set(classes), classes_with_tests(path), path)

    def test_every_test_file_is_named_on_a_page(self):
        text = "".join(p.read_text() for p in PAGES.glob("*.md"))
        for path in sorted((ROOT / "tests").glob("test_*.py")):
            self.assertIn(f"`tests/{path.name}`", text)

    def test_the_index_links_every_page_and_lists_every_feature(self):
        index = (PAGES / "README.md").read_text()
        for page in PAGES.glob("*.md"):
            if page.name != "README.md":
                self.assertIn(f"({page.name})", index)
        for name in self.features:
            self.assertIn(f"`{name}`", index)
        self.assertIn("(as-built/README.md)", (ROOT / "docs" / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
