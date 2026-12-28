"""Apply the configured Wayland output rotation as the kiosk user."""
import os
import re
import subprocess
import time

from common import validate_rotation

WLR_RANDR = "/usr/bin/wlr-randr"
ROTATION_VERIFY_SECONDS = 60
ROTATION_VERIFY_INTERVAL = 3
ROTATION_VERIFY_MAX_CORRECTIONS = 3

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


def watch_rotation(rotation, stop, current_rotation, *,
                   duration=ROTATION_VERIFY_SECONDS,
                   interval=ROTATION_VERIFY_INTERVAL,
                   max_corrections=ROTATION_VERIFY_MAX_CORRECTIONS,
                   clock=time.monotonic):
    """Watch for a late compositor/output change without delaying Chromium.

    Correct observed mismatches only, for a bounded startup window. Stop if
    the saved setting changes, Chromium exits, or another output manager
    repeatedly overrides the requested transform.
    """
    rotation = normalized_rotation(rotation)
    if not os.path.isfile(WLR_RANDR):
        return
    deadline = clock() + duration
    corrections = 0
    observed = False
    env = {**os.environ, "LC_ALL": "C"}
    while not stop.is_set():
        remaining = deadline - clock()
        if remaining <= 0 or stop.wait(min(interval, remaining)):
            break
        if clock() >= deadline:
            break
        try:
            if normalized_rotation(current_rotation()) != rotation:
                print("Startup orientation verification stopped: saved rotation changed.", flush=True)
                return
            result = subprocess.run([WLR_RANDR], capture_output=True, text=True,
                                    env=env, timeout=3, check=True)
            outputs = enabled_output_transforms(result.stdout)
            observed = observed or any(t is not None for t in outputs.values())
            mismatches = {name: transform for name, transform in outputs.items()
                          if transform is not None and transform != rotation}
            if not mismatches or stop.is_set():
                continue
            if corrections >= max_corrections:
                print("Startup orientation verification reached its correction limit; "
                      "leaving the desktop running.", flush=True)
                return
            # Recheck in case a dashboard operation changed settings while
            # wlr-randr was querying output state.
            if normalized_rotation(current_rotation()) != rotation:
                print("Startup orientation verification stopped: saved rotation changed.", flush=True)
                return
            args = [WLR_RANDR]
            for name in mismatches:
                args.extend(["--output", name, "--transform", rotation])
            corrections += 1
            print("Display rotation changed after startup: "
                  + ", ".join(f"{name}={transform}" for name, transform in mismatches.items())
                  + f"; restoring {rotation}.", flush=True)
            subprocess.run(args, capture_output=True, text=True,
                           env=env, timeout=3, check=True)
            print(f"Display rotation reapplied: {rotation} ({', '.join(mismatches)})", flush=True)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            # Missing/disconnected outputs or a rejected transform must not
            # prevent Chromium from operating.
            if corrections and corrections >= max_corrections:
                print(f"Startup orientation correction limit reached: {exc}", flush=True)
                return
    if stop.is_set():
        return
    if corrections:
        print(f"Startup orientation verification ended after {corrections} correction attempt(s).",
              flush=True)
    elif observed:
        print("Startup orientation verification complete; no correction needed.", flush=True)
    else:
        print("Startup orientation verification ended without a readable enabled output.", flush=True)
