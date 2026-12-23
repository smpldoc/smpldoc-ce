"""Run an operator's patterns (rules, a plugin's file pattern) in a short-lived subprocess with a hard time limit. Python's regex engine cannot
be interrupted, so a pattern that backtracks forever would freeze the whole service; here it only costs
one killed child process and one `RuleTimeout`."""
import json
import subprocess
import sys
from pathlib import Path

from smpldoc.domain.errors import RuleTimeout, SmpldocError
from smpldoc.domain.rules import decision_from_json, to_json

ROOT = str(Path(__file__).resolve().parents[2])  # the folder that holds the `smpldoc` package
CODE = ("import sys; sys.path.insert(0, sys.argv[1]); from smpldoc.domain.{module} import {function} as run; "
        "sys.stdout.write(run(sys.stdin.read()))")


def _guarded(module, function, text, timeout, what):
    try:
        done = subprocess.run([sys.executable, "-I", "-B", "-c", CODE.format(module=module, function=function), ROOT],
                              input=text.encode(), capture_output=True, timeout=timeout, env={"LANG": "C.UTF-8"})
    except subprocess.TimeoutExpired:
        raise RuleTimeout(f"{what} timed out") from None
    if done.returncode != 0:
        raise SmpldocError(f"{what} failed")
    return done.stdout.decode()


class GuardedEvaluator:
    def __init__(self, timeout=2.0):
        self.timeout = timeout

    def __call__(self, rules, facts):
        text = _guarded("rules", "evaluate_json", to_json(rules, facts), self.timeout, "rule evaluation")
        try:
            return decision_from_json(text)
        except (ValueError, KeyError):
            raise SmpldocError("rule evaluation returned something unreadable") from None


class GuardedPicker:
    """Which file names a plugin's pattern takes (domain/plugins.py, pick), under the same limit."""

    def __init__(self, timeout=2.0):
        self.timeout = timeout

    def __call__(self, pattern, names):
        return json.loads(_guarded("plugins", "pick_json", json.dumps({"pattern": pattern, "names": list(names)}), self.timeout,
                                   "matching file names"))
