"""The opt-in health report to the relay (docs/RELAY_PROTOCOL.md, "Health report").

Off unless SMPLDOC_RELAY_HEALTH=on, and only with the relay as the mail source. Then, at most every 10
minutes, the container sends the relay it already collects from which of its parts work: each part's
name, state and error code (Health.report). Never a job, a company, an address or a message. It goes to
that relay only, with the same token, so the person's account page there can name a broken part and link
its fix. A report that fails is logged by class and tried again at the next turn; it never marks a part.
"""
import time

EVERY = 600  # seconds between reports


class HealthReporter:
    def __init__(self, health, send, log, clock=time.monotonic):
        self.health, self.send, self.log, self.clock = health, send, log, clock
        self._last = None

    def tick(self):
        now = self.clock()
        if self._last is not None and now - self._last < EVERY:
            return
        self._last = now
        try:
            self.send(self.health.report())
        except Exception as exc:  # never stops the container; the error text may hold the relay's answer
            self.log({"lane": "engine", "component": "engine.health_report", "event": "health_report_failed",
                      "level": "warn", "code": "SD-MAIL-104", "error": type(exc).__name__})
