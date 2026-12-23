"""Health per part (docs/OPERATIONS.md, "Health per part").

Every part of the container reports its own state, so "forwarding is down" never looks like "smpldoc is
down". The state comes from the log lines the parts already write (smpldoc/logs.py): an error, or a
warning that means the part is not working now, marks its part; a later line of the same part that
went well clears it. Storage and the engine loop are critical: when they fail the part is "down" and
/health answers 503. Any other part is "degraded" and the rest keep working.

/health holds part names, states, codes and times only, never a job, a company or an error message.
"""
import threading
import time
from datetime import datetime, timezone

from smpldoc.domain.codes import CODES
from smpldoc.http_server import Route

PARTS = {  # part: (critical, what people call it)
    "engine.mail_in": (False, "Collecting mail"),
    "engine.runner": (True, "The engine"),
    "engine.extract": (False, "Reading documents"),
    "engine.storage": (True, "Storage"),
    "engine.rules": (False, "Routing rules"),
    "engine.deliver": (False, "Forwarding"),
    "engine.send": (False, "Webhooks"),
    "engine.plugins": (False, "Plugins"),
    "engine.flow": (False, "Jobs moving"),
    "ui.portal": (False, "The portal"),
    "lifecycle.upgrade": (False, "The last upgrade"),
}
# Which part a log line's component belongs to.
PART_OF = {"engine.mail_in": "engine.mail_in", "engine.runner": "engine.runner", "engine.extract": "engine.extract",
           "engine.storage": "engine.storage", "engine.bundle": "engine.storage", "engine.finish": "engine.storage", "engine.rules": "engine.rules",
           "engine.deliver": "engine.deliver", "engine.send": "engine.send", "engine.plugins": "engine.plugins", "engine.flow": "engine.flow", "ui.portal": "ui.portal", "ui.auth": "ui.portal", "ui.jobs": "ui.portal",
           "ui.people": "ui.portal", "lifecycle.upgrade": "lifecycle.upgrade"}
# Warnings that mean a part is not working now. Others are a retry in progress, or expected (a wrong password).
BROKEN_WARNINGS = frozenset({"SD-MAIL-101", "SD-SEND-104", "SD-UPG-101", "SD-RUN-105"})
CLEARS_AFTER = 3600  # seconds: a problem with nothing after it stops counting after an hour (it stays as last_problem)
TO_CHECK = {"ok": "pass", "unknown": "pass", "off": "pass", "degraded": "warn", "down": "fail"}


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Health:
    def __init__(self, clock=time.monotonic, wall=time.time, version="", off=()):
        self.clock, self.wall, self.version = clock, wall, version
        self._lock = threading.Lock()
        self._off = frozenset(off)
        self._seen = dict.fromkeys(PARTS, False)
        self._problem = dict.fromkeys(PARTS)  # part -> (code, wall time, clock time) of the last problem
        self._cleared = dict.fromkeys(PARTS, True)
        self._live = {}  # part -> a function that says what is wrong with it now

    def watch(self, part, problem, only=True):
        """Ask the part itself what is wrong now, instead of reading it from the last line it wrote: a part made of many
        pieces works only when all of them do. problem() -> (code, wall time) or None. only=False: ask as well as read."""
        self._live[part] = (problem, only)

    def observe(self, fields):
        """Called by the log for every line, written or not."""
        part = PART_OF.get(fields.get("component"))
        if part is None or part in self._off:
            return
        level, code = fields.get("level", "info"), fields.get("code")
        with self._lock:
            if level == "error" or code in BROKEN_WARNINGS:
                self._seen[part], self._cleared[part] = True, False
                self._problem[part] = (code, self.wall(), self.clock())
            elif level in ("info", "debug"):
                parts = [part, "engine.mail_in"] if fields.get("event") == "cycle" else [part]  # a cycle collected mail
                for p in parts:
                    self._seen[p], self._cleared[p] = True, True

    def snapshot(self):
        now, out = self.clock(), {}
        live = {part: (ask(), only) for part, (ask, only) in list(self._live.items())}
        with self._lock:
            for part, (critical, label) in PARTS.items():
                problem = self._problem[part]
                active = problem is not None and not self._cleared[part] and now - problem[2] < CLEARS_AFTER
                if part in live:
                    said, only = live[part]
                    if said or only:
                        active, problem = said is not None, said or problem
                if part in self._off:
                    status = "off"
                elif active:
                    status = "down" if critical else "degraded"
                else:
                    status = "ok" if self._seen[part] else "unknown"
                out[part] = {"status": status, "label": label, "code": problem[0] if active else None,
                             "since": _iso(problem[1]) if active else None,
                             "last_problem": {"code": problem[0], "time": _iso(problem[1])} if problem else None}
        return out

    def overall(self, snapshot=None):
        states = {p["status"] for p in (snapshot or self.snapshot()).values()}
        return "fail" if "down" in states else "warn" if "degraded" in states else "pass"

    def problems(self):
        """[(label, code, what happened)] for each part not working now, for people (the portal)."""
        return [(p["label"], p["code"], CODES.get(p["code"], ("", "Not working.", ""))[1])
                for p in self.snapshot().values() if p["status"] in ("degraded", "down")]

    def report(self):
        """What the opt-in report to the relay holds (smpldoc/relay_health.py): each part's state and code. No
        label, no time, no message: the relay has its own words for each part."""
        return {"version": self.version,
                "parts": {part: {"status": p["status"], "code": p["code"]} for part, p in self.snapshot().items()}}

    def page(self):
        snap = self.snapshot()
        checks = {}
        for part, p in snap.items():
            check = {"status": TO_CHECK[p["status"]], "componentType": "component", "observedValue": p["status"]}
            if p["code"]:
                check.update(output=p["code"], time=p["since"])
            checks[part] = [check]
        overall = self.overall(snap)
        return (503 if overall == "fail" else 200), {"status": overall, "version": self.version, "checks": checks}


def health_route(health: Health) -> Route:
    """Public like /healthz: part names, states and codes only. The shape follows the IETF health check draft."""
    return Route("/health", lambda _: health.page(), public=True)
