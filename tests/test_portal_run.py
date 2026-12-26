"""The portal wired into the container: settings, the server, the commands on the machine, and a real
run (docs/decisions/0003-portal-access.md)."""
import http.client
import io
import os
import re
import tempfile
import threading
import time
import unittest
from urllib.parse import urlencode

from smpldoc.config import ConfigError, load
from smpldoc.http_server import Heartbeat, build_server, default_routes
from smpldoc.main import main
from smpldoc.portal.web import Response
from tests.fake_relay import FakeRelay
from tests.test_main import free_port

PASSWORD = "correct horse battery"
CODE = re.compile(r"[A-Z2-7]{4}(?:-[A-Z2-7]{4}){5}")


class SettingsTest(unittest.TestCase):
    def test_portal_is_local_by_default(self):
        c = load({}, need_relay=False)
        self.assertEqual((c.portal, c.public_url), ("local", None))

    def test_public_needs_an_https_address(self):
        for url in (None, "http://docs.example.com", "https://", "https://docs.example.com/path", "docs.example.com"):
            env = {"SMPLDOC_PORTAL": "public"} | ({"SMPLDOC_PUBLIC_URL": url} if url else {})
            with self.assertRaises(ConfigError, msg=url):
                load(env, need_relay=False)
        c = load({"SMPLDOC_PORTAL": "public", "SMPLDOC_PUBLIC_URL": "https://docs.example.com"}, need_relay=False)
        self.assertEqual(c.public_url, "https://docs.example.com")

    def test_unknown_modes_are_refused(self):
        with self.assertRaises(ConfigError):
            load({"SMPLDOC_PORTAL": "open"}, need_relay=False)


class FakePortal:
    def __init__(self):
        self.seen = []

    def max_body(self, path, headers, usual):
        return usual

    def handle(self, req):
        self.seen.append(req)
        return Response(200, b"<p>page</p>", [("Content-Type", "text/html; charset=utf-8")])


