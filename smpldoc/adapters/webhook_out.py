"""Integration adapter for webhooks (docs/INTEGRATIONS.md): one HTTPS POST to an address the operator
named. Outbound only. TLS is verified, a redirect is never followed (the body would go somewhere nobody
named), the answer is capped, and errors say only whether a retry can help, never what the service said."""
import http.client
import urllib.error
import urllib.request

from smpldoc.domain.errors import HookBadAnswer, HookRefused, HookUnreachable

MAX_ANSWER_BYTES = 256_000
RETRYABLE = {408, 425, 429}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class WebhookOut:
    def __init__(self, max_answer=MAX_ANSWER_BYTES):
        self.max_answer = max_answer
        self._opener = urllib.request.build_opener(_NoRedirect)

    def call(self, url, body, headers, timeout):
        req = urllib.request.Request(url, data=body, method="POST", headers=dict(headers))
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                answer = resp.read(self.max_answer + 1)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in RETRYABLE or e.code >= 500:
                raise HookUnreachable(f"the webhook answered {e.code}") from None
            raise HookRefused(f"the webhook answered {e.code}") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as e:
            raise HookUnreachable(f"the webhook could not be reached: {type(e).__name__}") from None
        if len(answer) > self.max_answer:
            raise HookBadAnswer(f"the answer is larger than {self.max_answer} bytes")
        return answer
