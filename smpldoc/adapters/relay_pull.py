"""MailIn adapter that pulls from a relay (docs/RELAY_PROTOCOL.md). Outbound only: the container
opens no inbound port for mail. The one network service it talks to is the relay the operator
configured, and the token is sent only there, never to a redirect target."""
import json
import urllib.error
import urllib.request
from http.client import HTTPException
from urllib.parse import quote, urlparse

from smpldoc import USER_AGENT
from smpldoc.adapters.http_body import NoRedirect, read_whole
from smpldoc.domain.models import Inbound, VERDICTS
from smpldoc.domain.errors import MessageTooLarge

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
TOO_LARGE = "relay response is larger than the allowed size"


class RelayError(Exception):
    pass


class RelayAuthError(RelayError):
    pass


class RelayBusy(RelayError):
    """The relay paces collection, and collect now when it is used up, and said when to come back
    (`429` with `Retry-After`)."""

    def __init__(self, retry_after):
        super().__init__(f"the relay asks to wait {retry_after} seconds")
        self.retry_after = retry_after


def validate_url(base_url):
    u = urlparse(base_url)
    if u.scheme != "https" and not (u.scheme == "http" and u.hostname in LOOPBACK):
        raise ValueError("the relay URL must be https (plain http only on loopback)")


class RelayPull:
    def __init__(self, base_url, token, *, timeout=30, max_bytes=25_000_000, lease_seconds=300):
        if not token:
            raise ValueError("a relay token is required")
        validate_url(base_url)
        self.base, self.token = base_url.rstrip("/"), token
        self.timeout, self.max_bytes, self.lease = timeout, max_bytes, lease_seconds
        self._opener = urllib.request.build_opener(NoRedirect)
        self.collect_now_remaining = None  # what the relay said after the last collect-now
        self.waiting = None  # emails still at the relay after the last collection, when it said

    def _call(self, method, path, limit=None, body=None):
        headers = {"Authorization": f"Bearer {self.token}", "User-Agent": USER_AGENT}
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                body = read_whole(resp, limit or 1_000_000)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RelayAuthError("the relay refused the token") from None
            if e.code == 429:
                raw = (e.headers.get("Retry-After") or "").strip()
                raise RelayBusy(int(raw) if raw.isdigit() else 3600) from None
            raise RelayError(f"relay answered {e.code}") from None
        except (urllib.error.URLError, OSError, HTTPException) as e:
            raise RelayError(f"relay unreachable: {type(e).__name__}") from None
        if len(body) > (limit or 1_000_000):
            raise RelayError(TOO_LARGE)
        return body

    def poll(self, limit, collect_now=False):
        limit = max(1, min(int(limit), 100))
        body = self._call("GET", f"/v1/messages?limit={limit}&lease={self.lease}" + ("&collect=now" if collect_now else ""))
        try:
            parsed = json.loads(body)
            items = parsed["messages"]
            waiting = parsed.get("waiting")  # emails still at the relay after this collection, for /metrics
            self.waiting = waiting if isinstance(waiting, int) and not isinstance(waiting, bool) and waiting >= 0 else None
            if collect_now:
                left = (parsed.get("collect_now") or {}).get("remaining")
                self.collect_now_remaining = left if isinstance(left, int) and 0 <= left <= 100 else None
            return [Inbound(str(i["id"]), str(i["receipt"]), str(i["sender"]), str(i["recipient"]),
                            i["verdict"] if i["verdict"] in VERDICTS else "unknown", int(i["size"]))
                    for i in items]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise RelayError("the relay sent a malformed message list") from None

    def fetch(self, message):
        try:
            return self._call("GET", f"/v1/messages/{quote(message.receipt, safe='')}/raw", self.max_bytes)
        except RelayError as e:
            if str(e) == TOO_LARGE:  # permanent: the runner refuses it once and shows it (docs/OPERATIONS.md)
                raise MessageTooLarge(TOO_LARGE) from None
            raise

    @staticmethod
    def beside(message):
        """Every call here stands alone, so emails can be fetched beside each other."""
        return True

    def ack(self, message):
        self._call("POST", f"/v1/messages/{quote(message.receipt, safe='')}/ack")

    def nack(self, message):
        self._call("POST", f"/v1/messages/{quote(message.receipt, safe='')}/nack")

    def report_health(self, report):
        """The opt-in health report (smpldoc/relay_health.py): part states and codes, to this relay only."""
        self._call("POST", "/v1/health", limit=1000, body=report)
