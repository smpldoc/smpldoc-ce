"""The webhook adapter: one POST, a time limit, no redirects, a capped answer, and errors that say whether
a retry can help. Against a receiver on loopback, so no network is needed."""
import socket
import unittest

from smpldoc.adapters.webhook_out import MAX_ANSWER_BYTES, WebhookOut
from smpldoc.domain.errors import HookBadAnswer, HookRefused, HookUnreachable
from tests.fake_hook import FakeHook


class WebhookOutTest(unittest.TestCase):
    def receiver(self, *answers):
        hook = FakeHook(answers or ((200, b"{}"),))
        self.addCleanup(hook.close)
        return hook

    def test_posts_the_body_and_headers_and_returns_the_answer(self):
        hook = self.receiver((200, b'{"status":"approved"}'))
        got = WebhookOut().call(hook.url, b'{"a":1}', {"Content-Type": "application/json", "Smpldoc-Job": "J1"}, 5)
        self.assertEqual((got.status, got.body), (200, b'{"status":"approved"}'))
        (call,) = hook.calls
        self.assertEqual((call["method"], call["path"], call["body"]), ("POST", "/hook", b'{"a":1}'))
        self.assertEqual(call["headers"]["Smpldoc-Job"], "J1")

    def test_any_2xx_is_success_even_with_an_empty_answer(self):
        hook = self.receiver((204, b""))
        self.assertEqual(WebhookOut().call(hook.url, b"{}", {}, 5).body, b"")

    def test_a_202_brings_its_status_address_and_retry_after(self):
        hook = self.receiver((202, b"", {"Location": "/status/7", "Retry-After": "30"}))
        got = WebhookOut().call(hook.url, b"{}", {}, 5)
        self.assertEqual((got.status, got.location, got.retry_after), (202, "/status/7", "30"))

    def test_a_check_is_a_get_with_no_body(self):
        hook = self.receiver((200, b'{"status":"done"}'))
        got = WebhookOut().poll(hook.url + "/status/7", {"Smpldoc-Job": "J1"}, 5)
        self.assertEqual((got.status, got.body), (200, b'{"status":"done"}'))
        (call,) = hook.calls
        self.assertEqual((call["method"], call["path"], call["body"]), ("GET", "/hook/status/7", b""))
        self.assertEqual(call["headers"]["Smpldoc-Job"], "J1")

    def test_a_refusal_is_permanent(self):
        for status in (400, 401, 403, 404, 410, 422):
            hook = self.receiver((status, b"no"))
            with self.assertRaises(HookRefused, msg=status) as caught:
                WebhookOut().call(hook.url, b"{}", {}, 5)
            self.assertTrue(caught.exception.permanent)

    def test_busy_or_broken_services_can_be_retried(self):
        for status in (408, 429, 500, 502, 503):
            hook = self.receiver((status, b""))
            with self.assertRaises(HookUnreachable, msg=status) as caught:
                WebhookOut().call(hook.url, b"{}", {}, 5)
            self.assertFalse(caught.exception.permanent)

    def test_a_redirect_is_never_followed(self):
        target = self.receiver((200, b"{}"))
        hook = self.receiver((302, b"", {"Location": target.url}))
        with self.assertRaises(HookRefused):
            WebhookOut().call(hook.url, b"{}", {}, 5)
        self.assertEqual(target.calls, [], "the body went somewhere the operator did not name")

    def test_an_answer_that_is_too_big_is_refused(self):
        hook = self.receiver((200, b"x" * (MAX_ANSWER_BYTES + 1)))
        with self.assertRaises(HookBadAnswer):
            WebhookOut().call(hook.url, b"{}", {}, 5)

    def test_nobody_listening_can_be_retried(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with self.assertRaises(HookUnreachable):
            WebhookOut().call(f"http://127.0.0.1:{port}/hook", b"{}", {}, 2)

    def test_the_error_names_say_nothing_from_the_answer(self):
        hook = self.receiver((400, b"secret detail"))
        with self.assertRaises(HookRefused) as caught:
            WebhookOut().call(hook.url, b"{}", {}, 5)
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
