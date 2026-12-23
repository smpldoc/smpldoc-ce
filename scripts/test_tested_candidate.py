"""tested-candidate.sh names the digest to release, and refuses a version that is not a fully checked draft."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("tested-candidate.sh")
IMAGE = "ghcr.io/smpldoc/smpldoc-ce"
DIGEST = "sha256:" + "a" * 64

GH = """#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path
state, args = json.load(open(os.environ["STATE"])), sys.argv[1:]
if args[:2] == ["release", "view"]:
    if state["draft"] is None: sys.exit(1)
    print(json.dumps(state["draft"]))
elif args[:2] == ["release", "download"]:
    for f in Path(state["files"]).iterdir(): shutil.copy(f, args[args.index("--dir") + 1])
elif "/commits/" in args[1]: print("c0ffee")
elif "/runs?" in args[1]:
    assert "head_sha=c0ffee" in args[1] and "branch=v0.1.6" in args[1], args
    print("\\n".join(state["runs"]))
elif "/jobs" in args[1]: print(state["runs"][args[1].split("/runs/")[1].split("/")[0]])
"""
COSIGN = """#!/usr/bin/env bash
[ "$SIGNED" = yes ] && [[ "$*" == *"release.yml@refs/tags/v0.1.6 "* ]]
"""


class TestedCandidateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, text in (("gh", GH), ("cosign", COSIGN)):
            (self.dir / name).write_text(text)
            (self.dir / name).chmod(0o755)
        self.files = self.dir / "files"
        self.files.mkdir()
        self.image = self.files / "smpldoc-ce-v0.1.6.image.txt"
        self.image.write_text(f"{IMAGE}@{DIGEST}\n")
        digest = hashlib.sha256(self.image.read_bytes()).hexdigest()
        (self.files / "smpldoc-ce-v0.1.6.SHA256SUMS").write_text(f"{digest}  {self.image.name}\n")

    def run_script(self, version="0.1.6", draft=True, runs=None, signed="yes"):
        state = self.dir / "state.json"
        state.write_text(json.dumps({"draft": draft, "files": str(self.files), "runs": {"1": "success"} if runs is None else runs}))
        env = {**os.environ, "PATH": f"{self.dir}:{os.environ['PATH']}", "STATE": str(state), "SIGNED": signed,
               "GITHUB_REPOSITORY": "smpldoc/smpldoc-ce", "IMAGE": IMAGE}
        return subprocess.run(["bash", str(SCRIPT), version], capture_output=True, text=True, env=env)

    def test_a_checked_draft_gives_its_digest_and_nothing_else(self):
        r = self.run_script()
        self.assertEqual((r.returncode, r.stdout), (0, DIGEST + "\n"), r.stderr)

    def test_any_run_on_the_tag_that_passed_every_check_counts(self):
        self.assertEqual(self.run_script(runs={"2": "failure", "1": "success"}).stdout, DIGEST + "\n")

    def test_it_refuses_anything_else(self):
        for reason, case in {
            "has no candidate": {"draft": None}, "already released": {"draft": False},
            "passed every check": {"runs": {"1": "failure", "2": "", "3": "skipped"}}, "nothing to release": {"runs": {}},
        }.items():
            with self.subTest(reason):
                r = self.run_script(**case)
                self.assertEqual((r.returncode, r.stdout), (1, ""))
                self.assertIn(reason, r.stderr)

    def test_unsigned_or_changed_files_are_refused(self):
        r = self.run_script(signed="no")
        self.assertEqual((r.returncode != 0, r.stdout), (True, ""))
        self.image.write_text(f"{IMAGE}@sha256:{'b' * 64}\n")
        r = self.run_script()
        self.assertEqual((r.returncode != 0, r.stdout), (True, ""))

    def test_a_malformed_version_is_refused(self):
        for version in ("", "v0.1.6", "0.1", "0.1.6;id"):
            self.assertEqual(self.run_script(version).returncode, 2, version)


if __name__ == "__main__":
    unittest.main()
