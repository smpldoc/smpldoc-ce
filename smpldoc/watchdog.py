"""The watchdog (docs/OPERATIONS.md, "Working, but hung"). The engine ticks a Pulse as it works: at the start
of every cycle, job and step, and between the pages the reader reads. While it waits between cycles it
rests the pulse, so a long wait is never a hang. If the engine is busy and has not ticked for
SMPLDOC_HANG_SECONDS, the watchdog writes SD-RUN-104 and ends the process. The platform's restart
policy starts it again (compose: restart: unless-stopped), and the journal resumes
the work. The job that hung keeps its strike (smpldoc/domain/strikes.py), so a job that hangs every
time is set aside after three tries instead of hanging the engine forever."""
import threading
import time


class Pulse:
    def __init__(self, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._last, self._busy = clock(), False

    def tick(self):
        """The engine is working and just made progress."""
        with self._lock:
            self._last, self._busy = self._clock(), True

    def rest(self):
        """The engine is waiting between cycles, as it should."""
        with self._lock:
            self._last, self._busy = self._clock(), False

    def stuck_for(self) -> float:
        with self._lock:
            return self._clock() - self._last if self._busy else 0.0


def watch(pulse, limit, log, on_hang, wait, every=None):
    """Check the pulse every `every` seconds (a tenth of the limit, at most a minute) until `wait` says
    stop. When the engine has been busy without progress for longer than `limit`, log and call
    `on_hang` once (main: end the process)."""
    every = every or max(1.0, min(limit / 10, 60.0))
    while not wait(every):
        stuck = pulse.stuck_for()
        if stuck > limit:
            log({"lane": "engine", "component": "engine.runner", "event": "engine.hung", "level": "error",
                 "code": "SD-RUN-104", "seconds": int(stuck), "limit": int(limit)})
            on_hang()
            return
