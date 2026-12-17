"""How busy a container is, from the step history it already keeps (docs/OPERATIONS.md).

Each step event marks the end of a step, so the time between a job's events is the time the runner spent
on it. From that: how many jobs arrive (per day, in the busiest hour), how long each step and the whole
job take, how many jobs one runner can take in and finish in an hour with the current settings, and which
of three answers fits:

  a  one container, as it is: the busiest hour used less than half of what it can do
  b  take more per pull (SMPLDOC_BATCH): taking mail in is the limit
  c  plan for parallel work: finishing jobs is the limit, the step times say which step

Only counts and times are read and returned, never what a job holds.
"""
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Optional

STEPS = ("extract", "bundle", "rules", "finish")
SEND_IN_RUN = 300  # a webhook call within this many seconds of finishing ran in the same pass: it is work
BUSY = 0.5  # above half of capacity in the busiest hour, act before a burst makes a backlog
MAX_BATCH = 100


@dataclass(frozen=True)
class StepTime:
    step: str
    count: int
    p50: float
    p95: float


@dataclass(frozen=True)
class LoadReport:
    days: int
    jobs: int
    per_day: float
    busiest_hour: int  # most jobs that arrived in one clock hour (UTC)
    busiest_day: int
    unfinished: int  # arrived but never finished (failed, or still running)
    sends: int  # webhook calls
    steps: tuple  # StepTime per step
    handle_p50: Optional[float]  # seconds from arrival to finished
    handle_p95: Optional[float]
    handle_max: Optional[float]
    work_p95: Optional[float]  # handle time plus a webhook call made in the same pass
    intake_per_hour: int  # most mail the settings let one container take in an hour
    work_per_hour: Optional[int]  # jobs one runner finishes in an hour at the p95 work time
    capacity_per_hour: int
    peak_use: float  # busiest hour / capacity
    advice: str  # none, a, b or c (above)
    suggested_batch: int
    needed_batch: int = 0  # per pull, to take in twice the busiest hour
    lease_batch: Optional[int] = None  # most jobs a pull may take so all finish before the mail source's lease ends


def percentile(values, q: float) -> Optional[float]:
    """Nearest rank: the smallest value at or above q of the values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(q * len(ordered))) - 1]


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def measure(events: Iterable[tuple], now: datetime, days: int, poll_seconds: float, batch: int,
            lease: Optional[float] = None) -> LoadReport:
    """`events`: (job_id, step, outcome, at) in the order they were written. `lease`: how long the mail
    source hides mail it handed out (the relay: 300 seconds); a pull must be finished before then, or the
    mail is handed out again."""
    since = now - timedelta(days=days)
    by_job = defaultdict(list)
    for job_id, step, outcome, at in events:
        by_job[job_id].append((step, outcome, _time(at)))

    hours, dates, step_times = Counter(), Counter(), defaultdict(list)
    handles, works, unfinished, sends, jobs = [], [], 0, 0, 0
    for history in by_job.values():
        arrived = next((t for step, _, t in history if step == "ingest"), None)
        if arrived is None or arrived < since:
            continue
        jobs += 1
        hours[arrived.strftime("%Y-%m-%dT%H")] += 1
        dates[arrived.date()] += 1
        sends += sum(1 for step, outcome, _ in history if step == "send" and outcome != "retry")
        spent, prev, finished, call = defaultdict(float), arrived, None, 0.0
        for i, (step, outcome, t) in enumerate(history):
            if t < arrived:
                continue
            if finished is None and step in STEPS:
                spent[step] += (t - prev).total_seconds()
                if step == "finish" and outcome == "ok":
                    finished = t
            elif finished is not None and step == "send":
                if (t - prev).total_seconds() <= SEND_IN_RUN and history[i - 1][0] in ("finish", "send"):
                    call += (t - prev).total_seconds()
                    prev = t
                    continue
                break
            prev = t
        if finished is None:
            unfinished += 1
            continue
        for step, seconds in spent.items():
            step_times[step].append(round(seconds, 3))
        handle = round((finished - arrived).total_seconds(), 3)
        handles.append(handle)
        works.append(round(handle + call, 3))

    cycles = 3600 / poll_seconds
    intake = int(round(batch * cycles, 6))
    work_p95 = percentile(works, 0.95)
    work = int(round(3600 / work_p95, 6)) if work_p95 else None
    capacity = min(intake, work) if work else intake
    busiest = max(hours.values(), default=0)
    lease_batch = max(1, int(lease // work_p95)) if lease and work_p95 else None
    needed = math.ceil(2 * busiest / cycles)
    use = busiest / capacity if capacity else 0.0
    if jobs == 0:
        advice = "none"
    elif use < BUSY:
        advice = "a"
    elif work is None or intake < work:
        advice = "b"
    else:
        advice = "c"
    return LoadReport(
        days=days, jobs=jobs, per_day=round(jobs / days, 1), busiest_hour=busiest,
        busiest_day=max(dates.values(), default=0), unfinished=unfinished, sends=sends,
        steps=tuple(StepTime(s, len(step_times[s]), percentile(step_times[s], 0.5), percentile(step_times[s], 0.95))
                    for s in STEPS if step_times[s]),
        handle_p50=percentile(handles, 0.5), handle_p95=percentile(handles, 0.95), handle_max=max(handles, default=None),
        work_p95=work_p95, intake_per_hour=intake, work_per_hour=work, capacity_per_hour=capacity,
        peak_use=use, advice=advice,
        suggested_batch=min(MAX_BATCH, lease_batch or MAX_BATCH, max(batch, needed)) if busiest else batch,
        needed_batch=needed, lease_batch=lease_batch)