class ServerTest(unittest.TestCase):
    def start(self, portal):
        server = build_server("127.0.0.1", 0, default_routes(Heartbeat()), portal=portal)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def call(self, port, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, r.read()

    def test_health_stays_json_and_everything_else_goes_to_the_portal(self):
        portal = FakePortal()
        port = self.start(portal)
        self.assertEqual(self.call(port, "GET", "/healthz")[0], 200)
        self.assertEqual(self.call(port, "GET", "/jobs/acme/1?x=1")[0], 200)
        req = portal.seen[-1]
        self.assertEqual((req.method, req.path, req.query), ("GET", "/jobs/acme/1", "x=1"))
        self.assertEqual(req.headers["host"], f"127.0.0.1:{port}")

    def test_forms_are_passed_on_and_big_bodies_are_refused(self):
        portal = FakePortal()
        port = self.start(portal)
        body = urlencode({"a": "b"}).encode()
        self.assertEqual(self.call(port, "POST", "/sign-in", body, {"Content-Type": "application/x-www-form-urlencoded"})[0], 200)
        self.assertEqual(portal.seen[-1].body, body)
        self.assertEqual(self.call(port, "POST", "/sign-in", b"x" * 20000)[0], 413)
        self.assertEqual(len(portal.seen), 1)

    def test_without_a_portal_only_health_answers(self):
        port = self.start(None)
        self.assertEqual(self.call(port, "GET", "/")[0], 404)
        self.assertEqual(self.call(port, "POST", "/sign-in", b"a=b")[0], 405)


class MachineCommandsTest(unittest.TestCase):
    def setUp(self):
        self.env = {"SMPLDOC_DATA_DIR": tempfile.mkdtemp()}

    def run_cmd(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return main(list(argv), self.env, out=out, err=err), out.getvalue(), err.getvalue()

    def test_setup_prints_a_one_time_code_and_only_until_an_admin_exists(self):
        code, out, err = self.run_cmd("setup")
        self.assertEqual(code, 0, err)
        self.assertRegex(out, CODE)
        self.assertIn("/setup", out)
        from smpldoc.portal.accounts import Accounts
        acc = Accounts(os.path.join(self.env["SMPLDOC_DATA_DIR"], "accounts.db"))
        acc.finish_setup(CODE.search(out).group(0), "ada@example.com", "Ada", PASSWORD)
        acc.close()
        code, out, err = self.run_cmd("setup")
        self.assertEqual(code, 1)
        self.assertIn("user-reset", err)

    def test_people_commands_take_back_control(self):
        self.assertEqual(self.run_cmd("user-add", "ada@example.com", "Ada", "admin")[0], 0)
        code, out, _ = self.run_cmd("user-add", "bo@example.com", "Bo", "member")
        self.assertEqual(code, 0)
        self.assertRegex(out, CODE)
        code, out, _ = self.run_cmd("users")
        self.assertIn("bo@example.com", out)
        self.assertIn("member", out)
        self.assertEqual(self.run_cmd("user-role", "bo@example.com", "admin")[0], 0)
        self.assertEqual(self.run_cmd("user-disable", "bo@example.com")[0], 0)
        self.assertIn("disabled", self.run_cmd("users")[1])
        self.assertEqual(self.run_cmd("user-enable", "bo@example.com")[0], 0)
        code, out, _ = self.run_cmd("user-reset", "bo@example.com")
        self.assertRegex(out, CODE)
        code, out, _ = self.run_cmd("sessions-revoke")
        self.assertEqual(code, 0)
        self.assertIn("ended", out)
        self.assertEqual(self.run_cmd("user-add", "x", "X", "member")[0], 1)
        self.assertEqual(self.run_cmd("user-role", "bo@example.com", "owner")[0], 1)
        self.assertEqual(self.run_cmd("user-disable", "ada@example.com")[0], 0)  # Bo is still an admin
        self.assertEqual(self.run_cmd("user-disable", "bo@example.com")[0], 1)  # the last admin stays


class RunWithPortalTest(unittest.TestCase):
    def test_a_real_run_serves_the_portal_locally_and_logs_no_code(self):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        d = tempfile.mkdtemp()
        port = free_port()
        env = {"SMPLDOC_DATA_DIR": os.path.join(d, "data"), "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
               "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(port)}
        out = io.StringIO()
        self.assertEqual(main(["setup"], env, out=out, err=io.StringIO()), 0)
        code = CODE.search(out.getvalue()).group(0)
        stop, result, err = threading.Event(), [], io.StringIO()
        t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=err, stop=stop)))
        t.start()
        try:
            deadline = time.time() + 10
            status = None
            while time.time() < deadline:
                try:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    c.request("GET", "/setup", headers={"Host": f"localhost:{port}"})
                    status = c.getresponse().status
                    break
                except OSError:
                    time.sleep(0.1)
            self.assertEqual(status, 200)
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            c.request("GET", "/setup", headers={"Host": f"203.0.113.9:{port}"})
            self.assertEqual(c.getresponse().status, 403)
        finally:
            stop.set()
            t.join(15)
        self.assertEqual(result, [0])
        self.assertIn('"portal": "local"', err.getvalue())
        self.assertNotIn(code, err.getvalue())
        self.assertNotIn(code.replace("-", ""), err.getvalue())

    def test_off_turns_the_portal_off(self):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        port = free_port()
        env = {"SMPLDOC_DATA_DIR": tempfile.mkdtemp(), "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
               "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(port), "SMPLDOC_PORTAL": "off"}
        stop, result = threading.Event(), []
        t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=io.StringIO(), stop=stop)))
        t.start()
        try:
            deadline, status = time.time() + 10, None
            while time.time() < deadline:
                try:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    c.request("GET", "/sign-in", headers={"Host": "localhost"})
                    status = c.getresponse().status
                    break
                except OSError:
                    time.sleep(0.1)
            self.assertEqual(status, 404)
        finally:
            stop.set()
            t.join(15)
        self.assertEqual(result, [0])


if __name__ == "__main__":
    unittest.main()
