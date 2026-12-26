"""The plugin commands (docs/PLUGINS.md): add, list with state, test, delete, import and export, through main()
on a data folder exactly like the container's."""
import io
import json
import os
import tempfile
import unittest

from smpldoc.config import load
from smpldoc.main import _open, main
from smpldoc.plugin_host import _write_json
from tests.fake_s3 import REGION, FakeS3, write_key_files


class PluginCommandsTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.env = {"SMPLDOC_DATA_DIR": self.data}
        store = _open(load(self.env, need_relay=False))  # a folder from before: `add-company` starts a new one at the highest level
        store.add_company("acme", "Acme")
        store.close()

    def cli(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        return main(list(argv), self.env, out=out, err=err, stdin=stdin), out.getvalue(), err.getvalue()

    def raised(self):
        self.assertEqual(self.cli("feature-level", "raise")[0], 0)

    def test_kinds_are_listed_with_their_settings(self):
        code, out, _ = self.cli("plugin-kinds")
        self.assertEqual(code, 0)
        self.assertIn("s3  A bucket on Amazon S3, Cloudflare R2", out)
        self.assertIn("action watch (in)", out)
        self.assertIn("watch.folder (default ''", out)
        self.assertIn("bucket (required", out)
        self.assertIn("credentials: platform | files", out)

    def test_adding_needs_the_feature_level_and_says_how(self):
        code, _, err = self.cli("plugin-add", "acme", "scans", "s3-watch", "bucket=scans", "region=us-east-1")
        self.assertEqual(code, 1)
        self.assertIn("feature-level raise", err)

    def test_add_list_delete(self):
        self.raised()
        code, out, err = self.cli("plugin-add", "acme", "scans", "s3-watch", "bucket=scans", "region=us-east-1", "folder=in/",
                                  r"match=\.pdf$")
        self.assertEqual(code, 0, err)
        self.assertIn("plugin scans added", out)
        code, out, _ = self.cli("plugins", "acme")
        self.assertEqual(code, 0)
        self.assertIn("scans  s3\n  watch  not run yet  s3://scans/in/ match \\.pdf$", out)
        code, _, err = self.cli("plugin-add", "acme", "bad", "s3-watch", "bucket=scans")
        self.assertEqual(code, 1)
        self.assertIn("region", err)
        self.assertEqual(self.cli("plugin-delete", "acme", "scans")[0], 0)
        self.assertEqual(self.cli("plugin-delete", "acme", "scans")[0], 1)
        self.assertEqual(self.cli("plugins", "acme")[1], "")

    def test_the_list_shows_what_the_running_container_saw(self):
        self.raised()
        self.cli("plugin-add", "acme", "scans", "s3-watch", "bucket=scans", "region=us-east-1")
        from smpldoc.config import load
        from smpldoc.main import _open
        store = _open(load(self.env, need_relay=False), env=self.env)
        cid = store.find_company_by_slug("acme").id
        store.close()
        _write_json(os.path.join(self.data, "plugins", "state.json"),
                    {f"{cid}/scans/watch": {"state": "broken", "code": "SD-PLUG-102", "since": "2026-12-16T10:00:00Z"}})
        out = self.cli("plugins", "acme")[1]
        self.assertIn("  watch  broken since 2026-12-16T10:00:00Z (SD-PLUG-102)", out)

    def test_import_is_all_or_nothing_and_export_reads_back(self):
        self.raised()
        good = {"plugins": [{"name": "scans", "kind": "s3-watch", "settings": {"bucket": "scans", "region": "us-east-1"}},
                            {"name": "drop", "kind": "s3-watch", "settings": {"bucket": "drop", "region": "auto",
                                                                               "endpoint": "https://acct.r2.cloudflarestorage.com"}}]}
        bad = {"plugins": [good["plugins"][0], {"name": "x", "kind": "s3-watch", "settings": {}}]}
        path = os.path.join(self.data, "plugins.json")
        with open(path, "w") as f:
            json.dump(bad, f)
        code, _, err = self.cli("plugin-import", "acme", path)
        self.assertEqual(code, 1)
        self.assertIn("plugin 2 (x)", err)
        self.assertEqual(self.cli("plugins", "acme")[1], "")  # nothing was added
        code, out, err = self.cli("plugin-import", "acme", "-", stdin=io.StringIO(json.dumps(good)))
        self.assertEqual(code, 0, err)
        self.assertIn("2 plugins added", out)
        exported = json.loads(self.cli("plugin-export", "acme")[1])
        self.assertEqual([p["name"] for p in exported["plugins"]], ["drop", "scans"])
        code, _, err = self.cli("plugin-import", "acme", "-", stdin=io.StringIO(json.dumps(good)))
        self.assertEqual(code, 1)
        self.assertIn("already", err)

    def test_a_live_test_against_the_bucket(self):
        s3 = FakeS3(bucket="scans")
        self.addCleanup(s3.close)
        s3.put("in/a.pdf", b"%PDF")
        s3.put("in/b.pdf", b"%PDF")
        self.raised()
        kid, secret = write_key_files(self.data)
        self.cli("plugin-add", "acme", "scans", "s3-watch", "bucket=scans", f"region={REGION}", f"endpoint={s3.url}",
                 "folder=in/", "credentials=files", f"key-id-file={kid}", f"secret-file={secret}")
        code, out, err = self.cli("plugin-test", "acme", "scans")
        self.assertEqual(code, 0, err)
        self.assertIn("ok: watch sees 2 matching files in s3://scans/in/", out)
        with open(secret, "w") as f:
            f.write("wrong")
        code, _, err = self.cli("plugin-test", "acme", "scans")
        self.assertEqual(code, 1)
        self.assertIn("failed: watch: S3Error", err)

    def test_usage_and_unknowns(self):
        self.assertEqual(self.cli("plugins")[0], 1)
        self.assertEqual(self.cli("plugins", "nope")[0], 1)
        self.assertEqual(self.cli("plugin-test", "acme", "nope")[0], 1)
        self.assertEqual(self.cli("plugin-add", "acme", "x")[0], 1)


if __name__ == "__main__":
    unittest.main()
