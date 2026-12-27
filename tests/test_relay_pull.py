import socket
import threading
import unittest

from smpldoc.adapters.relay_pull import RelayAuthError, RelayError, RelayPull
from tests.contracts import MailInContract, RAW
from tests.fake_relay import FakeRelay
from smpldoc.domain.models import Inbound


class RelayPullContractTest(MailInContract, unittest.TestCase):
    def setUp(self):
        self.relay = FakeRelay()
        self.addCleanup(self.relay.close)
        self.mail = RelayPull(self.relay.url, "tok")

    def deliver(self, raw=RAW, sender="s@x.test", recipient="acme@in.test", verdict="pass"):
        self.relay.deliver(raw, sender, recipient, verdict)
        return raw

    def test_token_is_sent_as_bearer_on_every_call(self):
        self.deliver()
        m = self.mail.poll(1)[0]
        self.mail.fetch(m)
        self.mail.ack(m)
        self.assertTrue(self.relay.seen)
        self.assertEqual({h for _, _, h in self.relay.seen}, {"Bearer tok"})

    def test_an_acknowledged_mail_is_gone_and_any_other_comes_back_when_its_lease_ends(self):
        self.deliver()
        self.deliver()
        acked, left = self.mail.poll(2)
        self.mail.ack(acked)
        self.relay.end_leases()
        self.assertEqual([m.id for m in self.mail.poll(10)], [left.id])

    def test_it_keeps_how_many_emails_still_wait_at_the_relay(self):
        self.assertIsNone(self.mail.waiting)
        for _ in range(3):
            self.deliver()
        self.mail.poll(2)
        self.assertEqual(self.mail.waiting, 1)

    def test_it_names_itself_on_every_call(self):
        # Cloudflare's browser check refuses Python's default "Python-urllib" agent with a 403.
        from smpldoc import __version__
        self.deliver()
        m = self.mail.poll(1)[0]
        self.mail.fetch(m)
        self.mail.ack(m)
        self.assertEqual(set(self.relay.agents), {f"smpldoc-ce/{__version__}"})


class RelayPullSafetyTest(unittest.TestCase):
    def test_plain_http_is_refused_except_loopback(self):
        with self.assertRaises(ValueError):
            RelayPull("http://relay.example.com", "tok")
        with self.assertRaises(ValueError):
            RelayPull("ftp://relay.example.com", "tok")
        RelayPull("https://relay.example.com", "tok")
        RelayPull("http://127.0.0.1:9", "tok")
        RelayPull("http://localhost:9", "tok")

    def test_a_token_is_required(self):
        with self.assertRaises(ValueError):
            RelayPull("https://relay.example.com", "")

    def test_wrong_token_is_an_auth_error(self):
        relay = FakeRelay(token="right")
        self.addCleanup(relay.close)
        with self.assertRaises(RelayAuthError):
            RelayPull(relay.url, "wrong").poll(1)

    def test_redirects_are_never_followed(self):
        target = FakeRelay()
        relay = FakeRelay(redirect_to=target.url + "/v1/messages")
        self.addCleanup(target.close)
        self.addCleanup(relay.close)
        with self.assertRaises(RelayError):
            RelayPull(relay.url, "tok").poll(1)
        self.assertEqual(target.seen, [], "the token must not follow a redirect")

    def test_oversized_message_is_refused(self):
        relay = FakeRelay(raw_pad=2_000_000)
        self.addCleanup(relay.close)
        relay.deliver(RAW, "s@x.test", "acme@in.test", "pass")
        mail = RelayPull(relay.url, "tok", max_bytes=1_000_000)
        from smpldoc.domain.errors import MessageTooLarge
        with self.assertRaises(MessageTooLarge):  # permanent: the runner refuses it once (docs/OPERATIONS.md)
            mail.fetch(mail.poll(1)[0])

    def answered(self, answer: bytes):
        """A relay that sends exactly these bytes, once, then hangs up."""
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def serve():
            conn, _ = server.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(answer)
        threading.Thread(target=serve, daemon=True).start()
        return RelayPull(f"http://127.0.0.1:{server.getsockname()[1]}", "tok")

    def test_an_email_cut_off_on_the_way_is_never_taken_for_a_whole_one(self):
        mail = Inbound("m1", "r1", "s@x.test", "acme@in.test", "pass", 100)
        for answer in (b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nSubject: half an em",
                       b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n64\r\nSubject: half an em"):
            with self.assertRaises(RelayError):
                self.answered(answer).fetch(mail)

    def test_a_garbled_answer_is_a_relay_error(self):
        def poll(answer):
            with self.assertRaises(RelayError, msg=answer) as e:
                self.answered(answer).poll(1, collect_now=True)
            self.assertNotIn("secret", str(e.exception))  # what came is not repeated
        poll(b"\x00\x01 secret\r\n\r\n")
        for body in (b"", b"secret", b"[]", b"null", b'"secret"', b'{"messages": null}', b'{"messages": "ab"}', b'{"messages": [{"id": 1}]}',
                     b'{"messages": [{"id": 1, "receipt": 1, "sender": 1, "recipient": 1, "verdict": "pass", "size": "secret"}]}',
                     b'{"messages": [], "collect_now": "secret"}', b"\xff\xfe"):
            poll(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))

    def test_unreachable_relay_is_a_relay_error(self):
        with self.assertRaises(RelayError):
            RelayPull("http://127.0.0.1:1", "tok", timeout=1).poll(1)


if __name__ == "__main__":
    unittest.main()
