"""Apply the configured Wayland output rotation as the kiosk user."""
import os
import re
import subprocess
import time

from common import validate_rotation

WLR_RANDR = "/usr/bin/wlr-randr"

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
