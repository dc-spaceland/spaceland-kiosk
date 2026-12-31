import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import launch
from setup_navigation import (MAX_OBSERVATIONS, NavigationTracker,
                              claim_setup_retry, wait_for_status)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class SetupNavigationTests(unittest.TestCase):
    def test_needs_two_requests_separated_in_time(self):
        clock = FakeClock()
        tracker = NavigationTracker(clock)
        token = "a" * 32
        self.assertFalse(tracker.confirmed(token))
        tracker.observe(token)
        self.assertFalse(tracker.confirmed(token))
        clock.sleep(1)
        tracker.observe(token)
        self.assertFalse(tracker.confirmed(token))
        clock.sleep(7)
        tracker.observe(token)
        self.assertTrue(tracker.confirmed(token))
        self.assertFalse(tracker.confirmed("b" * 32))
        clock.sleep(120)
        self.assertFalse(tracker.confirmed(token))

    def test_tracker_is_bounded_and_rejects_invalid_tokens(self):
        clock = FakeClock()
        tracker = NavigationTracker(clock)
        tracker.observe("invalid")
        self.assertFalse(tracker.observations)
        for n in range(MAX_OBSERVATIONS + 2):
            tracker.observe(f"{n:032x}")
        self.assertEqual(len(tracker.observations), MAX_OBSERVATIONS)
        self.assertNotIn("0" * 32, tracker.observations)

    def test_wait_polls_until_expected_status(self):
        clock = FakeClock()
        fetch = Mock(side_effect=[OSError(), 503, 200])
        self.assertTrue(wait_for_status(
            "http://127.0.0.1:8765/setup", 200, 10,
            status=fetch, clock=clock, sleep=clock.sleep))
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(clock.now, 2)

    def test_wait_times_out_and_aborts_if_browser_exits(self):
        clock = FakeClock()
        fetch = Mock(return_value=202)
        self.assertFalse(wait_for_status(
            "http://127.0.0.1:8765/setup?probe=" + "a" * 32, 204, 3,
            status=fetch, clock=clock, sleep=clock.sleep))
        self.assertEqual(clock.now, 3)
        self.assertEqual(fetch.call_count, 3)
        process = Mock()
        process.poll.return_value = 1
        fetch.reset_mock()
        self.assertFalse(wait_for_status(
            "http://127.0.0.1:8765/setup", 204, 3, process,
            status=fetch, clock=clock, sleep=clock.sleep))
        fetch.assert_not_called()

    def test_retry_marker_survives_service_restart(self):
        with tempfile.TemporaryDirectory() as runtime:
            self.assertTrue(claim_setup_retry(runtime))
            self.assertFalse(claim_setup_retry(runtime))
            self.assertFalse(claim_setup_retry(Path(runtime) / "missing"))
        with tempfile.TemporaryDirectory() as next_boot:
            self.assertTrue(claim_setup_retry(next_boot))

    def test_retry_marker_refuses_existing_symlink(self):
        with tempfile.TemporaryDirectory() as runtime:
            (Path(runtime) / "spaceland-kiosk-setup-retry").symlink_to("missing")
            self.assertFalse(claim_setup_retry(runtime))


