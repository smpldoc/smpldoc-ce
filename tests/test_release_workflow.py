"""Static checks on the release workflow, so its safety steps cannot be quietly removed.

The workflow itself runs only on a version tag. These tests run on every change."""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = ROOT / ".github" / "workflows" / "release.yml"


def job(text: str, name: str) -> str:
    start = text.index(f"\n  {name}:")
    nxt = re.search(r"\n  [a-z_-]+:\n", text[start + 1:])
    return text[start:start + 1 + nxt.start()] if nxt else text[start:]


class ReleaseWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = RELEASE.read_text()
        cls.on = cls.text[cls.text.index("\non:"):cls.text.index("\npermissions:")]

    def test_it_is_named_for_a_manual_start(self):
        self.assertIn('name: "_manual:release"', self.text)

    def test_only_a_version_tag_or_a_manual_start_runs_it(self):
        self.assertIn('tags: ["v*.*.*"]', self.on)
        self.assertIn("workflow_dispatch:", self.on)
        self.assertNotRegex(self.on, r"pull_request|branches:|schedule:")

    def test_it_defaults_to_read_only(self):
        self.assertRegex(self.text, r"\npermissions:\n  contents: read\n")

    def test_the_tagged_commit_must_already_be_on_main(self):
        test = job(self.text, "test")
        self.assertIn("compare/main...${GITHUB_SHA}", test)
        self.assertRegex(test, r"identical\|behind|behind\|identical")

    def test_the_version_is_checked_before_anything_is_published(self):
        test = job(self.text, "test")
        self.assertIn("scripts/check-version-match.sh", test)
        self.assertIn("scripts/check-release-version.sh", test)
        self.assertRegex(job(self.text, "publish"), r"needs: test")

    def test_a_release_passes_the_same_gates_as_a_pull_request(self):
        # On the tagged commit itself: the upgrade test, and the image built, scanned and run end to end.
        test = job(self.text, "test")
        self.assertIn("fetch-depth: 0", test)
        self.assertIn("scripts/upgrade_test.py", test)
        self.assertRegex(test, r"trivy@sha256:[0-9a-f]{64}")
        self.assertIn("--severity HIGH,CRITICAL --ignore-unfixed --exit-code 1", test)
        self.assertIn("tests.test_local_reader", test)
        self.assertIn("scripts/image_smoke.py", test)
        # The test job holds no write permission; only publish does, after it.
        self.assertNotRegex(test, r"permissions:|write")

    def test_the_image_is_signed_and_then_verified(self):
        publish = job(self.text, "publish")
        # The commands themselves, not the copies echoed into the release notes.
        sign = publish.index('run: cosign sign --yes "${IMAGE}@${DIGEST}"')
        verify = publish.index('\n          cosign verify "${IMAGE}@${DIGEST}"')
        verify_files = publish.index('\n            cosign verify-blob "$file"')
        create = publish.index("gh release create")
        self.assertLess(sign, verify)
        self.assertLess(verify_files, create)
        self.assertIn("--certificate-oidc-issuer https://token.actions.githubusercontent.com", publish)

    def test_it_publishes_no_moving_latest_tag(self):
        self.assertIn("latest=false", self.text)
        self.assertNotRegex(self.text, r"value=latest|:latest\b")

    def test_it_never_uses_a_build_cache_or_a_stored_secret(self):
        self.assertNotRegex(self.text, r"cache-from|cache-to|actions/cache@")
        self.assertEqual(set(re.findall(r"secrets\.([A-Z_]+)", self.text)) - {"GITHUB_TOKEN"}, set())

    def test_files_and_provenance_ship_with_the_release(self):
        publish = job(self.text, "publish")
        self.assertIn("provenance: mode=max", publish)
        self.assertIn("sbom: true", publish)
        self.assertIn("SHA256SUMS", publish)
        self.assertIn("--verify-tag", publish)


    def test_the_published_image_is_checked_on_both_platforms_before_the_release_shows(self):
        # The image people pull is rebuilt by publish, for amd64 and arm64 (Apple Silicon, Graviton).
        # Those exact bytes are pulled back by digest, with no sign-in, and run end to end on each platform.
        check = job(self.text, "check-published")
        self.assertRegex(check, r"needs: publish")
        self.assertIn("ubuntu-24.04-arm", check)
        self.assertRegex(check, r"- ubuntu-24\.04\n")
        self.assertIn('docker pull "${IMAGE}@${DIGEST}"', check)
        self.assertIn('cosign verify "${IMAGE}@${DIGEST}"', check)
        self.assertIn("tests.test_local_reader", check)
        self.assertIn('scripts/image_smoke.py "${IMAGE}@${DIGEST}"', check)
        self.assertNotRegex(check, r"write|docker/login-action")
        self.assertIn("digest: ${{ steps.build.outputs.digest }}", job(self.text, "publish"))

    def test_the_release_stays_a_draft_until_the_published_image_passes(self):
        self.assertIn("--draft", job(self.text, "publish"))
        announce = job(self.text, "announce")
        self.assertRegex(announce, r"needs: check-published")
        self.assertIn('gh release edit "$TAG" --repo "$GITHUB_REPOSITORY" --draft=false', announce)


class ReleaseVersionScriptTest(unittest.TestCase):
    """scripts/check-release-version.sh: the next patch by default, anything bigger only when asked."""

    def run_check(self, version, tags, bigger="false"):
        return subprocess.run(["bash", str(ROOT / "scripts" / "check-release-version.sh"), version, bigger],
                              input="\n".join(tags) + "\n", capture_output=True, text=True).returncode

    def test_any_version_is_fine_for_the_first_release(self):
        self.assertEqual(self.run_check("0.1.0", []), 0)

    def test_the_next_patch_passes(self):
        self.assertEqual(self.run_check("0.1.1", ["refs/tags/v0.1.0"]), 0)

    def test_a_minor_needs_the_box_ticked(self):
        self.assertEqual(self.run_check("0.2.0", ["refs/tags/v0.1.0"]), 1)
        self.assertEqual(self.run_check("0.2.0", ["refs/tags/v0.1.0"], "true"), 0)

    def test_skipped_and_older_numbers_fail(self):
        self.assertEqual(self.run_check("0.1.3", ["refs/tags/v0.1.1"]), 1)
        self.assertEqual(self.run_check("0.3.0", ["refs/tags/v0.1.1"], "true"), 1)
        self.assertEqual(self.run_check("0.1.0", ["refs/tags/v0.1.1"]), 1)

    def test_a_rerun_of_the_same_version_passes(self):
        self.assertEqual(self.run_check("0.1.1", ["refs/tags/v0.1.0", "refs/tags/v0.1.1"]), 0)


class VersionMatchTest(unittest.TestCase):
    def test_the_package_version_is_a_plain_number(self):
        from smpldoc import __version__
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")

    def test_a_version_the_changelog_does_not_name_fails(self):
        result = subprocess.run(["bash", "scripts/check-version-match.sh", "99.0.0"], cwd=ROOT,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("CHANGELOG.md", result.stdout)


if __name__ == "__main__":
    unittest.main()
