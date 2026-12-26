"""Linking (docs/RELAY_PROTOCOL.md): link a container to the relay with a short code (no token is ever copied)
and collect at the pace the relay asks for."""
import http.server
import io
import os
import stat
import tempfile
import threading
import unittest
from unittest import mock

from smpldoc.adapters.relay_pull import RelayBusy, RelayPull
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.config import load
from smpldoc.http_server import Heartbeat
from smpldoc.main import main, run_loop
from tests.fake_relay import FakeRelay


class Linking(unittest.TestCase):
    def setUp(self):
        self.relay = FakeRelay(token="smpl_" + "t" * 43)
        self.addCleanup(self.relay.close)
        self.data = tempfile.mkdtemp()
        self.env = {"SMPLDOC_DATA_DIR": self.data, "SMPLDOC_RELAY_URL": self.relay.url}
        patcher = mock.patch("smpldoc.link.sleep", lambda s: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cmd(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return main(list(argv), self.env, out=out, err=err), out.getvalue(), err.getvalue()

    def test_link_shows_the_code_saves_the_token_privately_and_sets_up_the_company(self):
        code, out, err = self.run_cmd("link", "--label", "nas-01")
        self.assertEqual(code, 0, err)
        self.assertIn("KQ7F-M2XD", out)
        self.assertIn("https://site.test/start/", out)
        self.assertIn("linked: 3f9a1c7e5b2d8a40@relay.test", out)
        path = os.path.join(self.data, "relay_token")
        self.assertEqual(open(path).read(), self.relay.token)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertNotIn(self.relay.token, out + err)  # never printed
        self.assertIsNotNone(SqliteStore(os.path.join(self.data, "smpldoc.db")).find_company_by_slug("3f9a1c7e5b2d8a40"))

    def test_link_makes_the_data_folder_private_when_there_is_none(self):
        self.env["SMPLDOC_DATA_DIR"] = data = os.path.join(self.data, "new", "data")
        code, _, err = self.run_cmd("link")
        self.assertEqual(code, 0, err)
        self.assertEqual(stat.S_IMODE(os.stat(data).st_mode), 0o700)
        self.assertEqual(load(self.env).relay_token, self.relay.token)

    def test_link_names_itself_on_every_call(self):
        from smpldoc import __version__
        self.assertEqual(self.run_cmd("link")[0], 0)
        self.assertEqual(set(self.relay.agents), {f"smpldoc-ce/{__version__}"})

    def test_linking_again_replaces_the_token_and_keeps_one_company(self):
        self.assertEqual(self.run_cmd("link")[0], 0)
        self.relay.link_pending, self.relay.token = 0, "smpl_" + "u" * 43
        self.assertEqual(self.run_cmd("link")[0], 0)
        self.assertEqual(open(os.path.join(self.data, "relay_token")).read(), self.relay.token)

    def test_an_expired_code_says_so(self):
        self.relay.link_outcome = "expired"
        code, _, err = self.run_cmd("link")
        self.assertEqual(code, 1)
        self.assertIn("expired", err)
        self.assertFalse(os.path.exists(os.path.join(self.data, "relay_token")))

    def refused(self, answers, *said):
        """`link` with these answers from the relay: it fails, says why and saves nothing."""
        def post(opener, url, body, timeout=30):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch("smpldoc.link._post", post):
            code, out, err = self.run_cmd("link")
        self.assertEqual(code, 1)
        for words in said:
            self.assertIn(words, err)
        self.assertEqual(answers, [])
        self.assertFalse(os.path.exists(os.path.join(self.data, "relay_token")))
        return out + err

    START = (200, {"device_code": "d" * 20, "user_code": "KQ7F-M2XD", "expires_in": 600, "interval": 5})

    def test_a_relay_that_cannot_be_reached_or_refuses_is_said_and_nothing_is_saved(self):
        self.refused([OSError("secret.host")], "unreachable: OSError")
        self.refused([(503, {})], "refused to start linking (503)")
        self.refused([(200, {})], "refused to start linking (200)")

    def test_it_waits_through_a_lost_connection_and_a_slow_down(self):
        waits = []
        with mock.patch("smpldoc.link.sleep", waits.append):
            self.refused([self.START, OSError(), (428, {}), (429, {}), (410, {})], "expired")
        self.assertEqual(waits, [5, 5, 5, 10])  # slower after the relay asked for it

    def test_an_answer_without_a_token_and_an_address_is_refused_and_never_printed(self):
        for answer in ({"address": "a@relay.test"}, {"token": 7, "address": "a@relay.test"}, {"token": "smpl_secret", "address": "nobody"}):
            self.assertNotIn("smpl_secret", self.refused([self.START, (200, answer)], "run link again"))

    def test_a_code_nobody_approves_ends_by_itself(self):
        clock = iter([0, 1, 10_000])
        with mock.patch("smpldoc.link.time.monotonic", lambda: next(clock)):
            self.refused([self.START, (428, {})], "expired")

    def test_an_address_that_is_not_a_relay_is_said_plainly(self):
        class Page(http.server.BaseHTTPRequestHandler):
            status, answer = 200, b""

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(self.status)
                self.send_header("Content-Length", str(len(self.answer)))
                self.end_headers()
                self.wfile.write(self.answer)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.env["SMPLDOC_RELAY_URL"] = f"http://127.0.0.1:{server.server_port}"
        for Page.status, Page.answer in ((200, b"<html>Welcome</html>"), (200, b"[]"), (200, b'{"device_code": "d"}'), (404, b"<html>")):
            code, _, err = self.run_cmd("link")
            self.assertEqual(code, 1)
            self.assertIn(f"the relay refused to start linking ({Page.status})", err)

    def test_a_token_that_cannot_be_saved_leaves_no_half_file(self):
        from smpldoc.link import _save_token
        with mock.patch("smpldoc.link.os.replace", side_effect=OSError), self.assertRaises(OSError):
            _save_token(self.data, "smpl_x")
        self.assertEqual(os.listdir(self.data), [])

    def test_the_saved_token_is_used_when_no_token_setting_is_given(self):
        with open(os.path.join(self.data, "relay_token"), "w") as f:
            f.write("smpl_" + "s" * 43)
        self.assertEqual(load(self.env).relay_token, "smpl_" + "s" * 43)
        self.assertEqual(load({**self.env, "SMPLDOC_RELAY_TOKEN": "explicit"}).relay_token, "explicit")


class Pace(unittest.TestCase):
    def test_a_too_soon_answer_says_how_long_to_wait(self):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        relay.retry_after = 1234
        with self.assertRaises(RelayBusy) as e:
            RelayPull(relay.url, "tok").poll(10)
        self.assertEqual(e.exception.retry_after, 1234)

    def test_the_loop_waits_as_told_and_stays_healthy(self):
        waits, logs, beat = [], [], Heartbeat()

        class Busy:
            def run_once(self):
                raise RelayBusy(1800)

        run_loop(Busy(), beat, 30, lambda s: waits.append(s) or len(waits) >= 2, logs.append)
        self.assertEqual(waits, [1800, 1800])  # no error backoff: being paced is normal
        self.assertTrue(beat.fresh(60))
        self.assertEqual(logs[0], {"lane": "engine", "component": "engine.mail_in", "event": "relay_waiting", "seconds": 1800})

    def test_an_absurd_wait_is_capped_at_an_hour_and_a_bit(self):
        waits = []

        class Busy:
            def run_once(self):
                raise RelayBusy(10 ** 9)

        run_loop(Busy(), Heartbeat(), 30, lambda s: waits.append(s) or True, lambda f: None)
        self.assertEqual(waits, [3900])
