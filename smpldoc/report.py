"""`report` (docs/UPGRADES.md, "Report a problem"): one support file to attach to a bug report.

Everything in it is chosen by an allowlist, never by removing what looks private: versions, the names of
the settings that are set (values only for the few that are a choice from a list or a number), counts of
companies, jobs and steps, the preflight results, the upgrade canary, and, when given, log lines cut down
to their safe fields. Nothing from mail, no company or person, no address, host, token or password. It
reads only: the database is opened read only, and nothing is created in the data folder.
"""
import json
import os
import platform
import re
import sqlite3
from collections import Counter, deque
from datetime import datetime, timedelta, timezone

from smpldoc import __version__

FORMAT = 1
LOG_LINES = 500
SAFE_VALUES = ("SMPLDOC_MAIL_SOURCE", "SMPLDOC_STORAGE", "SMPLDOC_READER", "SMPLDOC_READER_MAX_PAGES",
               "SMPLDOC_PORTAL", "SMPLDOC_LOG", "SMPLDOC_METRICS", "SMPLDOC_POLL_SECONDS", "SMPLDOC_BATCH",
               "SMPLDOC_SMTP_SECURITY", "SMPLDOC_SMTP_PORT", "SMPLDOC_MAX_MESSAGE_BYTES", "SMPLDOC_MAX_FORWARD_BYTES")
LOG_FIELDS = frozenset({"ts", "level", "lane", "component", "event", "code", "version", "error", "attempt", "ms",
                        "seconds", "outcome", "status", "completed", "failed", "held", "skipped", "rejected", "deferred",
                        "delivered", "delivery_failed", "feature_level", "from_version", "to_version", "jobs_since",
                        "bad_since", "jobs_before", "failed_before"})
SAFE_TEXT = re.compile(r"^[A-Za-z0-9_.:+-]{0,64}$")  # event names, codes, class names, times, versions
LEFT_OUT = ("Anything from mail, company and job names, people, addresses, hosts, setting values other than "
            "the listed choices and numbers, tokens and passwords. Log lines keep only the listed fields.")


class ReportUsage(ValueError):
    pass


def _safe(value):
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str) and SAFE_TEXT.match(value):
        return value
    return "?"


def read_logs(lines):
    """Log lines from `docker compose logs`, cut down to LOG_FIELDS. Lines that are not JSON are counted only."""
    read = not_json = 0
    kept, codes = deque(maxlen=LOG_LINES), Counter()
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        read += 1
        start = raw.find("{")  # `docker compose logs` may put "smpldoc-1  | " in front
        try:
            line = json.loads(raw[start:]) if start >= 0 else None
        except ValueError:
            line = None
        if not isinstance(line, dict):
            not_json += 1
            continue
        safe = {k: _safe(v) for k, v in line.items() if k in LOG_FIELDS and not isinstance(v, (dict, list))}
        if isinstance(safe.get("code"), str) and safe["code"] != "?":
            codes[safe["code"]] += 1
        kept.append(safe)
    return {"read": read, "kept": read - not_json, "not_json": not_json, "codes": dict(sorted(codes.items())),
            "lines": list(kept)}


def _view(db_path):
    """A read-only connection to the database, or None when there is none yet."""
    if not os.path.exists(db_path):
        return None
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _counts(db_path, now):
    companies, jobs, steps = 0, Counter(), {}
    con = _view(db_path)
    if con is None:
        return companies, {}, {}
    try:
        companies = con.execute("SELECT COUNT(*) FROM company").fetchone()[0]
        jobs.update(dict(con.execute("SELECT status, COUNT(*) FROM job GROUP BY status").fetchall()))
        since = (now - timedelta(days=7)).isoformat(timespec="milliseconds")
        for step, outcome, n in con.execute("SELECT step, outcome, COUNT(*) FROM event WHERE at >= ? GROUP BY step, outcome",
                                            (since,)):
            steps.setdefault(_safe(step), {})[_safe(outcome)] = n
    finally:
        con.close()
    return companies, dict(jobs), steps


def build(env, config, preflight_report, upgrade, running, logs=None, now=None):
    """The report as a dict. `config` may be None when the settings cannot be read."""
    from smpldoc.features import versions
    now = now or datetime.now(timezone.utc)
    names = sorted(k for k in env if k.startswith("SMPLDOC_"))
    companies, jobs, steps = _counts(os.path.join(config.data_dir, "smpldoc.db"), now) if config else (0, {}, {})
    setup = {"companies": companies, "jobs": jobs, "running": running}
    if config is not None:
        setup.update(mail_source=config.mail_source, relay_linked=bool(config.relay_token), storage=config.storage,
                     reader=config.reader, portal=config.portal, metrics=config.metrics)
    checks = [{"check": c["check"], "result": c["result"], **({"detail": c["detail"]} if c["result"] == "pass" else {})}
              for c in preflight_report["checks"]]
    return {"report": "smpldoc-ce support report", "format": FORMAT, "made": now.isoformat(timespec="seconds"),
            "version": __version__, "features": versions(), "python": platform.python_version(),
            "system": f"{platform.system()} {platform.machine()}",
            "settings": {"set": names, "values": {k: env[k] for k in SAFE_VALUES if k in env and SAFE_TEXT.match(env[k])}},
            "setup": setup, "upgrade": upgrade,
            "preflight": {"result": preflight_report["result"], "checks": checks},
            "steps_last_7_days": steps, "logs": logs if logs is not None else "not given", "left_out": LEFT_OUT}


def parse_args(args):
    """The log source: None, "-" for standard input, or a file path."""
    if not args:
        return None
    if len(args) == 2 and args[0] == "--logs" and args[1]:
        return args[1]
    raise ReportUsage("usage: report [--logs FILE]   (FILE: - for standard input, such as docker compose logs)")
