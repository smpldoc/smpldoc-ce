"""`load`: how busy this container is and what to do about it (docs/OPERATIONS.md). Counts and times only."""
from datetime import datetime, timedelta, timezone

from smpldoc.domain import load as load_mod

RELAY_LEASE = 300  # the relay hides mail it handed out for this long (adapters/relay_pull.py)
USAGE = "usage: load [COMPANY] [--days N]   (N: 1 to 90, default 7)"
OPTIONS = {
    "a": "One container, as it is. Nothing to change",
    "b": "Take more mail per pull (batching): raise SMPLDOC_BATCH, or lower SMPLDOC_POLL_SECONDS",
    "c": "Plan for parallel work (queue processing): shorten the slowest step first, then add workers",
}


def _seconds(value):
    return "-" if value is None else f"{value:.1f}s"


def _slowest(r):
    return max(r.steps, key=lambda s: s.p95 or 0).step if r.steps else "extract"


def run_load(args, store, poll_seconds, batch, out, err, now=None, pace=0, lease=None) -> int:
    """`pace`: how often the relay hands out mail, in seconds, as the container saw it; None when there is a
    relay whose pace has not been seen yet, and 0 without a relay. `lease`: how long it hides mail it handed
    out (the relay's lease), or None."""
    days, rest = 7, list(args)
    if "--days" in rest:
        i = rest.index("--days")
        try:
            days = int(rest[i + 1])
        except (IndexError, ValueError):
            days = 0
        del rest[i:i + 2]
    if not 1 <= days <= 90 or len(rest) > 1:
        print(USAGE, file=err)
        return 1
    if rest:
        company = store.find_company_by_slug(rest[0])
        if company is None:
            print(f"no company {rest[0][:63]!r}", file=err)
            return 1
        companies, label = [company], company.slug
    else:
        companies, label = store.list_companies(), "all companies"
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat(timespec="milliseconds")
    events = [e for c in companies for e in store.list_event_times(c.id, since)]
    unknown = pace is None
    pace = pace or 0
    every = max(poll_seconds, pace)
    r = load_mod.measure(events, now, days=days, poll_seconds=every, batch=batch, lease=lease)

    print(f"Load over the last {days} days ({label})", file=out)
    if r.advice == "none":
        print("No jobs in this window yet. Run it again once mail has come in.", file=out)
        return 0
    print(f"  jobs           {r.jobs} ({r.per_day} a day), busiest day {r.busiest_day}, busiest hour {r.busiest_hour}", file=out)
    print(f"  not finished   {r.unfinished}", file=out)
    print(f"  webhook calls  {r.sends}", file=out)
    print(f"  time per job   median {_seconds(r.handle_p50)}, 95% {_seconds(r.handle_p95)}, slowest {_seconds(r.handle_max)}"
          + (f", with webhook calls 95% {_seconds(r.work_p95)}" if r.work_p95 != r.handle_p95 else ""), file=out)
    if r.steps:
        print("  steps (95%)    " + ", ".join(f"{s.step} {_seconds(s.p95)}" for s in r.steps), file=out)
    seconds = int(every) if float(every).is_integer() else every
    why = ": the relay's pace" if pace > poll_seconds else ""
    finishes = f", finishes up to {r.work_per_hour} an hour" if r.work_per_hour else ""
    print(f"  one container  takes in up to {r.intake_per_hour} an hour (SMPLDOC_BATCH={batch} every {seconds}s{why}){finishes}",
          file=out)
    print(f"  busiest hour   used {r.peak_use:.0%} of that", file=out)
    if unknown:
        print("  relay pace     not seen yet. Your relay sets how often mail is collected; run load again once the"
              " container has collected for a while", file=out)
    if r.lease_batch and batch > r.lease_batch:
        print(f"  warning        SMPLDOC_BATCH={batch} is more than can finish within the relay's lease ({r.lease_batch}):"
              " mail may be handed out twice", file=out)
    print("", file=out)
    for key, text in OPTIONS.items():
        mark = ">" if key == r.advice else " "
        print(f"{mark} {key}) {text}", file=out)
    print("", file=out)
    if r.advice == "b":
        if r.needed_batch <= r.suggested_batch:
            print(f"Set SMPLDOC_BATCH={r.suggested_batch} to take in twice the busiest hour.", file=out)
        elif r.suggested_batch == r.lease_batch:
            print(f"Set SMPLDOC_BATCH={r.suggested_batch}: more would not finish within the relay's lease. To take in"
                  f" more, shorten the slowest step ({_slowest(r)}).", file=out)
        else:
            print(f"Set SMPLDOC_BATCH={load_mod.MAX_BATCH}. That is still short of twice the busiest hour"
                  + (": the relay's pace is the limit, so ask your relay to collect more often." if pace > poll_seconds
                     else ": also lower SMPLDOC_POLL_SECONDS."), file=out)
    elif r.advice == "c":
        print(f"The slowest step is {_slowest(r)}. See docs/OPERATIONS.md for what shortens it and when to add workers.", file=out)
    return 0
