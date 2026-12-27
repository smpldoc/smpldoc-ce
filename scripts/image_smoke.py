"""Regression test of a built image, end to end, with the same hardening flags users run it with.

    python -B scripts/image_smoke.py smpldoc-ce:ci

It drives the three lanes of a real container through the documented commands and pages only:

- lifecycle: it starts, reports every part healthy, keeps its data across a restart, and says its
  versions in `status` and `/metrics`; its data folder moves to a new volume with the commands in
  docs/RECOVERY.md and the jobs, journal and portal admin come across; `storage-copy` moves it into a
  bucket signed for region "auto", as Cloudflare R2 wants, and a new container on an empty volume runs from it;
- engine: mail from a local stand-in relay is collected, read, matched by a rule and acknowledged,
  so a held job and a ready job come out the other side with the value read from the attachment;
- ui: the first admin is set up with the one-time code, signs in, sees both jobs, and the portal
  refuses a request addressed to another host and sends its security headers.

Throughout, neither the relay token nor any text from the mail may appear in the container's log.
Docker on Linux, host networking, standard library only. Exit code 1 names the first check that failed.
"""
import email.message
import http.cookiejar
import json
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.fake_relay import FakeRelay  # noqa: E402  (a test helper, never shipped in the image)
from tests.fake_s3 import ACCESS, SECRET, FakeS3  # noqa: E402  (a test helper, never shipped in the image)

TOKEN = "smoke-" + uuid.uuid4().hex  # unique, so finding it in a log cannot be a coincidence
SECRET_TEXT = "Tangerine-" + uuid.uuid4().hex[:8]  # a word from the mail body that must never be logged
PASSWORD = "smoke test password"  # noqa: S105  (a throwaway admin in a container deleted at the end)
HARDENING = ["--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "128",
             "--memory", "512m", "--tmpfs", "/tmp:size=16m,noexec,nosuid"]  # noqa: S108  (a tmpfs inside the container)


class SmokeError(Exception):
    pass


def check(ok, what):
    if not ok:
        raise SmokeError(what)
    print(f"  ok   {what}")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def mail(subject, attachment_text):
    m = email.message.EmailMessage()
    m["From"], m["To"], m["Subject"] = "billing@vendor.test", "acme@in.test", subject
    m["Message-ID"] = f"<{uuid.uuid4().hex}@vendor.test>"
    m.set_content(f"Hello, the document is attached. {SECRET_TEXT}\n")
    m.add_attachment(attachment_text.encode(), maintype="text", subtype="plain", filename="doc.txt")
    return m.as_bytes()


class Container:
    def __init__(self, image, relay_url, port):
        self.image, self.port, self.name = image, port, "smpldoc-smoke-" + uuid.uuid4().hex[:8]
        self.volume = self.name + "-data"
        self.env = {"SMPLDOC_RELAY_URL": relay_url, "SMPLDOC_RELAY_TOKEN": TOKEN, "SMPLDOC_POLL_SECONDS": "1",
                    "SMPLDOC_PORT": str(port), "SMPLDOC_METRICS": "on"}

    def _args(self):
        out = ["--network", "host", *HARDENING, "-v", f"{self.volume}:/data"]
        for k, v in self.env.items():
            out += ["-e", f"{k}={v}"]
        return out

    def once(self, *command):
        """A one-off command in a fresh container on the same data, as the docs show for set-up."""
        return docker("run", "--rm", *self._args(), self.image, *command)

    def exec(self, *command):
        return docker("exec", self.name, "python", "-m", "smpldoc", *command)

    def start(self):
        docker("run", "-d", "--init", "--name", self.name, *self._args(), self.image)
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                if get(f"{self.url}/healthz").status == 200:
                    return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(0.5)
        raise SmokeError("the container did not answer /healthz within 60 seconds\n" + self.logs())

    def stop(self):
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, check=False)

    def logs(self):
        done = subprocess.run(["docker", "logs", self.name], capture_output=True, text=True, check=False)
        return done.stdout + done.stderr

    def remove(self):
        self.stop()
        subprocess.run(["docker", "volume", "rm", "-f", self.volume], capture_output=True, check=False)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"


def docker(*args):
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SmokeError(f"docker {args[0]} {' '.join(args[-3:])} failed ({done.returncode}): {done.stderr.strip()[-400:]}")
    return done.stdout


def get(url, headers=None, opener=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        return (opener or urllib.request.build_opener()).open(req, timeout=10)
    except urllib.error.HTTPError as exc:
        return exc


class Browser:
    """Keeps cookies, does not follow redirects, so each answer can be checked."""

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    def __init__(self, base):
        self.base, self.jar = base, http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), self.NoRedirect)

    def get(self, path):
        r = get(self.base + path, opener=self.opener)
        return r, r.read().decode("utf-8", "replace")

    def post(self, path, form):
        req = urllib.request.Request(self.base + path, data=urllib.parse.urlencode(form).encode(), method="POST",
                                     headers={"Origin": self.base})
        try:
            r = self.opener.open(req, timeout=10)
        except urllib.error.HTTPError as exc:
            r = exc
        return r, r.read().decode("utf-8", "replace")


