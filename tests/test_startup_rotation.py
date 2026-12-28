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


class StartupRotationTests(unittest.TestCase):
    def setUp(self):
        binary = patch.object(display.os.path, "isfile", return_value=True)
        binary.start()
        self.addCleanup(binary.stop)
        self.clock = ClockAndStop()
        self.saved = Mock(return_value="270")

    def run_watch(self, responses, *, duration=12, interval=2, max_corrections=3):
        self.commands = []
        result_iter = iter(responses)
        last = responses[-1]

        def run(args, **kwargs):
            self.commands.append(args)
            if len(args) == 1:
                return Mock(stdout=next(result_iter, last))
            return Mock(stdout="")

        with patch.object(display.subprocess, "run", side_effect=run):
            display.watch_rotation("270", self.clock, self.saved, duration=duration,
                                   interval=interval, max_corrections=max_corrections,
                                   clock=self.clock.clock)
        return [c for c in self.commands if len(c) > 1]

    def test_parser_ignores_disabled_output_and_does_not_guess_transform(self):
        text = output("HDMI-A-1", "270") + output("HDMI-A-2", "90", False)
        text += output("DP-1", None)
        self.assertEqual(display.enabled_output_transforms(text),
                         {"HDMI-A-1": "270", "DP-1": None})

    def test_correct_orientation_is_not_reapplied(self):
        self.assertEqual(self.run_watch([output(rotation="270")]), [])
        self.assertGreater(len(self.commands), 0)
        self.assertEqual(self.clock.now, 12)

    def test_late_override_reapplies_only_mismatched_output(self):
        correct = output(rotation="270") + output("DP-1", "270")
        changed = output(rotation="normal") + output("DP-1", "270")
        corrections = self.run_watch([correct, changed, correct])
        self.assertEqual(corrections, [[display.WLR_RANDR, "--output", "HDMI-A-1",
                                       "--transform", "270"]])

    def test_hotplugged_output_is_checked_during_startup(self):
        corrections = self.run_watch(["", output(rotation="normal"),
                                      output(rotation="270")])
        self.assertEqual(len(corrections), 1)

    def test_persistent_override_is_bounded(self):
        corrections = self.run_watch([output(rotation="normal")], duration=60)
        self.assertEqual(len(corrections), 3)
        self.assertLess(self.clock.now, 60)

    def test_changed_saved_setting_stops_watcher(self):
        self.saved.return_value = "90"
        self.assertEqual(self.run_watch([output(rotation="normal")]), [])
        self.assertEqual(self.commands, [])

    def test_stop_before_first_check_does_not_query_or_correct(self):
        self.clock.stopped = True
        self.assertEqual(self.run_watch([output(rotation="normal")]), [])
        self.assertEqual(self.commands, [])

    def test_unreadable_transform_does_not_issue_blind_commands(self):
        self.assertEqual(self.run_watch([output(rotation=None)]), [])

    def test_rejected_correction_is_bounded_and_nonfatal(self):
        def run(args, **kwargs):
            if len(args) == 1:
                return Mock(stdout=output(rotation="normal"))
            raise subprocess.CalledProcessError(1, args)
        with patch.object(display.subprocess, "run", side_effect=run) as cmd:
            display.watch_rotation("270", self.clock, self.saved, duration=60,
                                   interval=2, clock=self.clock.clock)
        self.assertEqual(sum(len(call.args[0]) > 1 for call in cmd.call_args_list), 3)


if __name__ == "__main__":
    unittest.main()
