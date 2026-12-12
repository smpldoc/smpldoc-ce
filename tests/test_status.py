"""`python -m smpldoc status`: one JSON answer for a person or an AI assistant setting the container up
(docs/AI_SETUP.md). It says what is set up and the next step, and never prints a secret."""
import io
import json
import os
import tempfile
import unittest

from smpldoc import __version__
from smpldoc.main import _open, main
from smpldoc.config import load
from smpldoc.portal.cli import open_accounts


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.env = {"SMPLDOC_DATA_DIR": self.data, "SMPLDOC_RELAY_URL": "https://relay.example.com"}

    def status(self, env=None):
        out, err = io.StringIO(), io.StringIO()
        code = main(["status"], env or self.env, out=out, err=err)
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue()), out.getvalue()

    def test_a_new_container_says_link_first(self):
        s, _ = self.status()
        self.assertEqual(s["version"], __version__)
        self.assertEqual(s["mail"], {"source": "relay", "relay_host": "relay.example.com", "linked": False})
        self.assertFalse(s["portal"]["admin_exists"])
        self.assertEqual(s["portal"]["mode"], "local")
        self.assertEqual(s["jobs"], {})
        self.assertFalse(s["running"])
        self.assertIn("link", s["next_steps"][0])

    def test_once_linked_and_set_up_it_has_no_next_step(self):
        with open(os.path.join(self.data, "relay_token"), "w") as f:
            f.write("sd_live_secret_value")
        accounts = open_accounts(self.data)
        accounts.close()
        store = _open(load(self.env))
        acme = store.add_company("acme", "Acme")
        store.create_job(acme.id, "s1", "a@b.test", "Hi", "raw/1", "held", [])
        store.close()
        s, raw = self.status()
        self.assertTrue(s["mail"]["linked"])
        self.assertEqual(s["mailboxes"], ["acme"])
        self.assertEqual(s["jobs"], {"held": 1})
        self.assertNotIn("sd_live_secret_value", raw)
        self.assertTrue(any("setup" in step for step in s["next_steps"]))  # no portal admin yet

    def test_it_works_with_bad_settings_and_says_what_is_wrong(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(main(["status"], {"SMPLDOC_DATA_DIR": self.data, "SMPLDOC_PORTAL": "everywhere"}, out=out, err=err), 2)
        self.assertIn("config error", err.getvalue())


if __name__ == "__main__":
    unittest.main()
