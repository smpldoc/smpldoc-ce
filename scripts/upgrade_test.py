"""The upgrade test (docs/UPGRADES.md): data written by each of the last releases is upgraded to this
checkout, used, and rolled back again. It fails if anything an older version wrote reads differently.

For each release it unpacks the tag's code (git archive), then, with a fake relay and a fake SMTP
server on loopback:

1. the release makes a data folder: two companies, rules, a forward target, and jobs that end ready,
   held, closed and forwarded;
2. this checkout runs `preflight` and `journal-verify` on it, reads every job, collects one more
   message, and must leave every old job as it was;
3. the release starts again on the same folder (a rollback): `journal-verify`, one more message, and
   every old job must read exactly as before the upgrade;
4. this checkout's `preflight` passes once more (upgrading again after a rollback).

Nothing leaves the machine. Usage:

    python scripts/upgrade_test.py              # the last three release tags
    python scripts/upgrade_test.py --tags 2
    python scripts/upgrade_test.py --release NAME=DIR   # a release already unpacked in DIR

Exit 0 when every release passes, 1 when one fails, 2 for bad usage or no releases.
"""
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.fake_relay import FakeRelay  # noqa: E402
from tests.fake_smtp import FakeSmtp  # noqa: E402

RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
COMPANIES = ("acme", "beta")
TOKEN = "upgrade-test-token"  # noqa: S105  the stand-in relay's token, on loopback only
CLI_SECONDS = 60
SETTLED_CYCLES = 2  # cycles to see after the relay is empty and every forward is sent


class UpgradeTestError(Exception):
    pass


@dataclass
class Result:
    code: int
    out: str
    err: str


@dataclass
class Report:
    release: str
    passed: list = field(default_factory=list)
    failures: list = field(default_factory=list)

    def check(self, ok, step, why=""):
        if ok:
            self.passed.append(step)
        else:
            self.failures.append(f"{step}: {why}" if why else step)
        return ok


def pick_releases(tags, count):
    """The newest `count` release tags (vMAJOR.MINOR.PATCH), oldest first."""
    found = sorted((tuple(int(n) for n in m.groups()), t) for t in tags if (m := RELEASE_TAG.match(t)))
    if not found:
        raise UpgradeTestError("no release tags (vMAJOR.MINOR.PATCH) found: fetch them with the checkout")
    return [t for _, t in found[-count:]]


def statuses(jobs_text):
    """`jobs COMPANY` output, any version: each line starts with the job id and its status."""
    out = {}
    for line in jobs_text.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            out[parts[0]] = parts[1]
    return out


def differences(before, after):
    """Every entry of `before` must read the same in `after`. New entries in `after` are fine."""
    found = []
    for key, old in before.items():
        if key not in after:
            found.append(f"{key}: missing after")
        elif after[key] != old:
            gone = [line for line in old.splitlines() if line not in after[key].splitlines()]
            new = [line for line in after[key].splitlines() if line not in old.splitlines()]
            found.append(f"{key}: changed; before {gone[:3]} after {new[:3]}")
    return found


def summary(reports):
    lines = ["## Upgrade test", "", "| Release | Result | Steps passed | Failures |", "|---|---|---|---|"]
    for r in reports:
        result = "pass" if not r.failures else "**fail**"
        fails = "<br>".join(f.replace("|", "\\|") for f in r.failures) or "none"
        lines.append(f"| {r.release} | {result} | {len(r.passed)} | {fails} |")
    return "\n".join(lines) + "\n"


