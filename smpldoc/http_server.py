"""A small, closed HTTP surface on the standard library: health checks, and the portal when it is on.
Routes are public or protected. A protected route is refused unless an authenticator says yes,
and with no authenticator it is refused always (fail closed). Any other path goes to the portal,
which does its own sign-in checks (smpldoc/portal/web.py); with no portal it is a 404."""
import json
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional


@dataclass(frozen=True)
class Route:
    path: str
    handler: Callable  # (headers) -> (status, json-able dict, or text)
    public: bool = False


class Heartbeat:
    def __init__(self, clock=time.monotonic):
        self._clock, self._last = clock, None

    def beat(self):
        self._last = self._clock()

    def fresh(self, max_age):
        return self._last is not None and self._clock() - self._last <= max_age


def default_routes(beat: Heartbeat, max_age: float = 300):
    def ready(_):
        return (200, {"status": "ok"}) if beat.fresh(max_age) else (503, {"status": "stale"})
    return [Route("/healthz", lambda _: (200, {"status": "ok"}), public=True),
            Route("/readyz", ready, public=True)]


def build_server(bind, port, routes, authenticator: Optional[Callable] = None, timeout=10, portal=None, max_body=16_384):
    table = {r.path: r for r in routes}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "smpldoc", ""
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass  # request lines can hold identifiers; log nothing here

        def _reply(self, status, payload, head_only=False, extra=()):
            # A route answers a dict (sent as JSON) or text (the /metrics page).
            text = isinstance(payload, str)
            body = payload.encode() if text else json.dumps(payload).encode()
            self.send_response(status)
            for k, v in (("Content-Type", "text/plain; version=0.0.4; charset=utf-8" if text else "application/json"), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                         ("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"),
                         ("Content-Length", str(len(body))), ("Connection", "close"), *extra):
                self.send_header(k, v)
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def _portal(self, method):
            from smpldoc.portal.web import Request
            body = b""
            if method == "POST":
                try:
                    length = int(self.headers.get("Content-Length", ""))
                except ValueError:
                    return self._reply(411, {"error": "length required"})
                headers = {k.lower(): v for k, v in self.headers.items()}
                if length < 0 or length > portal.max_body(self.path.partition("?")[0], headers, max_body):
                    return self._reply(413, {"error": "too large"})
                body = self.rfile.read(length)
            path, _, query = self.path.partition("?")
            headers = {k.lower(): v for k, v in self.headers.items()}
            resp = portal.handle(Request(method, path, query, headers, body))
            self.send_response(resp.status)
            for k, v in [*resp.headers, ("Content-Length", str(len(resp.body))), ("Connection", "close")]:
                self.send_header(k, v)
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(resp.body)

        def _serve(self, head_only):
            route = table.get(self.path.split("?", 1)[0])
            if route is None and portal is not None:
                return self._portal("HEAD" if head_only else "GET")
            if route is None:
                return self._reply(404, {"error": "not found"}, head_only)
            if not route.public and not (authenticator and authenticator(self.headers)):
                return self._reply(401, {"error": "unauthorized"}, head_only,
                                   extra=(("WWW-Authenticate", "Bearer"),))
            try:
                status, payload = route.handler(self.headers)
            except Exception:
                return self._reply(500, {"error": "internal error"}, head_only)
            self._reply(status, payload, head_only)

        def do_GET(self):
            self._serve(False)

        def do_HEAD(self):
            self._serve(True)

        def _no(self):
            self._reply(405, {"error": "method not allowed"}, extra=(("Allow", "GET, HEAD"),))

        def do_POST(self):
            if portal is not None and self.path.split("?", 1)[0] not in table:
                return self._portal("POST")
            self._no()

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _no

    Handler.timeout = timeout
    server = ThreadingHTTPServer((bind, port), Handler)
    server.daemon_threads = True
    return server


def supervise(serve, log, wait):
    """Run `serve` (the portal's web server) and start it again if it stops on an error, more slowly each
    time, up to every 30 seconds. A normal return (shutdown) or `wait` saying stop ends it. A crash
    (BaseException) is not caught. The engine runs in another thread and is not touched."""
    delay = 1
    while True:
        try:
            serve()
            return
        except Exception as exc:
            log({"lane": "ui", "component": "ui.portal", "event": "server.restarted", "level": "error", "code": "SD-UI-202",
                 "error": type(exc).__name__})
            if wait(delay):
                return
            delay = min(delay * 2, 30)
