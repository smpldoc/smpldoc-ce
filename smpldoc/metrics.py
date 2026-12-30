"""Monitoring for the operator: an opt-in /metrics page in the Prometheus text format (docs/OPERATIONS.md).

Prometheus, Grafana Alloy or any agent that reads this format can collect it and alert when mail stops
arriving. Only numbers and times are shown, never a sender, subject, mailbox name or anything else that
came from mail. Counters start again at zero when the container restarts.
"""
import threading
import time

from smpldoc.domain.codes import CODES
from smpldoc.domain.reading import CODES as UNREAD
from smpldoc.http_server import Route

OUTCOMES = ("completed", "failed", "held", "skipped", "rejected", "deferred", "delivered", "delivery_failed")
# An AI plugin's work (docs/modules/openrouter.md), by event: outcome, and what a comparison found per value.
AI = {"ai.read": ("read", ("answered", "unclear", "no-answer")), "ai.compared": ("compare", ("same", "different", "no-answer"))}
COMPARED = ("same", "different", "only-ai", "only-built-in")
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class Metrics:
    def __init__(self, clock=time.time, version="", waiting=lambda: None, health=None, features=None):
        self._clock, self._version, self._waiting, self._health = clock, version, waiting, health
        self._features = dict(features or {})
        self._lock = threading.Lock()
        self._attempt = self._success = self._next = 0.0
        self._ok = False
        self._errors = 0
        self._jobs = dict.fromkeys(OUTCOMES, 0)
        # Every code and result from the start at 0, so the first one after a start already counts as an increase.
        self._problems = dict.fromkeys(CODES, 0)
        self._documents = dict.fromkeys(("read", *sorted(UNREAD)), 0)
        self._ai = {(action, o): 0 for action, outcomes in AI.values() for o in outcomes}
        self._compared = dict.fromkeys(COMPARED, 0)
        self._cycle = self._busy = 0.0
        self._cycles = 0

    def collected(self, summary, seconds=0.0):
        """A collection ran: mail was asked for (there may have been none) and handled, in `seconds`."""
        with self._lock:
            self._cycle = float(seconds)
            self._busy += float(seconds)
            self._cycles += 1
            self._attempt = self._success = self._clock()
            self._ok = True
            self._count(summary)

    def handled(self, summary):
        """Jobs handled in a cycle whose mail source could not be reached."""
        with self._lock:
            self._count(summary)

    def _count(self, summary):
        for k in OUTCOMES:
            self._jobs[k] += int(getattr(summary, k, 0) or 0)

    def observe(self, fields):
        """Called for every log line, written or not: each code is counted, and each document that went to the reader."""
        code, event = fields.get("code"), fields.get("event")
        result = "read" if event == "document.read" else fields.get("reason") if event == "document.unread" else None
        with self._lock:
            if code in self._problems:
                self._problems[code] += 1
            if result in self._documents:
                self._documents[result] += 1
            asked = (AI[event][0], fields.get("outcome")) if event in AI else None
            if asked in self._ai:
                self._ai[asked] += 1
            for k in COMPARED if event == "ai.compared" else ():
                self._compared[k] += int(fields.get(k.replace("-", "_")) or 0)

    def failed(self):
        with self._lock:
            self._attempt = self._clock()
            self._ok = False
            self._errors += 1

    def paced(self, seconds):
        """The relay said when the next collection is due. Healthy: nothing to collect yet."""
        with self._lock:
            self._next = self._clock() + seconds

    def render(self) -> str:
        with self._lock:
            waiting = self._waiting()
            out = [
                ("smpldoc_info", "gauge", "The running version.", [(f'{{version="{self._version}"}}', 1)]),
                ("smpldoc_feature_info", "gauge", "Each feature's own version.",
                 [(f'{{feature="{k}",version="{v}"}}', 1) for k, v in self._features.items()]),
                ("smpldoc_last_collect_success_timestamp_seconds", "gauge",
                 "When mail was last collected without an error (0: not yet).", [("", self._success)]),
                ("smpldoc_last_collect_attempt_timestamp_seconds", "gauge",
                 "When a collection last ran or failed (0: not yet).", [("", self._attempt)]),
                ("smpldoc_last_collect_ok", "gauge", "1 if the last collection worked.", [("", int(self._ok))]),
                ("smpldoc_next_collect_timestamp_seconds", "gauge",
                 "When the relay said the next collection is due (0: not told).", [("", self._next)]),
                ("smpldoc_collect_errors_total", "counter", "Collections that failed since the start.", [("", self._errors)]),
                ("smpldoc_jobs_total", "counter", "Jobs handled since the start, by outcome.",
                 [(f'{{outcome="{k}"}}', v) for k, v in self._jobs.items()]),
                ("smpldoc_documents_total", "counter", "PDFs and images given to the reader since the start, by result.",
                 [(f'{{result="{k}"}}', v) for k, v in self._documents.items()]),
                ("smpldoc_ai_jobs_total", "counter", "Jobs that went to your AI model since the start, by action and outcome.",
                 [(f'{{action="{a}",outcome="{o}"}}', v) for (a, o), v in self._ai.items()]),
                ("smpldoc_ai_compared_values_total", "counter",
                 "Values read by both the built-in reader and your AI model since the start, by result.",
                 [(f'{{result="{k}"}}', v) for k, v in self._compared.items()]),
                ("smpldoc_problems_total", "counter", "Warnings and errors since the start, by code (docs/ERRORS.md).",
                 [(f'{{code="{k}",level="{CODES[k][0]}"}}', v) for k, v in self._problems.items()]),
                ("smpldoc_last_cycle_seconds", "gauge", "How long the last good cycle took.", [("", round(self._cycle, 3))]),
                ("smpldoc_cycle_seconds_total", "counter",
                 "Time spent in good cycles since the start: its rate is the share of time the runner is busy.",
                 [("", round(self._busy, 3))]),
                ("smpldoc_cycles_total", "counter", "Good cycles since the start.", [("", self._cycles)]),
            ]
            if self._health is not None:  # smpldoc/health.py: 1 if the part works, 0 if degraded or down
                snap = self._health.snapshot()
                out.append(("smpldoc_healthy", "gauge", "1 while the answer on /health is working, else 0.",
                            [("", int(self._health.answer(snap)["state"] == "working"))]))
                parts = [(p, s["status"]) for p, s in snap.items() if s["status"] != "off"]
                out.append(("smpldoc_component_up", "gauge", "1 if the part works, 0 if it is degraded or down.",
                            [(f'{{component="{p}"}}', int(s not in ("degraded", "down"))) for p, s in parts]))
            if isinstance(waiting, int) and waiting >= 0:
                out.append(("smpldoc_relay_waiting_messages", "gauge",
                            "Emails waiting at the relay after the last collection.", [("", waiting)]))
        text = []
        for name, kind, help_text, samples in out:
            text += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"]
            text += [f"{name}{labels} {int(value) if float(value).is_integer() else value}" for labels, value in samples]
        return "\n".join(text) + "\n"


def metrics_route(metrics: Metrics) -> Route:
    """Public like /healthz: numbers only. Off unless SMPLDOC_METRICS=on."""
    return Route("/metrics", lambda _: (200, metrics.render()), public=True)