class LaunchTests(unittest.TestCase):
    def setUp(self):
        rotation = patch.object(launch, "apply_rotation")
        rotation.start()
        self.addCleanup(rotation.stop)
        monitor = patch.object(launch, "watch_rotation")
        self.monitor = monitor.start()
        self.addCleanup(monitor.stop)

    def browser(self):
        browser = Mock()
        browser.poll.return_value = None
        browser.wait.return_value = 0
        return browser

    def test_no_browser_when_http_is_not_ready(self):
        with patch.object(launch, "wait_for_status", return_value=False), \
             patch.object(launch.subprocess, "Popen") as spawn:
            self.assertEqual(launch.run_setup(Path("/tmp/profile")), 1)
            spawn.assert_not_called()

    def test_confirmed_setup_is_not_restarted(self):
        browser = self.browser()
        with patch.object(launch, "wait_for_status", side_effect=[True, True]) as wait, \
             patch.object(launch.subprocess, "Popen", return_value=browser) as spawn, \
             patch.object(launch, "claim_setup_retry") as claim:
            self.assertEqual(launch.run_setup(Path("/tmp/profile")), 0)
            args = spawn.call_args.args[0]
            self.assertIn("--user-data-dir=/tmp/profile", args)
            self.assertIn("--no-first-run", args)
            token = args[-1].split("?launch=")[1]
            self.assertEqual(wait.call_args.args[0], launch.SETUP_URL + "?probe=" + token)
            claim.assert_not_called()
            browser.terminate.assert_not_called()

    def test_missing_navigation_claims_single_restart(self):
        first, second = self.browser(), self.browser()
        with patch.object(launch, "wait_for_status", side_effect=[True, False, True, True]), \
             patch.object(launch.subprocess, "Popen", side_effect=[first, second]) as spawn, \
             patch.object(launch, "settings", return_value=(None, "normal")), \
             patch.object(launch, "claim_setup_retry", return_value=True) as claim:
            self.assertEqual(launch.run_setup(Path("/tmp/profile")), 0)
            first.terminate.assert_called_once_with()
            second.terminate.assert_not_called()
            self.assertEqual(spawn.call_count, 2)
            claim.assert_called_once_with()

    def test_second_timeout_does_not_create_a_restart_loop(self):
        first, second = self.browser(), self.browser()
        with patch.object(launch, "wait_for_status", side_effect=[True, False, True, False]), \
             patch.object(launch.subprocess, "Popen", side_effect=[first, second]) as spawn, \
             patch.object(launch, "settings", return_value=(None, "normal")), \
             patch.object(launch, "claim_setup_retry", return_value=True) as claim:
            self.assertEqual(launch.run_setup(Path("/tmp/profile")), 0)
            first.terminate.assert_called_once_with()
            second.terminate.assert_not_called()
            self.assertEqual(spawn.call_count, 2)
            claim.assert_called_once_with()

    def test_no_second_browser_if_first_cannot_stop(self):
        browser = self.browser()
        browser.wait.side_effect = launch.subprocess.TimeoutExpired("chromium", 10)
        with patch.object(launch, "wait_for_status", side_effect=[True, False]), \
             patch.object(launch.subprocess, "Popen", return_value=browser) as spawn, \
             patch.object(launch, "settings", return_value=(None, "normal")), \
             patch.object(launch, "claim_setup_retry", return_value=True):
            self.assertEqual(launch.run_setup(Path("/tmp/profile")), 1)
            spawn.assert_called_once()

    def test_retry_already_used_does_not_terminate_browser(self):
        browser = self.browser()
        with patch.object(launch, "wait_for_status", side_effect=[True, False]), \
             patch.object(launch.subprocess, "Popen", return_value=browser), \
             patch.object(launch, "settings", return_value=(None, "normal")), \
             patch.object(launch, "claim_setup_retry", return_value=False):
            self.assertEqual(launch.run_setup(Path("/tmp/profile")), 0)
            browser.terminate.assert_not_called()

    def test_configured_destination_bypasses_setup(self):
        with tempfile.TemporaryDirectory() as home, \
             patch.object(launch.Path, "home", return_value=Path(home)), \
             patch.object(launch, "settings", return_value=("https://example.test", "90")), \
             patch.object(launch, "apply_rotation") as rotate, \
             patch.object(launch, "run_setup") as setup, \
             patch.object(launch.subprocess, "Popen", return_value=self.browser()) as spawn:
            self.assertEqual(launch.main(), 0)
            rotate.assert_called_once_with("90")
            setup.assert_not_called()
            self.monitor.assert_called_once()
            self.assertEqual(self.monitor.call_args.args[2](), "90")
            args = spawn.call_args.args[0]
            self.assertEqual(args[-1], "https://example.test")
            self.assertIn(f"--user-data-dir={home}/.local/share/spaceland-kiosk/chromium", args)

    def test_event_listener_error_does_not_prevent_browser(self):
        browser = self.browser()
        with patch.object(launch.subprocess, "Popen", return_value=browser) as spawn, \
             patch.object(launch.socket, "socketpair", side_effect=OSError("test socket failure")):
            self.assertEqual(launch.run_configured(Path("/tmp/profile"), "https://example.test", "90"), 0)
            spawn.assert_called_once()
            browser.wait.assert_called_once()
            self.monitor.assert_not_called()

    def test_configuration_change_prevents_recovery_restart(self):
        browser = self.browser()
        with patch.object(launch, "wait_for_status", side_effect=[True, False]), \
             patch.object(launch.subprocess, "Popen", return_value=browser), \
             patch.object(launch, "settings", return_value=("https://example.test", "normal")), \
             patch.object(launch, "claim_setup_retry") as claim:
            self.assertEqual(launch.run_setup(Path("/tmp/profile")), 0)
            claim.assert_not_called()
            browser.terminate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
