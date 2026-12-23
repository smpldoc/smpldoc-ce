"""Claims the docs make about the project itself must be true of the repository: a check the docs say
CI runs is in a workflow, and advice that only works on some storage providers says which."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = {p.name: p.read_text() for p in (ROOT / "docs").glob("*.md")}
WORKFLOWS = "".join(p.read_text() for p in (ROOT / ".github" / "workflows").glob("*.yml"))


class DocClaimsTest(unittest.TestCase):
    def test_a_tool_the_docs_say_ci_runs_is_in_a_workflow(self):
        for tool in ("cfn-lint", "checkov", "tfsec", "hadolint"):
            if tool in WORKFLOWS:
                continue
            for name, text in DOCS.items():
                if tool in text:
                    self.fail(f"{name} names {tool}, which no workflow runs")

    def test_a_doc_named_in_a_deploy_file_exists(self):
        for path in [ROOT / "compose.yaml", *(p for p in (ROOT / "deploy").rglob("*") if p.is_file())]:
            for name in re.findall(r"\bdocs/[A-Za-z0-9_./-]+\.md", path.read_text()):
                self.assertTrue((ROOT / name).is_file(), f"{path.relative_to(ROOT)} names {name}")

    def test_versioning_advice_says_cloudflare_r2_has_none(self):
        # R2 keeps no old versions of an object, so "turn on versioning" alone is advice an R2 user
        # cannot follow, and would leave them thinking a deleted file can be brought back.
        for name in ("RECOVERY.md", "CONFIG.md"):
            # One piece of advice: a paragraph, a list item (with its wrapped lines) or a table row.
            for item in re.split(r"\n\s*\n|\n(?=\s*(?:\d+\.|-|\|) )", DOCS[name]):
                if re.search(r"versioning", item, re.I) and "R2" not in item:
                    self.fail(f"{name}: versioning advice without the R2 exception: {item.strip()[:120]}")


if __name__ == "__main__":
    unittest.main()
