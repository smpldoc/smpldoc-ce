"""The canary's record and its watch (docs/UPGRADES.md, "After the switch").

`record_start` notes in <data dir>/upgrade.json which version runs on this data folder, which ran before
it and since when. It is a local file, not a journal event, so older versions are not affected by it and
a rollback stays safe. `Watch` runs after each collection: every few minutes it asks for the verdict
(smpldoc/domain/canary.py) and writes a log line when a rollback is recommended (SD-UPG-101, again each
hour for a week) or when the window passed. The lines feed /health and the portal's status line.
"""
import json
import os
from datetime import datetime, timedelta, timezone

from smpldoc.domain.canary import Switch, Verdict, judge

FILE = "upgrade.json"
UNRECORDED = "an earlier version"  # one that did not record itself (0.1.2 and older)
CHECK_EVERY = timedelta(minutes=5)
REMIND_EVERY = timedelta(hours=1)
REMIND_FOR = timedelta(days=7)


def read_switch(data_dir):
    try:
        with open(os.path.join(data_dir, FILE), encoding="utf-8") as f:
            d = json.load(f)
        switch = Switch(version=str(d["version"]), previous=d["previous"], since=str(d["since"]))
        datetime.fromisoformat(switch.since)
        return switch
    except (OSError, ValueError, KeyError, TypeError):
        return None


def record_start(data_dir, version, has_jobs, now=None):
    """(switch, changed). Called once as the container starts, before any job is collected."""
    now = now or datetime.now(timezone.utc)
    known = read_switch(data_dir)
    if known is not None and known.version == version:
        return known, False
    previous = known.version if known else (UNRECORDED if has_jobs else None)
    switch = Switch(version=version, previous=previous, since=now.isoformat(timespec="milliseconds"))
    path = os.path.join(data_dir, FILE)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": switch.version, "previous": switch.previous, "since": switch.since}, f)
    os.replace(tmp, path)
    return switch, True


def job_states(store):
    return [(j.created_at, j.status) for c in store.list_companies() for j in store.list_jobs(c.id)]


def assess(data_dir, store, now=None):
    return judge(read_switch(data_dir), job_states(store), now or datetime.now(timezone.utc))


def describe(switch, verdict):
    """The upgrade block of `status` and `report`: versions, counts and states only."""
    if switch is None or verdict.state == "none":
        return {"canary": "none", "to": switch.version if switch else None, "next": verdict.next}
    return {"from": switch.previous, "to": switch.version, "since": switch.since, "canary": verdict.state,
            "jobs_since": verdict.jobs, "bad_since": verdict.bad,
            "jobs_before": verdict.baseline_jobs, "failed_before": verdict.baseline_bad,
            "reason": verdict.reason, "next": verdict.next}


class Watch:
    def __init__(self, verdict, log, clock=lambda: datetime.now(timezone.utc), switched=None):
        """verdict: () -> Verdict. switched: when the running version started on this data folder."""
        self.verdict, self.log, self.clock, self.switched = verdict, log, clock, switched
        self._checked = self._warned = None
        self._passed = False

    def tick(self):
        now = self.clock()
        if self.switched is None or now - self.switched > REMIND_FOR:
            return
        if self._checked is not None and now - self._checked < CHECK_EVERY:
            return
        self._checked = now
        try:
            v = self.verdict()
        except Exception:  # noqa: BLE001 - the watch must never stop the engine; the next check tries again
            return
        counts = {"jobs_since": v.jobs, "bad_since": v.bad, "jobs_before": v.baseline_jobs, "failed_before": v.baseline_bad}
        if v.state == "rollback" and (self._warned is None or now - self._warned >= REMIND_EVERY):
            self._warned = now
            self.log({"lane": "lifecycle", "component": "lifecycle.upgrade", "event": "canary_rollback", "level": "warn",
                      "code": "SD-UPG-101", **counts})
        elif v.state == "passed" and not self._passed:
            self._passed = True
            self.log({"lane": "lifecycle", "component": "lifecycle.upgrade", "event": "canary_passed", **counts})


__all__ = ["FILE", "Verdict", "Watch", "assess", "describe", "job_states", "read_switch", "record_start"]
