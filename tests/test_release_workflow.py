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
        self.assertRegex(job(self.text, "publish"), r"needs: test\n")

    def test_a_release_passes_the_same_gates_as_a_pull_request(self):
        # On the tagged commit itself: the upgrade test, and the image built, scanned and run end to end.
        test = job(self.text, "test")
        self.assertIn("fetch-depth: 0", test)
        self.assertIn("scripts/upgrade_test.py", test)
        self.assertRegex(test, r"trivy@sha256:[0-9a-f]{64}")
        self.assertIn("--severity HIGH,CRITICAL --ignore-unfixed --exit-code 1", test)
        self.assertIn("tests.test_local_reader", test)
        self.assertIn("scripts/image_smoke.py", test)
        # The test job holds no write permission; only publish and promote do, after it.
        self.assertNotRegex(test, r"permissions:|: write\b|write-all")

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
        build = job(self.text, "test")
        self.assertIn("provenance: mode=max", build)
        self.assertIn("sbom: true", build)
        publish = job(self.text, "publish")
        self.assertIn("SHA256SUMS", publish)
        self.assertIn("--verify-tag", publish)

    def test_the_image_is_built_once_and_tested_before_it_leaves_the_runner(self):
        # One build of both platforms, into a file. The tests run on that file, and publish pushes that file.
        self.assertEqual(len(re.findall(r"docker/build-push-action@", self.text)), 1)
        self.assertNotRegex(self.text, r"docker (buildx )?build\b|push: true")
        test = job(self.text, "test")
        build = test.index("docker/build-push-action@")
        self.assertIn("platforms: linux/amd64,linux/arm64", test)
        self.assertRegex(test, r"outputs: type=oci,dest=[^\n]+/candidate\.tar")
        unpack = test.index('skopeo copy "oci-archive:$RUNNER_TEMP/candidate.tar"')
        keep = test.index("actions/upload-artifact@")
        self.assertLess(build, unpack)
        self.assertLess(unpack, test.index("trivy@sha256:"))
        self.assertLess(test.index("scripts/image_smoke.py"), keep)
        self.assertIn("digest: ${{ steps.build.outputs.digest }}", test)

    def test_publish_pushes_the_tested_file_as_a_candidate(self):
        publish = job(self.text, "publish")
        self.assertIn("actions/download-artifact@", publish)
        self.assertIn("DIGEST: ${{ needs.test.outputs.digest }}", publish)
        push = publish.index('scripts/release-image.sh push "$RUNNER_TEMP/candidate.tar" "$IMAGE" "${TAG#v}" "$DIGEST"')
        self.assertLess(push, publish.index("cosign sign --yes"))

    def test_the_image_is_labelled_with_its_version_not_as_a_candidate(self):
        # The labels are part of the image, and the image does not change when it is released.
        test = job(self.text, "test")
        self.assertIn("type=semver,pattern={{version}}\n", test)
        self.assertIn("labels: ${{ steps.meta.outputs.labels }}", test)

    def test_the_candidate_is_checked_on_both_platforms(self):
        # Pulled back by digest, with no sign-in, on amd64 and arm64 (Apple Silicon, Graviton).
        check = job(self.text, "check-published")
        self.assertRegex(check, r"needs: \[test, publish\]")
        self.assertIn("DIGEST: ${{ needs.test.outputs.digest }}", check)
        self.assertIn("ubuntu-24.04-arm", check)
        self.assertRegex(check, r"- ubuntu-24\.04\n")
        self.assertIn('docker pull "${IMAGE}@${DIGEST}"', check)
        self.assertIn('cosign verify "${IMAGE}@${DIGEST}"', check)
        self.assertRegex(check, r"trivy@sha256:[0-9a-f]{64}")
        self.assertIn("--severity HIGH,CRITICAL --ignore-unfixed --exit-code 1", check)
        self.assertIn("tests.test_local_reader", check)
        self.assertIn("-m unittest discover -s tests -t .", check)
        self.assertIn('scripts/image_smoke.py "${IMAGE}@${DIGEST}"', check)
        self.assertNotRegex(check, r"write|docker/login-action")

    def test_the_candidate_is_shown_once_the_checks_pass(self):
        ready = job(self.text, "ready")
        self.assertRegex(ready, r"needs: \[test, check-published\]")
        self.assertIn("${IMAGE}@${DIGEST}", ready)
        self.assertIn('>> "$GITHUB_STEP_SUMMARY"', ready)
        self.assertNotIn("write", ready)
        # A failed or skipped check stops it: no condition that runs a job anyway.
        self.assertNotRegex(self.text, r"always\(\)|failure\(\)|cancelled\(\)|continue-on-error")

    def test_a_release_is_its_own_step_and_never_follows_by_itself(self):
        self.assertRegex(self.on, r"options: \[candidate, release\]\n        default: candidate\n")
        by_hand = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' && inputs.step == "
        self.assertIn(f"\n    if: {by_hand}'release'\n", job(self.text, "promote"))
        self.assertIn(f"\n    if: {by_hand}'candidate'\n", job(self.text, "tag"))
        for name in ("test", "publish", "check-published", "ready"):
            self.assertIn("\n    if: startsWith(github.ref, 'refs/tags/v')\n", job(self.text, name))

    def test_only_a_fully_checked_candidate_can_be_released(self):
        promote = job(self.text, "promote")
        find = promote.index('digest=$(bash scripts/tested-candidate.sh "$VERSION")')
        verify = promote.index('cosign verify "${IMAGE}@${DIGEST}"')
        self.assertLess(find, verify)
        self.assertLess(verify, promote.index("release-image.sh promote"))
        self.assertIn('select(.name == "ready")', (ROOT / "scripts" / "tested-candidate.sh").read_text())

    def test_only_promote_adds_the_version_tag_and_shows_the_release(self):
        promote = job(self.text, "promote")
        rest = self.text.replace(promote, "")
        tag = promote.index('scripts/release-image.sh promote "$IMAGE" "$VERSION" "$DIGEST"')
        show = promote.index('gh release edit "v${VERSION}" --repo "$GITHUB_REPOSITORY" --draft=false')
        self.assertLess(tag, show)
        self.assertNotIn("release-image.sh promote", rest)
        self.assertNotIn("--draft=false", rest)
        self.assertIn("--draft", job(self.text, "publish"))
        # Nothing else in the workflow writes a tag to the registry.
        self.assertNotRegex(self.text, r"docker push|imagetools|cosign copy")
        self.assertEqual(re.findall(r"skopeo copy (?!\"oci-archive:\S+ \"docker-archive:)", self.text), [])

    def test_the_digest_is_compared_before_and_after_each_copy(self):
        script = (ROOT / "scripts" / "release-image.sh").read_text()
        before = script.index('[ "$found" = "$digest" ] || fail')
        copy = script.index('skopeo copy --all --preserve-digests "$source"')
        after = script.index('[ "$result" = "$digest" ] || fail')
        self.assertLess(before, copy)
        self.assertLess(copy, after)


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
