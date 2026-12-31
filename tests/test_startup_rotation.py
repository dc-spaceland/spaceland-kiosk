import subprocess
import unittest
from unittest.mock import Mock, patch

import display


def output(name="HDMI-A-1", rotation="normal", enabled=True):
    text = f'{name} "Test Display"\n  Enabled: {"yes" if enabled else "no"}\n'
    if rotation is not None:
        text += f"  Position: 0,0\n  Transform: {rotation}\n  Scale: 1.000000\n"
    return text


class ClockAndStop:
    def __init__(self):
        self.now = 0
        self.stopped = False

    def clock(self):
        return self.now

    def is_set(self):
        return self.stopped

    def wait(self, delay):
        self.now += delay
        return self.stopped


class FakeEvents:
    """Move the fake clock only on an event or an armed debounce deadline."""
    def __init__(self, clock, events):
        self.clock = clock
        self.events = list(events)
        self.waits = []

    def wait(self, timeout):
        self.waits.append(timeout)
        if not self.events:
            raise AssertionError("unexpected wait")
        at, event = self.events[0]
        if timeout is not None and at > self.clock.now + timeout:
            self.clock.now += timeout
            return "timeout"
        self.clock.now = max(at, self.clock.now)
        self.events.pop(0)
        return event


class EventRotationTests(unittest.TestCase):
    def setUp(self):
        self.clock = ClockAndStop()
        self.saved = Mock(return_value="270")
        self.reconciler = display.RotationReconciler(self.clock, self.saved,
                                                     self.clock.clock)

    def run_events(self, events, responses):
        commands = []
        results = iter(responses)

        def run(args, **kwargs):
            commands.append((self.clock.now, args))
            if len(args) == 1:
                value = next(results)
                if isinstance(value, Exception):
                    raise value
                return Mock(stdout=value)
            return Mock(stdout="")

        source = FakeEvents(self.clock, events)
        with patch.object(display.subprocess, "run", side_effect=run):
            display.watch_events(source, self.reconciler.check, self.clock,
                                 clock=self.clock.clock)
        return source.waits, commands

    def test_parser_ignores_disabled_output_and_does_not_guess_transform(self):
        text = output("HDMI-A-1", "270") + output("HDMI-A-2", "90", False)
        text += output("DP-1", None)
        self.assertEqual(display.enabled_output_transforms(text),
                         {"HDMI-A-1": "270", "DP-1": None})

    def test_idle_for_eight_hours_then_reconnect_restores_rotation(self):
        night = 8 * 3600
        waits, commands = self.run_events(
            [(0, "change"), (night, "change"), (night + 1, "change"),
             (night + 4, "change"), (night + 20, "stop")],
            [output(rotation="270"), output(rotation="normal"),
             output(rotation="270")])
        queries = [at for at, args in commands if len(args) == 1]
        corrections = [(at, args) for at, args in commands if len(args) > 1]
        self.assertEqual(queries, [2, night + 3, night + 6])
        self.assertEqual(corrections, [(night + 3, [display.WLR_RANDR,
            "--output", "HDMI-A-1", "--transform", "270"])])
        self.assertGreaterEqual(waits.count(None), 3)

    def test_no_events_means_no_queries(self):
        waits, commands = self.run_events([(10000, "stop")], [])
        self.assertEqual(waits, [None])
        self.assertEqual(commands, [])

    def test_disconnection_then_new_enabled_output(self):
        _, commands = self.run_events(
            [(0, "change"), (4, "change"), (50, "change"), (60, "stop")],
            [output(rotation="270"), "", output("HDMI-A-2", "normal")])
        self.assertEqual([cmd for _, cmd in commands if len(cmd) > 1],
                         [[display.WLR_RANDR, "--output", "HDMI-A-2", "--transform", "270"]])

    def test_only_mismatched_enabled_outputs_are_changed(self):
        _, commands = self.run_events([(0, "change"), (10, "stop")],
            [output("HDMI-A-1", "normal") + output("DP-1", "270") +
             output("HDMI-A-2", "90", False) + output("DP-2", None)])
        self.assertEqual([cmd for _, cmd in commands if len(cmd) > 1],
                         [[display.WLR_RANDR, "--output", "HDMI-A-1", "--transform", "270"]])

    def test_event_burst_has_bounded_debounce(self):
        _, commands = self.run_events(
            [(t, "change") for t in range(10)] + [(20, "stop")],
            [output(rotation="270"), output(rotation="270")])
        self.assertEqual([at for at, _ in commands], [5, 11])

    def test_persistent_override_rate_limited_then_later_event_retries(self):
        _, commands = self.run_events(
            [(0, "change"), (4, "change"), (8, "change"), (12, "change"),
             (16, "change"), (80, "change"), (90, "stop")],
            [output(rotation="normal")] * 6)
        self.assertEqual([at for at, args in commands if len(args) > 1], [2, 6, 10, 82])

    def test_setting_is_read_fresh_and_stale_value_not_applied(self):
        self.saved.side_effect = ["270", "90", "90", "90"]
        _, commands = self.run_events(
            [(0, "change"), (10, "change"), (20, "stop")],
            [output(rotation="normal")] * 2)
        self.assertEqual([cmd for _, cmd in commands if len(cmd) > 1],
                         [[display.WLR_RANDR, "--output", "HDMI-A-1", "--transform", "90"]])

    def test_stop_during_debounce_does_not_query(self):
        _, commands = self.run_events([(0, "change"), (1, "stop")], [])
        self.assertEqual(commands, [])

    def test_unreadable_transform_does_not_issue_blind_commands(self):
        _, commands = self.run_events([(0, "change"), (10, "stop")],
                                      [output(rotation=None)])
        self.assertEqual(len(commands), 1)

    def test_query_failure_and_next_event_are_nonfatal(self):
        _, commands = self.run_events(
            [(0, "change"), (4, "change"), (10, "stop")],
            [subprocess.TimeoutExpired("wlr-randr", 3), output(rotation="normal")])
        self.assertEqual(len([cmd for _, cmd in commands if len(cmd) > 1]), 1)

    def test_rejected_correction_rate_limited(self):
        calls = []

        def run(args, **kwargs):
            if len(args) == 1:
                return Mock(stdout=output(rotation="normal"))
            calls.append(args)
            raise subprocess.CalledProcessError(1, args)

        with patch.object(display.subprocess, "run", side_effect=run):
            for now in (0, 4, 8, 12, 16):
                self.clock.now = now
                self.reconciler.check()
        self.assertEqual(len(calls), 3)

    def test_listener_reconnects_after_disconnection(self):
        first = Mock()
        first.__enter__ = Mock(return_value=first)
        first.__exit__ = Mock(return_value=False)
        first.wait.side_effect = OSError("compositor disconnected")
        second = Mock()
        second.__enter__ = Mock(return_value=second)
        second.__exit__ = Mock(return_value=False)
        second.wait.return_value = "stop"
        factory = Mock(side_effect=[first, second])
        with patch.object(display.os.path, "isfile", return_value=True):
            display.watch_rotation(self.clock, object(), self.saved,
                                   source_factory=factory, clock=self.clock.clock)
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(self.clock.now, 1)

    def test_missing_protocol_does_not_retry_or_block_browser(self):
        factory = Mock(side_effect=display.UnsupportedOutputEvents("not supported"))
        with patch.object(display.os.path, "isfile", return_value=True):
            display.watch_rotation(self.clock, object(), self.saved,
                                   source_factory=factory, clock=self.clock.clock)
        factory.assert_called_once()
        self.assertEqual(self.clock.now, 0)


if __name__ == "__main__":
    unittest.main()
