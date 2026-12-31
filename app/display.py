"""Apply the configured Wayland output rotation as the kiosk user."""
import os
import re
import subprocess
import time
from collections import deque

from common import validate_rotation
from output_events import OutputEvents, UnsupportedOutputEvents

WLR_RANDR = "/usr/bin/wlr-randr"
SETTLE_SECONDS = 2
MAX_SETTLE_SECONDS = 5
CORRECTION_WINDOW = 60
MAX_CORRECTIONS = 3

def enabled_outputs(text):
    """Trixie wlr-randr text format; return enabled output names only."""
    names = []
    name = None
    for line in text.splitlines():
        if line and not line[0].isspace():
            match = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.:-]*)(?:\s|$)", line)
            name = match.group(1) if match else None
        elif name and line.strip() == "Enabled: yes":
            names.append(name)
            name = None
    return names

def apply_rotation(rotation):
    """A bounded retry accommodates outputs initializing at graphical login.

    Do not prevent Chromium from starting if there is no connected display
    or the compositor rejects the change.
    """
    try:
        rotation = validate_rotation(rotation)
    except ValueError:
        print("Invalid saved display rotation; using normal.", flush=True)
        rotation = "normal"
    if not os.path.isfile(WLR_RANDR):
        print("Display rotation unavailable: wlr-randr is not installed.", flush=True)
        return False
    env = {**os.environ, "LC_ALL": "C"}
    for attempt in range(3):
        try:
            result = subprocess.run([WLR_RANDR], capture_output=True, text=True,
                                    env=env, timeout=3, check=True)
            names = enabled_outputs(result.stdout)
            if not names:
                raise ValueError("No enabled Wayland output found")
            args = [WLR_RANDR]
            for name in names:
                args.extend(["--output", name, "--transform", rotation])
            subprocess.run(args, capture_output=True, text=True, env=env,
                           timeout=3, check=True)
            print(f"Display rotation applied: {rotation} ({', '.join(names)})", flush=True)
            return True
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            if attempt == 2:
                print(f"Display rotation not applied ({rotation}): {exc}. Chromium will still start.", flush=True)
                return False
            time.sleep(1)


def enabled_output_transforms(text):
    """Read current transforms for enabled outputs, never guess missing values."""
    outputs = {}
    name, enabled, transform = None, False, None
    for line in text.splitlines():
        if line and not line[0].isspace():
            if name and enabled:
                outputs[name] = transform
            match = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.:-]*)(?:\s|$)", line)
            name = match.group(1) if match else None
            enabled, transform = False, None
        elif name:
            field = line.strip()
            if field == "Enabled: yes":
                enabled = True
            elif field.startswith("Transform:"):
                transform = field.split(":", 1)[1].strip() or None
    if name and enabled:
        outputs[name] = transform
    return outputs


def normalized_rotation(value):
    try:
        return validate_rotation(value)
    except ValueError:
        return "normal"


class RotationReconciler:
    """Compare only after an output event; bound conflicts with another manager."""

    def __init__(self, stop, current_rotation, clock=time.monotonic):
        self.stop = stop
        self.current_rotation = current_rotation
        self.clock = clock
        self.attempts = deque()
        self.suppressed = False
        self.env = {**os.environ, "LC_ALL": "C"}

    def check(self):
        if self.stop.is_set():
            return
        try:
            rotation = normalized_rotation(self.current_rotation())
            result = subprocess.run([WLR_RANDR], capture_output=True, text=True,
                                    env=self.env, timeout=3, check=True)
            outputs = enabled_output_transforms(result.stdout)
            mismatches = {name: transform for name, transform in outputs.items()
                          if transform is not None and transform != rotation}
            if not mismatches or self.stop.is_set():
                return
            # Do not apply an old value if the administrator changed it
            # while the compositor was being queried.
            if normalized_rotation(self.current_rotation()) != rotation or self.stop.is_set():
                return
            now = self.clock()
            while self.attempts and now - self.attempts[0] >= CORRECTION_WINDOW:
                self.attempts.popleft()
            if len(self.attempts) >= MAX_CORRECTIONS:
                if not self.suppressed:
                    print("Display orientation correction rate limit reached; "
                          "waiting for a later display event.", flush=True)
                    self.suppressed = True
                return
            self.suppressed = False
            args = [WLR_RANDR]
            for name in mismatches:
                args.extend(["--output", name, "--transform", rotation])
            self.attempts.append(now)
            print("Display configuration changed: "
                  + ", ".join(f"{name}={transform}" for name, transform in mismatches.items())
                  + f"; restoring {rotation}.", flush=True)
            subprocess.run(args, capture_output=True, text=True,
                           env=self.env, timeout=3, check=True)
            print(f"Display rotation reapplied: {rotation} ({', '.join(mismatches)})",
                  flush=True)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            print(f"Display orientation check unsuccessful: {exc}; leaving Chromium running.",
                  flush=True)


def watch_events(source, reconcile, stop, *, clock=time.monotonic,
                 settle=SETTLE_SECONDS, max_settle=MAX_SETTLE_SECONDS):
    """Debounce event bursts; an idle output connection waits indefinitely."""
    deadline = first = None
    while not stop.is_set():
        now = clock()
        if deadline is not None and now >= deadline:
            deadline = first = None
            reconcile()
            continue
        event = source.wait(None if deadline is None else deadline - now)
        if event == "stop" or stop.is_set():
            return
        if event == "change":
            now = clock()
            if first is None:
                first = now
            deadline = min(now + settle, first + max_settle)


def watch_rotation(stop, wake, current_rotation, *, source_factory=OutputEvents,
                   clock=time.monotonic):
    """Subscribe for the browser's lifetime. Never periodically query outputs.

    A later compositor reconnection gets a new initial snapshot. Retry only a
    broken event connection with bounded backoff, not the display itself.
    """
    if not os.path.isfile(WLR_RANDR):
        return
    reconciler = RotationReconciler(stop, current_rotation, clock)
    delay = 1
    while not stop.is_set():
        connected_at = clock()
        try:
            with source_factory(wake) as source:
                print("Listening for Wayland display configuration events.", flush=True)
                watch_events(source, reconciler.check, stop, clock=clock)
                return
        except UnsupportedOutputEvents as exc:
            print(f"Display orientation events unavailable: {exc}; leaving Chromium running.",
                  flush=True)
            return
        except OSError as exc:
            if stop.is_set():
                return
            if clock() - connected_at >= 60:
                delay = 1
            print(f"Display event connection lost: {exc}; retrying in {delay}s.", flush=True)
            if stop.wait(delay):
                return
            delay = min(30, delay * 2)
