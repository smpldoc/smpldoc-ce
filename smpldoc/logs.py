"""Log lines (docs/OPERATIONS.md): one JSON object per line, written to standard error.

Every line names its lane (engine, ui or lifecycle) and the part that wrote it, so an engine fault
and a portal fault never look alike. A warning or an error carries a code from domain/codes.py. A
line never holds anything that came from mail: fields with those names are refused in tests
(strict) and dropped in a running container, which must never stop because of a log line.
"""
import json
from datetime import datetime, timezone

from smpldoc.domain.codes import CODES

LANES = ("engine", "ui", "lifecycle")
LEVELS = {"debug": 10, "info": 20, "warn": 30, "error": 40}
STANDARD = ("ts", "level", "lane", "component", "event", "version")
# Names of fields that would hold mail content, a person's details or a secret.
NEVER = frozenset({"sender", "from", "to", "recipient", "subject", "body", "text", "filename", "file_name",
                   "value", "values", "message", "detail", "email", "address", "password", "token", "secret"})


class LogProblem(ValueError):
    """A log line breaks the rules in docs/OPERATIONS.md, "Logs" (raised only in strict mode, which the
    tests use)."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Log:
    def __init__(self, write, version, level="info", clock=_now, strict=False, observe=None):
        """observe: also called with every line, written or not (smpldoc/health.py reads them)."""
        self.write, self.version, self.clock, self.strict, self.observe = write, version, clock, strict, observe
        self.threshold = LEVELS[level]

    def __call__(self, fields):
        level = fields.get("level", "info")
        problem, dropped = self._check(fields, level), sorted(k for k in fields if k in NEVER)
        if dropped and not problem:
            problem = "mail content or a secret in a field"
        if problem and self.strict:
            raise LogProblem(f"{problem}: {sorted(fields)}")
        if self.observe is not None:
            try:
                self.observe(fields)
            except Exception:  # a health bug must never stop a log line, or the container
                if self.strict:
                    raise
        if LEVELS.get(level, LEVELS["error"]) < self.threshold:
            return
        line = {"ts": self.clock(), "level": level if level in LEVELS else "error",
                "lane": fields.get("lane") if fields.get("lane") in LANES else "lifecycle",
                "component": str(fields.get("component", "unknown")), "event": str(fields.get("event", "unknown")),
                "version": self.version}
        line.update({k: v for k, v in fields.items() if k not in STANDARD and k not in NEVER})
        if dropped:
            line["dropped"] = dropped
        if problem:
            line["log_problem"] = problem
        self.write(json.dumps(line, default=str) + "\n")

    @staticmethod
    def _check(fields, level):
        lane, component = fields.get("lane"), fields.get("component")
        if lane not in LANES:
            return "unknown lane"
        if not isinstance(component, str) or not component.startswith(lane + "."):
            return "part outside its lane"
        if not fields.get("event"):
            return "no event"
        if level not in LEVELS:
            return "unknown level"
        if level in ("warn", "error"):
            code = fields.get("code")
            if code not in CODES:
                return f"{level} without a listed code"
            if CODES[code][0] != level:
                return f"{code} is listed as {CODES[code][0]}"
        return ""
