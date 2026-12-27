"""What every call to a service has in common: a redirect is never followed, and an answer is read whole or not at all. `HTTPResponse.read(n)` gives back what came when the connection is cut, with
no error, so half an email would pass for a whole one and be acknowledged."""
import urllib.request
from http.client import HTTPException


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A key or a document goes to the address the operator set, and to no other that address may name."""

    def redirect_request(self, *args, **kwargs):
        return None


class CutOff(ConnectionError):
    """The connection ended before the whole answer was there."""


def read_whole(resp, limit: int) -> bytes:
    """Up to `limit` + 1 bytes, so the caller can tell an answer that is too large. CutOff when some are missing."""
    try:
        data = resp.read(limit + 1)
    except HTTPException:  # a chunked answer that stopped
        raise CutOff("the answer was cut off") from None
    said = resp.headers.get("Content-Length") or ""
    if said.isdigit() and len(data) < min(int(said), limit + 1):
        raise CutOff("the answer was cut off")
    return data
