"""scripts/release-image.sh, run against a stand-in `skopeo` that keeps a registry in a folder."""
import hashlib
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "release-image.sh"
IMAGE = "registry.test/smpldoc-ce"

# Every reference is a file: tags and digests of the registry, and the archive. Each copy is logged.
FAKE_SKOPEO = r"""#!/usr/bin/env bash
set -euo pipefail
path() { case "$1" in
  oci-archive:*) echo "${1#oci-archive:}" ;;
  *) echo "$REGISTRY/${1##*/smpldoc-ce[:@]}" ;;
esac; }
command="$1"; shift
case "$command" in
  list-tags)
    [ -z "${REGISTRY_DOWN:-}" ] || { echo "registry is down" >&2; exit 1; }
    { ls "$REGISTRY" | grep -v '^sha256:' || true; } | jq -R . | jq -s '{Tags: .}' ;;
  inspect) [ "$1" = --raw ]; cat "$(path "$2")" ;;
  copy)
    echo "$*" >> "$LOG"
    [ "$1 $2" = "--all --preserve-digests" ]
    cp "$(path "$3")" "$(path "$4")"
    [ -z "${ALTERS_BYTES:-}" ] || echo changed >> "$(path "$4")" ;;
esac
"""


class ReleaseImageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / "registry"
        self.registry.mkdir()
        self.log = self.root / "log"
        fake = self.root / "bin" / "skopeo"
        fake.parent.mkdir()
        fake.write_text(FAKE_SKOPEO)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.archive = self.root / "candidate.tar"
        self.archive.write_text('{"index": "tested"}\n')
        self.digest = "sha256:" + hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def run_script(self, *args, **env):
        path = f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}"
        return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True,
                              env={**os.environ, "PATH": path, "REGISTRY": str(self.registry),
                                   "LOG": str(self.log), **env})

    def push(self, **env):
        return self.run_script("push", str(self.archive), IMAGE, "0.1.6", self.digest, **env)

    def promote(self, **env):
        return self.run_script("promote", IMAGE, "0.1.6", self.digest, **env)

    def pushed(self):
        """A registry that holds the candidate, by tag and by digest."""
        for name in ("0.1.6-candidate", self.digest):
            (self.registry / name).write_bytes(self.archive.read_bytes())

    def tags(self):
        return sorted(p.name for p in self.registry.iterdir() if not p.name.startswith("sha256:"))

    def copies(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_push_adds_the_candidate_tag_only(self):
        result = self.push()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.tags(), ["0.1.6-candidate"])

    def test_push_refuses_an_archive_that_is_not_the_tested_one(self):
        self.archive.write_text("something else")
        self.assertEqual(self.push().returncode, 1)
        self.assertEqual(self.tags(), [])

    def test_push_again_with_the_same_image_changes_nothing(self):
        self.pushed()
        self.assertEqual(self.push().returncode, 0)
        self.assertEqual(self.copies(), [])

    def test_a_version_has_one_candidate(self):
        (self.registry / "0.1.6-candidate").write_text("an earlier candidate")
        result = self.push()
        self.assertEqual(result.returncode, 1)
        self.assertIn("next patch", result.stdout)
        self.assertEqual(self.copies(), [])

    def test_promote_copies_by_digest_and_keeps_the_bytes(self):
        self.pushed()
        result = self.promote()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.tags(), ["0.1.6", "0.1.6-candidate"])
        self.assertEqual((self.registry / "0.1.6").read_bytes(), self.archive.read_bytes())
        self.assertIn(f"docker://{IMAGE}@{self.digest} docker://{IMAGE}:0.1.6", self.copies()[0])

    def test_promote_again_changes_nothing(self):
        self.pushed()
        self.promote()
        self.assertEqual(self.promote().returncode, 0)
        self.assertEqual(len(self.copies()), 1)

    def test_promote_never_moves_a_version_tag(self):
        self.pushed()
        (self.registry / "0.1.6").write_text("another image")
        self.assertEqual(self.promote().returncode, 1)
        self.assertEqual(self.copies(), [])

    def test_a_tag_that_ends_up_with_another_digest_fails(self):
        self.pushed()
        result = self.promote(ALTERS_BYTES="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::", result.stdout)

    def test_a_registry_that_does_not_answer_stops_it_before_a_copy(self):
        self.pushed()
        self.assertNotEqual(self.promote(REGISTRY_DOWN="1").returncode, 0)
        self.assertEqual(self.copies(), [])

    def test_promote_refuses_a_digest_the_registry_does_not_hold(self):
        self.assertNotEqual(self.promote().returncode, 0)
        self.assertEqual(self.copies(), [])

    def test_a_malformed_version_or_digest_is_refused(self):
        for version, digest in (("latest", self.digest), ("0.1.6-candidate", self.digest), ("0.1.6", "sha256:abc")):
            with self.subTest(version=version, digest=digest):
                self.assertEqual(self.run_script("promote", IMAGE, version, digest).returncode, 2)
        self.assertEqual(self.copies(), [])


if __name__ == "__main__":
    unittest.main()
