"""Launch Chromium as the ordinary kiosk user with its persistent profile."""
import os
import secrets
import subprocess
from pathlib import Path

from common import CONFIG, read_json, validate_url
from display import apply_rotation
from setup_navigation import (HTTP_WAIT_SECONDS, NAVIGATION_WAIT_SECONDS,
                              SETUP_URL, claim_setup_retry, wait_for_status)


def settings():
    target = None
    rotation = "normal"
    try:
        cfg = read_json(CONFIG, {"url": None})
        rotation = cfg.get("rotation", "normal")
        target = validate_url(cfg.get("url") or "")
    except Exception:
        pass
    return target, rotation


def chromium_args(profile, target):
    return [
        "/usr/bin/chromium", "--ozone-platform=wayland", "--kiosk", "--no-first-run",
        "--no-default-browser-check", "--noerrdialogs", "--password-store=basic",
        f"--user-data-dir={profile}", target,
    ]


def run_setup(profile, rotation="normal"):
    for attempt in range(2):
        # The graphical session and system web service start independently.
        # Never start Chromium on the setup URL before loopback HTTP is ready.
        print("Waiting for local setup HTTP 200.", flush=True)
        if not wait_for_status(SETUP_URL, 200, HTTP_WAIT_SECONDS):
            print("Local setup readiness timed out; Chromium was not started.", flush=True)
            return 1
        print("Local setup HTTP 200 confirmed.", flush=True)
        apply_rotation(rotation)
        print("Launching setup Chromium.", flush=True)
        token = secrets.token_hex(16)
        browser = subprocess.Popen(chromium_args(profile, f"{SETUP_URL}?launch={token}"))
        if wait_for_status(f"{SETUP_URL}?probe={token}", 204,
                           NAVIGATION_WAIT_SECONDS, process=browser):
            print("Setup navigation and automatic reload observed.", flush=True)
            return browser.wait()
        if browser.poll() is not None:
            print("Chromium exited before setup navigation was confirmed.", flush=True)
            return browser.returncode
        if attempt or settings()[0] is not None or not claim_setup_retry():
            print("Setup navigation not confirmed; leaving Chromium running.", flush=True)
            return browser.wait()
        # One clean Chromium restart while the systemd display service stays
        # active. This also avoids interrupting signed-update health checks.
        # The runtime marker survives service restarts, preventing a reset of
        # the recovery budget. Never remove or recreate the browser profile.
        print("Setup navigation not confirmed; restarting Chromium once.", flush=True)
        browser.terminate()
        try:
            browser.wait(timeout=10)
        except subprocess.TimeoutExpired:
            # Do not launch another browser into an occupied persistent profile.
            print("Chromium did not exit promptly; systemd will stop the service.", flush=True)
            return 1
        target, rotation = settings()
        if target:
            apply_rotation(rotation)
            os.execv("/usr/bin/chromium", chromium_args(profile, target))
    return 1  # The loop always returns on the second attempt.


def main():
    profile = Path.home() / ".local/share/spaceland-kiosk/chromium"
    profile.mkdir(parents=True, exist_ok=True)
    target, rotation = settings()
    if target:
        apply_rotation(rotation)
        # Configured displays remain independent of local web readiness and
        # receive no automatic setup restart or injected keyboard input.
        os.execv("/usr/bin/chromium", chromium_args(profile, target))
    return run_setup(profile, rotation)


if __name__ == "__main__":
    raise SystemExit(main())