def csrf(page):
    found = re.search(r'name="csrf" value="([^"]+)"', page)
    if not found:
        raise SmokeError("no form token on the page")
    return found.group(1)


def wait_for(what, test, seconds=60):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = test()
        if value:
            return value
        time.sleep(0.5)
    raise SmokeError(f"timed out waiting for {what}")


def lifecycle(box):
    print("lifecycle")
    box.once("add-company", "acme", "Acme")
    box.once("rule-add", "acme", "hold-urgent", "hold", "subject=(?i)urgent")
    box.start()
    health = json.loads(get(f"{box.url}/health").read())
    check(health.get("status") == "pass", f"/health says pass (got {health.get('status')!r})")
    wait_for("the sample document to go the whole way", lambda: json.loads(get(f"{box.url}/health").read())["answer"]["state"] == "working")
    check(True, "/health answers working: the container read its own sample document")
    said = docker("exec", box.name, "sh", "-c", "printf 'name: a\\nwhen: {type: bill}\\nsteps:\\n  - uses: job/close\\n' > /tmp/a.yaml; "
                  "python -m smpldoc workflow-add acme /tmp/a.yaml && python -m smpldoc workflow-try acme a; python -m smpldoc workflow-delete acme a")
    check("Works" in said, f"a workflow file is read, and its dry run on a sample works ({said.strip()[-80:]!r})")
    check(docker("exec", box.name, "id", "-u").strip() == "10001", "it runs as user 10001, not root")
    status = json.loads(box.exec("status"))
    check(TOKEN not in json.dumps(status), "`status` never prints the relay token")
    metrics = get(f"{box.url}/metrics").read().decode()
    check("smpldoc_feature_info" in metrics, "/metrics lists the feature versions")


def engine(box, relay):
    print("engine")
    relay.deliver(mail("Invoice 42", "Invoice: 42\nTotal: 9.50\n"), "billing@vendor.test", "acme@in.test", "pass")
    relay.deliver(mail("URGENT invoice 43", "Invoice: 43\nTotal: 12.00\n"), "billing@vendor.test", "acme@in.test", "pass")

    def both_done():
        lines = [line for line in box.exec("jobs", "acme").splitlines() if line.strip()]
        return lines if len(lines) == 2 and not any(s in line for line in lines for s in ("received", "reading")) else None

    lines = wait_for("both jobs to be read", both_done)
    by_subject = {("URGENT" in line): line for line in lines}
    check(" ready " in by_subject[False], "plain mail is read and ready")
    check(" held " in by_subject[True], "the hold rule matched the urgent mail and held it")
    job_id = by_subject[False].split()[0]
    detail = box.exec("job", "acme", job_id)
    check("42" in detail, "the value in the attachment was read into the job")
    check(not relay.queue and not relay.inflight, "every message was acknowledged at the relay")
    return job_id


def ui(box):
    print("ui")
    b = Browser(box.url)
    r, page = b.get("/")
    check(r.status == 401 and 'action="/sign-in"' in page, f"signed out, the portal shows only the sign-in page ({r.status})")
    check(r.headers.get("X-Frame-Options") == "DENY" and "Content-Security-Policy" in r.headers,
          "the portal sends its security headers")
    refused = get(f"{box.url}/", headers={"Host": "attacker.example"})
    check(refused.status >= 400, f"a request for another host is refused ({refused.status})")
    code = wait_for("a setup code", lambda: re.search(r"\b[A-Z0-9]{4}(?:-[A-Z0-9]{4}){5}\b", box.exec("setup")))
    r, page = b.get("/setup")
    check(r.status == 200, "the first-time setup page opens")
    r, page = b.post("/setup", {"csrf": csrf(page), "code": code.group(0), "name": "Smoke", "email": "admin@example.com",
                                "password": PASSWORD, "confirm": PASSWORD})
    check(r.status in (302, 303), f"the first admin is created ({r.status})")
    forged = urllib.request.Request(f"{box.url}/collect", data=b"csrf=x", method="POST",
                                    headers={"Origin": "https://attacker.example",
                                             "Content-Type": "application/x-www-form-urlencoded"})
    try:
        status = b.opener.open(forged, timeout=10).status
    except urllib.error.HTTPError as exc:
        status = exc.code
    check(status == 403, f"a signed-in form sent from another site is refused ({status})")
    r, page = b.get("/")
    check(r.status == 200 and "Invoice 42" in page and "URGENT invoice 43" in page, "the admin sees both jobs")
    check(SECRET_TEXT not in page, "the job list shows no mail body text")
    r, _ = b.get("/static/icon.svg")
    check(r.status == 200, "the portal serves its own icon")
    check(get(f"{box.url}/setup").status == 404, "setup is closed once an admin exists")


