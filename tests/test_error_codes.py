"""Every warning and error has a stable code, listed in smpldoc/domain/codes.py and explained in
docs/ERRORS.md. Every log call in the source follows docs/OPERATIONS.md ("Logs"), checked without running it."""
import ast
import re
import unittest
from pathlib import Path

from smpldoc.domain.codes import CODES
from smpldoc.logs import LANES, NEVER

ROOT = Path(__file__).resolve().parent.parent
SOURCE = sorted((ROOT / "smpldoc").rglob("*.py"))
ERRORS = (ROOT / "docs" / "ERRORS.md").read_text()
LOGGING = (ROOT / "docs" / "OPERATIONS.md").read_text()


def log_calls():
    """(file, line, dict) for every call to log(...) or x.log(...) or self._log(...) with a dict literal."""
    for path in SOURCE:
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            if not isinstance(node, ast.Call) or not node.args or not isinstance(node.args[0], ast.Dict):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name in ("log", "_log"):
                yield path.relative_to(ROOT), node.lineno, node.args[0]


def literal_keys(d):
    out = {}
    for k, v in zip(d.keys, d.values, strict=True):
        if isinstance(k, ast.Constant):
            if isinstance(v, ast.Constant):
                out[k.value] = v.value
            elif isinstance(v, ast.JoinedStr) and v.values and isinstance(v.values[0], ast.Constant):
                out[k.value] = ("prefix", v.values[0].value)  # f"engine.{step}": only its start is known
            else:
                out[k.value] = None
        elif k is None and isinstance(v, ast.Dict):  # {**{...}} spreads
            out.update(literal_keys(v))
    return out


class CatalogTest(unittest.TestCase):
    def test_every_code_is_well_formed_and_explained(self):
        self.assertTrue(CODES)
        for code, (level, summary, action) in CODES.items():
            self.assertRegex(code, r"^SD-[A-Z]+-\d{3}$")
            self.assertIn(level, ("warn", "error"), code)
            self.assertTrue(summary and action, code)

    def test_docs_list_exactly_the_codes_in_the_catalog(self):
        documented = set(re.findall(r"(?m)^### (SD-[A-Z]+-\d{3})$", ERRORS))
        self.assertEqual(documented, set(CODES))

    def test_every_code_named_in_the_source_is_in_the_catalog(self):
        for path in SOURCE:
            for code in re.findall(r"SD-[A-Z]+-\d{3}", path.read_text()):
                self.assertIn(code, CODES, f"{path.name} uses {code}, which is not listed")

    def test_the_guides_are_linked(self):
        index = (ROOT / "docs" / "README.md").read_text()
        self.assertIn("(OPERATIONS.md)", index)
        self.assertIn("(ERRORS.md)", index)
        for lane in LANES:
            self.assertIn(f"`{lane}`", LOGGING)


class LogCallsTest(unittest.TestCase):
    def test_log_calls_were_found(self):
        self.assertGreaterEqual(len(list(log_calls())), 15)

    def test_every_log_call_follows_the_standard(self):
        for path, line, d in log_calls():
            where = f"{path}:{line}"
            keys = literal_keys(d)
            for required in ("lane", "event"):
                self.assertIsInstance(keys.get(required), str, f"{where} has no literal {required}")
            self.assertIn(keys["lane"], LANES, where)
            component = keys.get("component")
            start = component[1] if isinstance(component, tuple) else component
            self.assertIsInstance(start, str, f"{where} has no component, or one that does not name its lane")
            self.assertTrue(start.startswith(keys["lane"] + "."), f"{where}: {start!r} is outside lane {keys['lane']}")
            level = keys.get("level", "info")
            if level in ("warn", "error"):
                self.assertIn("code", keys, f"{where}: a {level} needs a code")
                if keys["code"] is not None:  # a literal; a looked-up code is checked by the catalog test above
                    self.assertIn(keys["code"], CODES, where)
                    self.assertEqual(CODES[keys["code"]][0], level, f"{where}: {keys['code']} is listed as another level")
            self.assertFalse(set(keys) & NEVER, f"{where} logs {set(keys) & NEVER}")


if __name__ == "__main__":
    unittest.main()
