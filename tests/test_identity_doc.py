"""The identity and secrets guide stays true to the code: it is linked, every access policy it shows is
valid JSON that grants exactly what the code uses and nothing broader, every setting it names exists,
and it describes only what is built, pointing to the README for what comes next."""
import json
import re
import unittest
from pathlib import Path

from smpldoc.config import KNOWN

ROOT = Path(__file__).resolve().parent.parent
GUIDE = (ROOT / "docs" / "IDENTITY.md").read_text()
CREDS = (ROOT / "smpldoc" / "adapters" / "aws_creds.py").read_text()
TEMPLATE = (ROOT / "deploy" / "aws" / "mail-intake.yaml").read_text()


def policies():
    """Each ```json block that is an IAM policy, keyed by the heading above it."""
    found, heading, block = {}, "", None
    for line in GUIDE.splitlines():
        if block is not None:
            if line.startswith("```"):
                doc = json.loads("\n".join(block))
                if isinstance(doc, dict) and "Statement" in doc:
                    found[heading] = doc
                block = None
            else:
                block.append(line)
        elif line.startswith("#"):
            heading = line.lstrip("#").strip()
        elif line.startswith("```json"):
            block = []
    return found


def actions(policy):
    out = set()
    for st in policy["Statement"]:
        a = st["Action"]
        out.update([a] if isinstance(a, str) else a)
    return out


class IdentityGuideTest(unittest.TestCase):
    def test_it_is_linked_from_the_index_the_settings_and_the_aws_guide(self):
        for page in ("README.md", "CONFIG.md", "DEPLOY_AWS.md"):
            self.assertIn("(IDENTITY.md", (ROOT / "docs" / page).read_text(), page)

    def test_it_shows_a_policy_for_each_bucket_use(self):
        names = " ".join(policies())
        self.assertIn("Storage", names)
        self.assertIn("Mail in", names)

    def test_no_policy_grants_a_wildcard_or_more_than_the_code_uses(self):
        for name, p in policies().items():
            for st in p["Statement"]:
                self.assertEqual(st["Effect"], "Allow", name)
                res = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
                self.assertTrue(all(r != "*" and not r.endswith(":::*") for r in res), f"{name} grants every bucket")
            self.assertFalse(any("*" in a for a in actions(p)), f"{name} grants a wildcard action")

    def test_storage_needs_list_read_and_write_and_never_delete(self):
        p = next(v for k, v in policies().items() if "Storage" in k)
        self.assertEqual(actions(p), {"s3:ListBucket", "s3:GetObject", "s3:PutObject"})

    def test_mail_in_grants_what_the_aws_template_grants(self):
        p = next(v for k, v in policies().items() if "Mail in" in k)
        block = TEMPLATE[TEMPLATE.index("ReadPolicy:"):TEMPLATE.index("InstanceRole:")]
        self.assertEqual(actions(p), set(re.findall(r"s3:[A-Z][A-Za-z]+", block)))

    def test_every_setting_it_names_exists(self):
        for name in set(re.findall(r"\bSMPLDOC_[A-Z_]+", GUIDE)):
            self.assertIn(name, KNOWN, f"{name} is not a setting")
        for name in set(re.findall(r"\bAWS_[A-Z_]+", GUIDE)):
            self.assertIn(f'"{name}"', CREDS, f"{name} is not read by the credential provider")

    def test_it_states_the_baseline_and_why_keys_are_not_kept_inside(self):
        for words in ("One identity per container", "No key where a role exists", "image is public",
                      "replace the file", "never holds a cloud key"):
            self.assertIn(words, GUIDE)

    def test_it_describes_only_what_is_built(self):
        for planned in ("Azure", "Google Cloud", "managed identity", "OIDC", "Not built yet", "Planned"):
            self.assertNotIn(planned, GUIDE, f"{planned}: plans belong in the README's What's next")
        self.assertIn("../README.md#whats-next", GUIDE)
        self.assertIn("## What's next", (ROOT / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
