"""The canary (docs/UPGRADES.md, "After the switch"): are the first jobs after a version switch going as
well as the jobs before it? Pure: it gets the switch, (created_at, status) for jobs, and the time.

A job is bad when it failed, or when it is still waiting to be read STALLED_MINUTES after it arrived.
The window is the first WINDOW_JOBS jobs after the switch, or WINDOW_HOURS, whichever ends first; the
baseline is the BASELINE_JOBS jobs before it. A rollback is recommended as soon as at least MIN_BAD jobs
in the window are bad and their share is both double the baseline's and 10 points above it.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

WINDOW_JOBS = 20
WINDOW_HOURS = 24
BASELINE_JOBS = 100
STALLED_MINUTES = 30
MIN_BAD = 3
IN_PROGRESS = frozenset({"received", "extracting"})

ROLL_BACK = ("Roll back: put the value of SMPLDOC_IMAGE_PREVIOUS back on the image line of compose.yaml and run "
             "docker compose up -d (UPGRADES.md, Roll back). Then run report and attach it to a bug report.")
NEXT = {
    "none": "Nothing to watch: no upgrade has been recorded on this data folder.",
    "watching": f"Watching the first {WINDOW_JOBS} jobs, or {WINDOW_HOURS} hours, after the switch. Nothing to do.",
    "passed": "The first jobs after the switch went as well as the jobs before it. Nothing to do.",
    "rollback": ROLL_BACK,
}


@dataclass(frozen=True)
class Switch:
    version: str
    previous: str | None  # None: a first install, nothing to compare with
    since: str  # ISO time the version first started on this data folder


@dataclass(frozen=True)
class Verdict:
    state: str  # none | watching | passed | rollback
    jobs: int = 0
    bad: int = 0
    baseline_jobs: int = 0
    baseline_bad: int = 0
    reason: str = ""

    @property
    def next(self):
        return NEXT[self.state]


def _time(text):
    return datetime.fromisoformat(text)


def judge(switch, jobs, now):
    if switch is None or switch.previous is None:
        return Verdict("none")
    since = _time(switch.since)
    ordered = sorted((_time(created), status) for created, status in jobs)
    baseline = [s for t, s in ordered if t < since][-BASELINE_JOBS:]
    window = [(t, s) for t, s in ordered if t >= since][:WINDOW_JOBS]
    stalled = now - timedelta(minutes=STALLED_MINUTES)
    bad = sum(1 for t, s in window if s == "failed" or (s in IN_PROGRESS and t < stalled))
    settled = sum(1 for t, s in window if s not in IN_PROGRESS or t < stalled)
    base_bad = sum(1 for s in baseline if s == "failed")
    share = bad / len(window) if window else 0.0
    base_share = base_bad / len(baseline) if baseline else 0.0
    reason = (f"{bad} of {len(window)} jobs since the switch failed or stalled; "
              f"before it, {base_bad} of {len(baseline)} failed")
    if bad >= MIN_BAD and share > 2 * base_share and share > base_share + 0.10:
        state = "rollback"
    elif settled >= WINDOW_JOBS or now >= since + timedelta(hours=WINDOW_HOURS):
        state = "passed"
    else:
        state = "watching"
    return Verdict(state, len(window), bad, len(baseline), base_bad, reason)
