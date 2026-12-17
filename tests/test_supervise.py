"""The portal's web server runs in its own thread. If it stops on an error, only it is started again,
the log says so, and the engine is not touched (docs/OPERATIONS.md, "Health per part")."""
import unittest

from smpldoc.http_server import supervise


class SuperviseTest(unittest.TestCase):
    def test_a_server_that_stops_on_an_error_is_started_again_and_logged(self):
        calls, logs, waits = [], [], []

        def serve():
            calls.append(1)
            if len(calls) == 1:
                raise OSError("accept failed")

        supervise(serve, logs.append, wait=lambda s: waits.append(s) or False)
        self.assertEqual(len(calls), 2, "started again once, then it returned normally (shut down)")
        self.assertEqual([(l["event"], l["level"], l["code"], l["component"], l["error"]) for l in logs],
                         [("server.restarted", "error", "SD-UI-202", "ui.portal", "OSError")])
        self.assertEqual(waits, [1])

    def test_a_normal_shutdown_is_not_restarted(self):
        calls, logs = [], []
        supervise(lambda: calls.append(1), logs.append, wait=lambda s: False)
        self.assertEqual((calls, logs), ([1], []))

    def test_restarts_stop_when_the_container_stops(self):
        calls = []

        def serve():
            calls.append(1)
            raise OSError("x")

        supervise(serve, lambda f: None, wait=lambda s: True)  # stop was asked during the pause
        self.assertEqual(calls, [1])

    def test_restarts_slow_down_when_it_keeps_failing(self):
        waits = []

        def serve():
            raise OSError("x")

        supervise(serve, lambda f: None, wait=lambda s: waits.append(s) or len(waits) >= 6)
        self.assertEqual(waits, [1, 2, 4, 8, 16, 30])

    def test_a_crash_is_not_swallowed(self):
        class Crash(BaseException):
            pass

        def serve():
            raise Crash()

        with self.assertRaises(Crash):
            supervise(serve, lambda f: None, wait=lambda s: False)


if __name__ == "__main__":
    unittest.main()
