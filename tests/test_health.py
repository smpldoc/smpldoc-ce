"""Health per part (docs/OPERATIONS.md, "Health per part"): every part of the container reports its own
state from the log lines it writes, so a broken part is named and the rest keep working."""
import io
import json
import unittest

from smpldoc.health import Health, health_route
from smpldoc.logs import Log
from smpldoc.metrics import Metrics


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def line(component, event="step.ok", level="info", code=None, **extra):
    fields = {"lane": component.split(".")[0], "component": component, "event": event, "level": level, **extra}
    if code:
        fields["code"] = code
    return fields


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.health = Health(clock=self.clock, version="9.9.9")

    def status(self, part):
        return self.health.snapshot()[part]["status"]

    def test_a_paused_webhook_is_named_and_not_the_job_that_failed_before_it(self):
        h = Health()
        h.watch("engine.send", lambda: ("SD-HOOK-103", 1.0), only=False)
        h.observe({"component": "engine.send", "event": "step.failed", "level": "error", "code": "SD-HOOK-102"})
        h.observe({"component": "engine.send", "event": "hook.paused", "level": "warn", "code": "SD-HOOK-103"})
        self.assertEqual(h.snapshot()["engine.send"]["code"], "SD-HOOK-103")

    def test_every_part_is_unknown_until_it_reports_and_unconfigured_parts_are_off(self):
        health = Health(clock=self.clock, off=("engine.deliver",))
        snap = health.snapshot()
        self.assertEqual(set(snap), {"engine.mail_in", "engine.runner", "engine.extract", "engine.storage",
                                     "engine.rules", "engine.deliver", "engine.send", "engine.plugins", "engine.flow", "ui.portal",
                                     "lifecycle.upgrade"})
        self.assertEqual(snap["engine.deliver"]["status"], "off")
        self.assertEqual(snap["engine.extract"]["status"], "unknown")
        self.assertEqual(health.overall(), "pass")

    def test_a_webhook_that_keeps_failing_degrades_only_webhooks(self):
        self.health.observe(line("engine.send", "step.failed", "error", "SD-HOOK-102"))
        snap = self.health.snapshot()
        self.assertEqual((snap["engine.send"]["status"], snap["engine.send"]["code"]), ("degraded", "SD-HOOK-102"))
        self.assertEqual(snap["engine.deliver"]["status"], "unknown")

    def test_an_error_degrades_only_its_own_part_and_names_the_code(self):
        self.health.observe(line("engine.deliver", "step.failed", "error", "SD-SEND-102"))
        snap = self.health.snapshot()
        self.assertEqual((snap["engine.deliver"]["status"], snap["engine.deliver"]["code"]), ("degraded", "SD-SEND-102"))
        self.assertEqual(snap["engine.extract"]["status"], "unknown")
        self.assertEqual(self.health.overall(), "warn")

    def test_storage_and_the_engine_loop_are_critical_so_they_go_down(self):
        self.health.observe(line("engine.finish", "step.failed", "error", "SD-STORE-104"))
        self.assertEqual(self.status("engine.storage"), "down")
        self.assertEqual(self.health.overall(), "fail")
        self.health.observe(line("engine.runner", "cycle_error", "error", "SD-RUN-101"))
        self.assertEqual(self.status("engine.runner"), "down")

    def test_a_later_success_brings_the_part_back_and_keeps_the_last_problem(self):
        self.health.observe(line("engine.extract", "step.failed", "error", "SD-READ-102"))
        self.clock.now += 5
        self.health.observe(line("engine.extract", "step.ok", "debug"))
        part = self.health.snapshot()["engine.extract"]
        self.assertEqual(part["status"], "ok")
        self.assertEqual(part["last_problem"]["code"], "SD-READ-102")

    def test_a_collection_that_worked_clears_mail_in_and_the_engine_loop(self):
        self.health.observe(line("engine.mail_in", "relay_error", "warn", "SD-MAIL-101"))
        self.assertEqual(self.status("engine.mail_in"), "degraded")
        self.health.observe(line("engine.runner", "cycle"))
        self.assertEqual((self.status("engine.mail_in"), self.status("engine.runner")), ("ok", "ok"))

    def test_a_retry_or_a_failed_sign_in_is_not_a_broken_part(self):
        self.health.observe(line("engine.extract", "step.retry", "warn", "SD-READ-101"))
        self.health.observe(line("ui.auth", "portal.sign_in", "warn", "SD-UI-101", ok=False))
        self.assertEqual(self.status("engine.extract"), "unknown")
        self.assertEqual(self.status("ui.portal"), "unknown")

    def test_the_sending_breaker_shows_as_degraded_until_it_closes(self):
        self.health.observe(line("engine.deliver", "breaker.open", "warn", "SD-SEND-104"))
        self.assertEqual(self.status("engine.deliver"), "degraded")
        self.health.observe(line("engine.deliver", "breaker.closed"))
        self.assertEqual(self.status("engine.deliver"), "ok")

    def test_a_problem_with_nothing_after_it_is_cleared_after_an_hour(self):
        self.health.observe(line("ui.portal", "portal.error", "error", "SD-UI-201"))
        self.assertEqual(self.status("ui.portal"), "degraded")
        self.clock.now += 3601
        self.assertEqual(self.status("ui.portal"), "ok")
        self.assertEqual(self.health.snapshot()["ui.portal"]["last_problem"]["code"], "SD-UI-201")

    def test_a_part_asked_directly_answers_for_now_and_keeps_its_last_problem(self):
        now = []
        self.health.watch("engine.plugins", lambda: now[-1] if now else None)

        def part():
            p = self.health.snapshot()["engine.plugins"]
            return p["status"], p["code"], (p["last_problem"] or {}).get("code")
        self.assertEqual(part(), ("unknown", None, None))
        now.append(("SD-PLUG-101", 1765706400.0))  # nothing logged yet: its own answer is enough
        self.assertEqual(part(), ("degraded", "SD-PLUG-101", "SD-PLUG-101"))
        self.health.observe(line("engine.plugins", "plugin.broken", "error", "SD-PLUG-102"))
        self.assertEqual(part(), ("degraded", "SD-PLUG-101", "SD-PLUG-101"))
        now.append(None)
        self.assertEqual(part(), ("ok", None, "SD-PLUG-102"))

    def test_lifecycle_lines_and_unknown_parts_change_nothing(self):
        before = self.health.snapshot()
        self.health.observe(line("lifecycle.container", "started"))
        self.health.observe({"lane": "engine", "component": "engine.something_new", "event": "x"})
        self.assertEqual(self.health.snapshot(), before)

    def test_the_log_feeds_health_even_with_lines_below_the_level_it_writes(self):
        buf = io.StringIO()
        log = Log(buf.write, version="9.9.9", observe=self.health.observe)
        log(line("engine.extract", "step.failed", "error", "SD-READ-102", trace="j1"))
        log(line("engine.extract", "step.ok", "debug", trace="j2"))
        self.assertEqual(self.status("engine.extract"), "ok")
        self.assertNotIn("step.ok", buf.getvalue(), "debug lines are still not written at info")


class HealthPageTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.health = Health(clock=self.clock, version="9.9.9", wall=lambda: 1765706400.0, off=("ui.portal",))
        self.route = health_route(self.health)

    def get(self):
        status, body = self.route.handler({})
        return status, body

    def test_the_page_is_public_like_healthz(self):
        self.assertEqual((self.route.path, self.route.public), ("/health", True))

    def test_all_well_is_200_pass_with_every_part_listed(self):
        self.health.observe(line("engine.runner", "cycle"))
        status, body = self.get()
        self.assertEqual((status, body["status"], body["version"]), (200, "pass", "9.9.9"))
        self.assertEqual(body["checks"]["engine.runner"], [{"status": "pass", "componentType": "component",
                                                            "observedValue": "ok"}])
        self.assertEqual(body["checks"]["ui.portal"][0]["observedValue"], "off")

    def test_a_degraded_part_is_200_warn_and_says_its_code_and_when(self):
        self.health.observe(line("engine.deliver", "step.failed", "error", "SD-SEND-102"))
        status, body = self.get()
        self.assertEqual((status, body["status"]), (200, "warn"))
        check = body["checks"]["engine.deliver"][0]
        self.assertEqual((check["status"], check["output"], check["observedValue"]), ("warn", "SD-SEND-102", "degraded"))
        self.assertEqual(check["time"], "2025-12-14T10:00:00Z")

    def test_a_part_that_is_down_makes_the_page_503(self):
        self.health.observe(line("engine.bundle", "step.failed", "error", "SD-STORE-102"))
        status, body = self.get()
        self.assertEqual((status, body["status"]), (503, "fail"))

    def test_the_page_never_holds_more_than_codes_and_states(self):
        self.health.observe(line("engine.deliver", "step.failed", "error", "SD-SEND-102", trace="job-1", company="c1",
                                 error="SMTPAuthenticationError"))
        text = json.dumps(self.get()[1])
        for leak in ("job-1", "c1", "SMTPAuthenticationError"):
            self.assertNotIn(leak, text)


class ComponentMetricTest(unittest.TestCase):
    def test_metrics_show_each_part_up_or_not(self):
        health = Health(clock=Clock(), off=("engine.deliver",))
        health.observe(line("engine.extract", "step.failed", "error", "SD-READ-102"))
        text = Metrics(version="9.9.9", health=health).render()
        self.assertIn("# TYPE smpldoc_component_up gauge", text)
        self.assertIn('smpldoc_component_up{component="engine.extract"} 0', text)
        self.assertIn('smpldoc_component_up{component="engine.mail_in"} 1', text)
        self.assertNotIn('component="engine.deliver"', text, "a part that is off is not reported as up or down")


if __name__ == "__main__":
    unittest.main()
