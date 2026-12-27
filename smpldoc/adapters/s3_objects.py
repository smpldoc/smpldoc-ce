"""A small S3-compatible object client on the standard library: get, put (optionally create-only),
and a paged listing. Used by the bucket storage adapters (docs/ARCHITECTURE.md). Every key is relative
to one prefix and is checked, so nothing can be read or written outside it."""
import hashlib
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from http.client import HTTPException
from urllib.parse import quote, urlparse

from smpldoc.adapters.http_body import read_whole
from smpldoc.adapters.s3_inbox import LOOPBACK, S3Error, _NoRedirect, endpoint_for
from smpldoc.adapters.sigv4 import EMPTY_SHA256, sign

SEGMENT = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,255}$")  # no empty, control or backslash segments; . and .. refused below


def check_key(key: str) -> str:
    parts = key.split("/") if isinstance(key, str) else []
    if not parts or any(not SEGMENT.match(p) or p in (".", "..") for p in parts):
        raise ValueError(f"bad object key {key!r}")
    return key


class S3Objects:
    def __init__(self, bucket, region, credentials, *, endpoint=None, prefix="", timeout=30, max_bytes=60_000_000, page=1000):
        if endpoint:
            u = urlparse(endpoint)
            if u.scheme != "https" and not (u.scheme == "http" and u.hostname in LOOPBACK):
                raise ValueError("the S3 endpoint must be https (plain http only on loopback)")
            self.base = endpoint.rstrip("/") + "/" + bucket
        else:
            self.base = endpoint_for(bucket, region)
        if prefix and (not prefix.endswith("/") or any(not SEGMENT.match(p) or p in (".", "..") for p in prefix[:-1].split("/"))):
            raise ValueError("the storage prefix must look like 'smpldoc/'")
        self.region, self.credentials, self.prefix = region, credentials, prefix
        self.timeout, self.max_bytes, self.page = timeout, max_bytes, page
        self._opener = urllib.request.build_opener(_NoRedirect)

    def _error(self, status, message):
        """The error for an answer that is not ok (status 0: no answer)."""
        return S3Error(message)

    def _send(self, method, key="", query="", body=None, headers=None, ok=(200,)):
        path = quote(self.prefix + key, safe="/-_.~@=+") if key else ""  # a listing goes to the bucket root
        url = f"{self.base}/{path}" + (f"?{query}" if query else "")
        c = self.credentials.get()
        payload = hashlib.sha256(body).hexdigest() if body is not None else EMPTY_SHA256
        signed = sign(method, url, headers or {}, payload, access_key=c.access_key, secret_key=c.secret_key, region=self.region, token=c.token)
        req = urllib.request.Request(url, method=method, headers=signed, data=body)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                data = read_whole(resp, self.max_bytes)
                status = resp.status
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in ok:
                return e.code, b""
            if e.code == 403:
                raise self._error(403, "the bucket refused the credentials (403)") from None
            raise self._error(e.code, f"the bucket answered {e.code}") from None
        except (urllib.error.URLError, OSError, HTTPException) as e:
            raise self._error(0, f"the bucket is unreachable: {type(e).__name__}") from None
        if len(data) > self.max_bytes:
            raise S3Error("an object is larger than the allowed size")
        return status, data

    def get(self, key):
        """The object's bytes, or None if there is no such object."""
        status, data = self._send("GET", check_key(key), ok=(200, 404))
        return None if status == 404 else data

    def put(self, key, data, create_only=False):
        """Store bytes. With create_only, an existing object is left alone and False is returned."""
        headers = {"If-None-Match": "*"} if create_only else {}
        status, _ = self._send("PUT", check_key(key), body=bytes(data), headers=headers, ok=(200, 412))
        return status != 412

    def list(self, prefix, start_after=None):
        """Keys under prefix (relative to this client's prefix), in order, after start_after."""
        for key, _size, _etag in self.entries(prefix, start_after):
            yield key

    def entries(self, prefix, start_after=None):
        """(key, size, etag) under prefix, as list() gives keys. Size is -1 and etag "" when the listing leaves them out."""
        token = None
        while True:
            q = f"list-type=2&max-keys={self.page}&prefix={quote(self.prefix + prefix, safe='')}"
            if start_after:
                q += f"&start-after={quote(self.prefix + start_after, safe='')}"
            if token:
                q += f"&continuation-token={quote(token, safe='')}"
            _, body = self._send("GET", query=q)
            if re.search(rb"<!DOCTYPE|<!ENTITY", body, re.IGNORECASE):
                raise S3Error("the bucket sent a listing with entity declarations; refusing it")
            try:
                root = ET.fromstring(body)
            except ET.ParseError:
                raise S3Error("the bucket sent an unreadable listing") from None
            token, truncated = None, False
            for el in root:
                tag = el.tag.rsplit("}", 1)[-1]
                if tag == "Contents":
                    fields = {c.tag.rsplit("}", 1)[-1]: (c.text or "") for c in el}
                    key = fields.get("Key", "")
                    size = fields.get("Size", "")
                    if key.startswith(self.prefix):
                        yield key[len(self.prefix):], int(size) if size.isdigit() else -1, fields.get("ETag", "").strip('"')
                elif tag == "IsTruncated":
                    truncated = (el.text or "").strip() == "true"
                elif tag == "NextContinuationToken":
                    token = el.text
            if not truncated or not token:
                return
