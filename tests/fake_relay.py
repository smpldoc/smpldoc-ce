"""A local stand-in for a relay (docs/RELAY_PROTOCOL.md). Test use only."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse


class FakeRelay:
    def __init__(self, token="tok", redirect_to=None, raw_pad=0):
        self.token, self.redirect_to, self.raw_pad = token, redirect_to, raw_pad
        # Linking: pending polls before approval, or "expired"; and a collection pace.
        self.link_pending, self.link_outcome, self.linked_address = 1, "approve", "3f9a1c7e5b2d8a40@relay.test"
        self.retry_after = None
        self.collect_now_remaining = 5
        self.queue, self.inflight, self.seen, self.agents = [], {}, [], []
        self.health_reports = []  # bodies of POST /v1/health, parsed
        self._n = 0
        relay = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _auth(self):
                relay.seen.append((self.command, self.path, self.headers.get("Authorization")))
                if self.headers.get("Authorization") != f"Bearer {relay.token}":
                    self.send_response(401); self.end_headers(); return False
                return True

            def _send(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                relay.agents.append(self.headers.get("User-Agent"))
                if not self._auth():
                    return
                u = urlparse(self.path)
                if u.path == "/v1/messages" and relay.retry_after is not None:
                    self.send_response(429)
                    self.send_header("Retry-After", str(relay.retry_after))
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if relay.redirect_to:
                    self.send_response(302); self.send_header("Location", relay.redirect_to); self.end_headers(); return
                if u.path == "/v1/messages":
                    limit = int(parse_qs(u.query).get("limit", ["10"])[0])
                    out = []
                    while relay.queue and len(out) < limit:
                        m = relay.queue.pop(0)
                        relay.inflight[m["receipt"]] = m
                        out.append({k: m[k] for k in ("id", "receipt", "sender", "recipient", "verdict", "size")})
                    answer = {"messages": out, "waiting": len(relay.queue)}
                    if parse_qs(u.query).get("collect") == ["now"]:
                        answer["collect_now"] = {"remaining": relay.collect_now_remaining}
                    return self._send(200, json.dumps(answer).encode())
                if u.path.startswith("/v1/messages/") and u.path.endswith("/raw"):
                    receipt = unquote(u.path[len("/v1/messages/"):-len("/raw")])
                    m = relay.inflight.get(receipt)
                    if not m:
                        return self._send(404)
                    return self._send(200, m["raw"] + b"\0" * relay.raw_pad, "message/rfc822")
                self._send(404)

            def do_POST(self):
                relay.agents.append(self.headers.get("User-Agent"))
                path = urlparse(self.path).path
                if path == "/v1/link":
                    relay.seen.append((self.command, self.path, self.headers.get("Authorization")))
                    return self._send(200, json.dumps({"user_code": "KQ7F-M2XD", "device_code": "d" * 43, "expires_in": 600,
                                                       "interval": 5, "verify_url": "https://site.test/start/"}).encode())
                if path == "/v1/link/token":
                    relay.seen.append((self.command, self.path, self.headers.get("Authorization")))
                    if relay.link_outcome == "expired":
                        return self._send(410, b'{"error":"expired_token"}')
                    if relay.link_pending > 0:
                        relay.link_pending -= 1
                        return self._send(428, b'{"error":"authorization_pending"}')
                    return self._send(200, json.dumps({"token": relay.token, "address": relay.linked_address,
                                                       "pull_url": relay.url}).encode())
                if not self._auth():
                    return
                if path == "/v1/health":
                    length = int(self.headers.get("Content-Length") or 0)
                    relay.health_reports.append((self.headers.get("Content-Type"), json.loads(self.rfile.read(length))))
                    return self._send(204)
                parts = urlparse(self.path).path.split("/")  # '', v1, messages, <receipt>, ack|nack
                if len(parts) == 5 and parts[1] == "v1" and parts[2] == "messages":
                    receipt = unquote(parts[3])
                    m = relay.inflight.pop(receipt, None)
                    if m is None:
                        return self._send(404)
                    if parts[4] == "nack":
                        relay.queue.insert(0, m)
                    return self._send(204)
                self._send(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def deliver(self, raw, sender, recipient, verdict):
        self._n += 1
        self.queue.append({"id": f"m{self._n}", "receipt": f"r{self._n}/x y", "sender": sender,
                           "recipient": recipient, "verdict": verdict, "size": len(raw), "raw": raw})

    def end_leases(self):
        """The lease on every message handed out and not answered runs out: each one waits in the queue again."""
        self.queue[:0] = self.inflight.values()
        self.inflight.clear()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
