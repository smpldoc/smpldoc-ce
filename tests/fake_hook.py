"""A webhook receiver on loopback for tests: records each call and answers as told."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeHook:
    def __init__(self, answers=((200, b"{}"),)):
        """answers: (status, body) or (status, body, headers) pairs, used in turn; the last one repeats."""
        self.calls, self.answers = [], list(answers)
        hook = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.do_POST()

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                hook.calls.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})
                status, data, *extra = hook.answers.pop(0) if len(hook.answers) > 1 else hook.answers[0]
                self.send_response(status)
                for k, v in (extra[0] if extra else {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
