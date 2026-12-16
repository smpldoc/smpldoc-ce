"""The Cloudflare guide stays true to the code: it is linked from the docs index, every setting it names
exists, every page it links to exists, the portal settings it shows are the ones public mode accepts, and
it never says the engine runs on Cloudflare itself."""
import re
import unittest
from pathlib import Path

from smpldoc.config import KNOWN

ROOT = Path(__file__).resolve().parent.parent
GUIDE = (ROOT / "docs" / "DEPLOY_CLOUDFLARE.md").read_text()


class CloudflareGuideTest(unittest.TestCase):
    def test_it_is_linked_from_the_index_and_the_feature_register(self):
        self.assertIn("(DEPLOY_CLOUDFLARE.md)", (ROOT / "docs" / "README.md").read_text())
        row = next(line for line in (ROOT / "docs" / "FEATURES.md").read_text().splitlines()
                   if line.startswith("| deploy-cloudflare |"))
        self.assertIn("DEPLOY_CLOUDFLARE.md", row)
        self.assertIn("tests/test_cloudflare_doc.py", row)

    def test_every_setting_it_names_exists(self):
        named = set(re.findall(r"SMPLDOC_[A-Z_]+", GUIDE))
        self.assertTrue(named)
        self.assertEqual(named - KNOWN, set())

    def test_every_page_it_links_to_exists(self):
        for target in re.findall(r"\]\(([^)#]+\.md)", GUIDE):
            self.assertTrue((ROOT / "docs" / target).exists(), target)

    def test_the_portal_settings_are_ones_public_mode_accepts(self):
        from smpldoc.portal.web import Portal
        url = re.search(r"SMPLDOC_PUBLIC_URL: (\S+)", GUIDE).group(1)
        self.assertIn("SMPLDOC_PORTAL: public", GUIDE)
        Portal(None, None, mode="public", public_url=url)  # raises if public mode would refuse to start

    def test_images_are_pinned_and_secrets_stay_out_of_the_file(self):
        for image in re.findall(r"image: (\S+)", GUIDE):
            self.assertIn("@sha256:", image)
        self.assertIn("${TUNNEL_TOKEN:?", GUIDE)  # read from .env, never written into compose.yaml

    def test_it_does_not_claim_the_engine_runs_on_cloudflare(self):
        self.assertIn("is not supported", GUIDE)


if __name__ == "__main__":
    unittest.main()
