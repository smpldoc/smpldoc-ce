"""A local stand-in for S3 (path style): ListObjectsV2 (paged), GET, ranged GET, PUT (with If-None-Match: *),
DELETE, server-side copy.
Every request must be signed; the signature is recomputed from the request as received."""
import hashlib
import re
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse
from xml.sax.saxutils import escape

from smpldoc.adapters.sigv4 import sign

ACCESS, SECRET, REGION = "TESTACCESSKEY", "test-secret-key", "us-east-1"


def write_key_files(folder):
    """The fake's own test keys in two files, as an operator would mount them: (key id path, key path)."""
    import os
    paths = (os.path.join(folder, "key_id"), os.path.join(folder, "key"))
    with open(paths[0], "w") as f:
        f.write("TESTACCESSKEY\n")
    with open(paths[1], "w") as f:
        f.write("test-secret-key\n")
    return paths


def write_credentials_file(folder):
    """The fake's test keys as an AWS shared credentials file (AWS_SHARED_CREDENTIALS_FILE)."""
    import os
    path = os.path.join(folder, "credentials")
    with open(path, "w") as f:
        f.write("[default]\naws_access_key_id = TESTACCESSKEY\naws_secret_access_key = test-secret-key\n")
    return path


class FakeS3:
    def __init__(self, bucket="mail", list_body=None, region=REGION):
        """region: the one requests must be signed for. "auto" stands in for Cloudflare R2."""
        self.bucket, self.objects, self.requests, self.list_body, self.region = bucket, {}, [], list_body, region
        self.hang = 0
        self.cut = False  # hang up half-way through each object
        self.lock = threading.Lock()
        s3 = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, body=b"", extra=()):
                self.send_response(code)
                for k, v in extra:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _verify(self):
                auth = self.headers.get("Authorization", "")
                m = re.match(r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/s3/aws4_request, SignedHeaders=([^,]+), Signature=([0-9a-f]{64})$", auth)
                s3.requests.append((self.command, self.path, auth))
                if not m or m.group(1) != ACCESS:
                    return False
                signed = {h: self.headers.get(h) for h in m.group(4).split(";") if h != "host"}
                when = datetime.strptime(self.headers["x-amz-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                # Re-sign from the request as received: every signed header except the ones sign() adds itself.
                others = {k: v for k, v in signed.items() if k not in ("x-amz-date", "x-amz-content-sha256", "x-amz-security-token")}
                expected = sign(self.command, f"http://{self.headers['Host']}{self.path}", others, self.headers["x-amz-content-sha256"],
                                access_key=ACCESS, secret_key=SECRET, region=s3.region, now=when, token=self.headers.get("x-amz-security-token"))
                return expected["Authorization"] == auth

            def _split(self):
                u = urlparse(self.path)
                parts = unquote(u.path).lstrip("/").split("/", 1)
                return parts[0], (parts[1] if len(parts) > 1 else ""), u.query

            def do_GET(self):
                if s3.hang:  # a bucket that never answers in time
                    time.sleep(s3.hang)
                if not self._verify():
                    return self._reply(403, b"<Error><Code>SignatureDoesNotMatch</Code></Error>")
                bucket, key, query = self._split()
                if bucket != s3.bucket:
                    return self._reply(404, b"<Error><Code>NoSuchBucket</Code></Error>")
                if not key:  # ListObjectsV2, paged with continuation-token, honouring start-after
                    q = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                    prefix, after = unquote(q.get("prefix", "")), unquote(q.get("start-after", ""))
                    after = max(after, unquote(q.get("continuation-token", "")))
                    page = int(q.get("max-keys", 1000))
                    matching = sorted(k for k in s3.objects if k.startswith(prefix) and k > after)
                    keys, more = matching[:page], len(matching) > page
                    body = s3.list_body or (
                        '<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                        f"<Name>{bucket}</Name><KeyCount>{len(keys)}</KeyCount><IsTruncated>{'true' if more else 'false'}</IsTruncated>"
                        + (f"<NextContinuationToken>{escape(keys[-1])}</NextContinuationToken>" if more else "")
                        + "".join(f"<Contents><Key>{escape(k)}</Key><Size>{len(s3.objects[k])}</Size>"
                                  f"<ETag>&quot;{hashlib.md5(s3.objects[k], usedforsecurity=False).hexdigest()}&quot;</ETag></Contents>" for k in keys)
                        + "</ListBucketResult>")
                    return self._reply(200, body.encode(), [("Content-Type", "application/xml")])
                if key not in s3.objects:
                    return self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
                data = s3.objects[key]
                rng = self.headers.get("Range")
                if rng:
                    a, b = re.match(r"bytes=(\d+)-(\d+)", rng).groups()
                    return self._reply(206, data[int(a): int(b) + 1])
                if s3.cut:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data[: len(data) // 2])
                    self.close_connection = True
                    return None
                self._reply(200, data)

            def do_DELETE(self):
                if not self._verify():
                    return self._reply(403)
                _, key, _ = self._split()
                s3.objects.pop(key, None)
                self._reply(204)

            def do_PUT(self):  # PutObject (create-only with If-None-Match: *) or CopyObject
                if not self._verify():
                    return self._reply(403)
                _, key, _ = self._split()
                src = unquote(self.headers.get("x-amz-copy-source", "")).lstrip("/")
                if src:
                    sb, _, sk = src.partition("/")
                    if sb != s3.bucket or sk not in s3.objects:
                        return self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
                    s3.objects[key] = s3.objects[sk]
                    return self._reply(200, b"<CopyObjectResult><ETag>x</ETag></CopyObjectResult>")
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.headers.get("x-amz-content-sha256") != hashlib.sha256(body).hexdigest():
                    return self._reply(400, b"<Error><Code>XAmzContentSHA256Mismatch</Code></Error>")
                with s3.lock:
                    if self.headers.get("If-None-Match") == "*" and key in s3.objects:
                        return self._reply(412, b"<Error><Code>PreconditionFailed</Code></Error>")
                    s3.objects[key] = body
                self._reply(200)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def put(self, key, data):
        self.objects[key] = bytes(data)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