def restart(box):
    print("restart")
    box.stop()
    box.start()
    lines = [line for line in box.exec("jobs", "acme").splitlines() if line.strip()]
    check(len(lines) == 2, "both jobs are still there after a restart on the same volume")
    check(json.loads(get(f"{box.url}/health").read()).get("status") == "pass", "/health passes after the restart")


def tar(volume, image, *args, stdin=None):
    """`tar` in the image itself, as docs/RECOVERY.md shows: it runs as the container's user, so the files it
    writes keep the owner the app needs, and its archive goes to stdout so no folder needs special rights."""
    done = subprocess.run(["docker", "run", "--rm", "-i", *HARDENING, "--user", "10001:10001", "-v", f"{volume}:/data",
                           "--entrypoint", "tar", image, *args], input=stdin, capture_output=True, check=False)
    if done.returncode != 0:
        raise SmokeError(f"tar {args[0]} failed ({done.returncode}): {done.stderr.decode(errors='replace')[-400:]}")
    return done.stdout


def move(box):
    """docs/RECOVERY.md, "Move to another machine": stop, copy the data folder out, into a new empty volume,
    `restore`, start. Everything comes across: jobs, the journal and the portal admin."""
    print("move")
    box.stop()
    archive = tar(box.volume, box.image, "czf", "-", "-C", "/data", ".")
    check(len(archive) > 1000, f"the data folder streams out as one archive ({len(archive)} bytes)")
    old_volume = box.volume
    box.volume = old_volume + "-moved"
    try:
        tar(box.volume, box.image, "xzf", "-", "-C", "/data", stdin=archive)
        check("restored" in box.once("restore"), "`restore` rebuilds the database on the new volume")
        check("journal ok" in box.once("journal-verify"), "the journal's hash chain is whole after the move")
        box.start()
        lines = [line for line in box.exec("jobs", "acme").splitlines() if line.strip()]
        check(len(lines) == 2, "both jobs are there on the new volume")
        check(get(f"{box.url}/setup").status == 404, "the portal admin came across (setup stays closed)")
    finally:
        box.stop()
        subprocess.run(["docker", "volume", "rm", "-f", box.volume], capture_output=True, check=False)
        box.volume = old_volume


def bucket(box):
    """docs/RECOVERY.md, "Between folder storage and a bucket": `storage-copy --to s3` into a stand-in for
    Cloudflare R2 (region auto), then a new container on an empty volume runs from the bucket alone."""
    print("bucket")
    r2 = FakeS3(bucket="store", region="auto")
    saved_env, saved_volume = dict(box.env), box.volume
    box.env.update({"SMPLDOC_STORAGE_BUCKET": "store", "SMPLDOC_STORAGE_REGION": "auto", "SMPLDOC_STORAGE_ENDPOINT": r2.url,
                    "AWS_ACCESS_KEY_ID": ACCESS, "AWS_SECRET_ACCESS_KEY": SECRET})
    try:
        box.stop()
        copied = box.once("storage-copy", "--to", "s3")
        check("copied" in copied and "from folder to s3" in copied, "`storage-copy --to s3` copies the folder into the bucket")
        check(any(k.startswith("smpldoc/blob/") for k in r2.objects), "the documents are in the bucket, in its own layout")
        box.env["SMPLDOC_STORAGE"] = "s3"
        box.volume = saved_volume + "-bucket"
        check("restored" in box.once("restore"), "a new container on an empty volume restores from the bucket")
        box.start()
        lines = [line for line in box.exec("jobs", "acme").splitlines() if line.strip()]
        check(len(lines) == 2, "both jobs are there, read from the bucket")
        check(re.search(r"\b[A-Z0-9]{4}(?:-[A-Z0-9]{4}){5}\b", box.exec("setup")),
              "sign-ins stay on the old volume: `setup` gives a code for a new first admin")
    finally:
        box.stop()
        subprocess.run(["docker", "volume", "rm", "-f", box.volume], capture_output=True, check=False)
        box.env, box.volume = saved_env, saved_volume
        r2.close()


def main(argv):
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    relay = FakeRelay(token=TOKEN)
    box = Container(argv[0], relay.url, free_port())
    try:
        lifecycle(box)
        engine(box, relay)
        ui(box)
        restart(box)
        move(box)
        bucket(box)
        print("logs")
        logs = box.logs()
        check(TOKEN not in logs, "the relay token is never logged")
        check(SECRET_TEXT not in logs and "Invoice: 42" not in logs, "no mail text is logged")
    except SmokeError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        print(box.logs()[-4000:], file=sys.stderr)
        return 1
    finally:
        box.remove()
        relay.close()
    print("image smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