def mail(subject, to, body="Hello", attachment=None, sender="sender@example.test"):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, subject
    m["Date"], m["Message-ID"] = formatdate(usegmt=True), make_msgid(domain="example.test")
    m.set_content(body)
    if attachment:
        name, text = attachment
        m.add_attachment(text.encode(), maintype="text", subtype="plain", filename=name)
    return m.as_bytes()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Release:
    """One version's code, run as `python -m smpldoc` from its own folder, with only the settings given."""

    def __init__(self, name, src, settings):
        self.name, self.src, self.settings = name, Path(src), settings

    def env(self, data):
        base = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TMPDIR") if k in os.environ}
        return {**base, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "SMPLDOC_DATA_DIR": str(data), **self.settings}

    def cli(self, data, *args):
        done = subprocess.run([sys.executable, "-B", "-m", "smpldoc", *args], cwd=self.src, env=self.env(data),
                              capture_output=True, text=True, timeout=CLI_SECONDS, check=False)
        return Result(done.returncode, done.stdout, done.stderr)

    def serve(self, data, relay, smtp, sent, seconds=120):
        """Run until the relay is empty, `sent` forwards have gone out and a few cycles have passed."""
        proc = subprocess.Popen([sys.executable, "-B", "-m", "smpldoc", "run"], cwd=self.src, env=self.env(data),
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        lines = []
        reader = threading.Thread(target=lambda: lines.extend(proc.stderr), daemon=True)
        reader.start()
        deadline, settled_at = time.monotonic() + seconds, None
        try:
            while time.monotonic() < deadline and proc.poll() is None:
                cycles = sum(1 for line in list(lines) if '"cycle"' in line)
                drained = not relay.queue and not relay.inflight and len(smtp.messages) >= sent
                if drained and settled_at is None:
                    settled_at = cycles
                if settled_at is not None and cycles >= settled_at + SETTLED_CYCLES:
                    break
                time.sleep(0.2)
            else:
                proc.poll()
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
            try:
                code = proc.wait(30)
            except subprocess.TimeoutExpired:
                proc.kill()
                code = proc.wait()
            reader.join(5)
            proc.stderr.close()
        events = []
        for line in lines:
            try:
                events.append(json.loads(line))
            except ValueError:
                events.append({"event": "unparsed", "text": line.strip()[:200]})
        ok = settled_at is not None and code == 0
        return ok, code, events


def snapshot(release, data):
    """What `jobs`, `job`, `rules` and `targets` print, keyed so that two snapshots can be compared."""
    shot, ids = {}, {}
    for company in COMPANIES:
        jobs = release.cli(data, "jobs", company)
        if jobs.code != 0:
            raise UpgradeTestError(f"{release.name}: jobs {company} exited {jobs.code}: {jobs.err.strip()[:300]}")
        ids[company] = statuses(jobs.out)
        for job_id in ids[company]:
            shot[f"{company} {job_id}"] = release.cli(data, "job", company, job_id).out
        for listing in ("rules", "targets"):
            shot[f"{listing} {company}"] = release.cli(data, listing, company).out
    return shot, ids


def flat(ids):
    return {f"{c} {j}": s for c, jobs in ids.items() for j, s in jobs.items()}


def problems(events):
    return sorted({e.get("event") for e in events if e.get("event") in ("cycle_error", "relay_error", "crash", "unparsed")
                   or e.get("level") == "error"})


def check_release(name, old_src, new_src, work, after_upgrade=None):
    """Make data with the release at `old_src`, upgrade it to `new_src`, roll it back. One Report."""
    report = Report(name)
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    data = work / "data"
    relay, smtp = FakeRelay(token=TOKEN), FakeSmtp()
    try:
        settings = {"SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": TOKEN, "SMPLDOC_POLL_SECONDS": "1",
                    "SMPLDOC_PORT": str(free_port()), "SMPLDOC_SMTP_HOST": "127.0.0.1",
                    "SMPLDOC_SMTP_PORT": str(smtp.port), "SMPLDOC_SMTP_SECURITY": "none",
                    "SMPLDOC_MAIL_FROM": "smpldoc@example.test", "SMPLDOC_READER": "off"}
        old, new = Release("old", old_src, settings), Release("new", new_src, settings)
        _run(report, old, new, data, relay, smtp, after_upgrade)
    except (UpgradeTestError, subprocess.TimeoutExpired, OSError) as exc:
        report.failures.append(f"stopped: {exc}")
    finally:
        relay.close()
        smtp.close()
    return report


def _run(report, old, new, data, relay, smtp, after_upgrade):
    def must(result, step):
        report.check(result.code == 0, step, f"exit {result.code}: {(result.err or result.out).strip()[-300:]}")
        return result.code == 0

    # 1. The release makes its data.
    setup = [("add-company", "acme", "Acme"), ("add-company", "beta", "Beta"),
             ("target-add", "acme", "accounts", "accounts@example.test"),
             ("rule-add", "acme", "Invoices", "forward:accounts", "subject=invoice"),
             ("rule-add", "acme", "Digests", "close", "subject=digest"),
             ("rule-add", "beta", "Urgent", "hold", "subject=urgent")]
    for args in setup:
        if not must(old.cli(data, *args), f"old {' '.join(args[:3])}"):
            raise UpgradeTestError("the release could not set up its data")
    relay.deliver(mail("Invoice 1001", "acme@in.test", attachment=("notes.txt", "Ref: A1\nTotal: 10.00\n")),
                  "sender@example.test", "acme@in.test", "pass")
    relay.deliver(mail("Weekly digest", "acme@in.test"), "news@example.test", "acme@in.test", "pass")
    relay.deliver(mail("Hello there", "acme@in.test", attachment=("order.txt", "Order: 77\n")),
                  "sender@example.test", "acme@in.test", "pass")
    relay.deliver(mail("Not trusted", "acme@in.test"), "spoof@example.test", "acme@in.test", "fail")
    relay.deliver(mail("urgent order", "beta@in.test"), "sender@example.test", "beta@in.test", "pass")
    relay.deliver(mail("Quote 7", "beta@in.test", attachment=("quote.txt", "Quote: 7\n")),
                  "sender@example.test", "beta@in.test", "pass")
    ok, code, events = old.serve(data, relay, smtp, sent=1)
    if not report.check(ok and not problems(events), "old run made data",
                        f"exit {code}, settled {ok}, problems {problems(events)}"):
        raise UpgradeTestError("the release could not make its data")
    before, before_ids = snapshot(old, data)
    seen = sorted(set(flat(before_ids).values()))
    report.check({"done", "closed", "ready", "held"} <= set(seen), "made data in every end state", f"statuses {seen}")
    report.passed.append(f"made data: {len(flat(before_ids))} jobs ({', '.join(seen)})")

    # 2. Upgrade: this checkout reads it, checks it, and uses it.
    pre = new.cli(data, "preflight")
    try:
        verdict = json.loads(pre.out).get("result")
    except ValueError:
        verdict = None
    report.check(pre.code == 0 and verdict in ("pass", "warn"), "new preflight passes",
                 f"exit {pre.code}, result {verdict}: {(pre.out or pre.err).strip()[-400:]}")
    must(new.cli(data, "journal-verify"), "new journal-verify")
    upgraded, upgraded_ids = snapshot(new, data)
    report.check(flat(upgraded_ids) == flat(before_ids), "new version reads every old job with its status",
                 f"before {flat(before_ids)} after {flat(upgraded_ids)}")
    if after_upgrade:
        after_upgrade(new, data)
    relay.deliver(mail("Invoice 2002", "acme@in.test", attachment=("notes.txt", "Ref: B2\n")),
                  "sender@example.test", "acme@in.test", "pass")
    ok, code, events = new.serve(data, relay, smtp, sent=2)
    report.check(ok and not problems(events), "new run collects and forwards",
                 f"exit {code}, settled {ok}, problems {problems(events)}")
    used, used_ids = snapshot(new, data)
    changed = differences(upgraded, used)
    report.check(not changed, "new version kept old jobs", "; ".join(changed))
    made_by_new = {k: s for k, s in flat(used_ids).items() if k not in flat(before_ids)}
    report.check(list(made_by_new.values()) == ["done"], "new version forwarded the new invoice", f"new jobs {made_by_new}")

    # 3. Roll back to the release on the same folder.
    must(old.cli(data, "journal-verify"), "rolled back: old journal-verify")
    relay.deliver(mail("Quote 8", "beta@in.test", attachment=("quote.txt", "Quote: 8\n")),
                  "sender@example.test", "beta@in.test", "pass")
    ok, code, events = old.serve(data, relay, smtp, sent=2)
    report.check(ok and not problems(events), "rolled back: old run collects",
                 f"exit {code}, settled {ok}, problems {problems(events)}")
    after, after_ids = snapshot(old, data)
    changed = differences(before, after)
    report.check(not changed, "rolled back: old jobs read exactly as before the upgrade", "; ".join(changed))
    report.check(all(flat(after_ids).get(k) == s for k, s in made_by_new.items()),
                 "rolled back: the job the new version made is there", f"{made_by_new} vs {flat(after_ids)}")
    newest = {k: s for k, s in flat(after_ids).items() if k not in flat(used_ids)}
    report.check(list(newest.values()) == ["ready"], "rolled back: the release handles new mail", f"new jobs {newest}")

    # 4. Upgrade again.
    pre = new.cli(data, "preflight")
    report.check(pre.code == 0, "upgraded again: new preflight passes", (pre.out or pre.err).strip()[-400:])


def unpack(tag, into):
    """The tag's files, from git, into a new folder."""
    into.mkdir(parents=True)
    archive = into.with_suffix(".tar")
    with open(archive, "wb") as f:
        subprocess.run(["git", "archive", "--format=tar", tag], cwd=ROOT, stdout=f, check=True)
    with tarfile.open(archive) as t:
        t.extractall(into, filter="data")
    archive.unlink()
    return into


def main(argv):
    count, named = 3, []
    args = list(argv)
    while args:
        a = args.pop(0)
        if a == "--tags" and args and args[0].isdigit():
            count = int(args.pop(0))
        elif a == "--release" and args and "=" in args[0]:
            named.append(tuple(args.pop(0).split("=", 1)))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    with tempfile.TemporaryDirectory(prefix="smpldoc-upgrade-") as tmp:
        try:
            if not named:
                tags = subprocess.run(["git", "tag", "--list", "v*"], cwd=ROOT, capture_output=True, text=True,
                                      check=True).stdout.split()
                named = [(t, unpack(t, Path(tmp, t))) for t in pick_releases(tags, count)]
        except (UpgradeTestError, subprocess.CalledProcessError) as exc:
            print(f"upgrade test: {exc}", file=sys.stderr)
            return 2
        reports = []
        for name, src in named:
            print(f"upgrade test: {name} -> this checkout", flush=True)
            report = check_release(name, src, ROOT, Path(tmp, "work-" + name))
            for step in report.passed:
                print(f"  ok   {step}")
            for failure in report.failures:
                print(f"  FAIL {failure}")
            reports.append(report)
    text = summary(reports)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    return 1 if any(r.failures for r in reports) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
