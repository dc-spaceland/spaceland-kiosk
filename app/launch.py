"""Launch Chromium as the ordinary kiosk user with its persistent profile."""
import secrets
import signal
import socket
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

from common import CONFIG, read_json, validate_url
from display import apply_rotation, watch_rotation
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


@contextmanager
def chromium_session(profile, target, rotation):
    apply_rotation(rotation)
    browser = subprocess.Popen(chromium_args(profile, target))
    stop = threading.Event()
    wake_read = wake_write = monitor = None
    try:
        wake_read, wake_write = socket.socketpair()
        monitor = threading.Thread(
            target=watch_rotation, args=(stop, wake_read, lambda: settings()[1]),
            name="display-orientation-events", daemon=True)
        monitor.start()
    except (OSError, RuntimeError) as exc:
        # A listener initialization failure must not keep the display down.
        print(f"Display event listener unavailable: {exc}; leaving Chromium running.",
              flush=True)
        for wake in (wake_read, wake_write):
            if wake is not None:
                wake.close()
        monitor = None
    # systemd normally stops the entire service cgroup. Also forward a
    # shutdown to Chromium if its desktop integration uses a separate scope.
    def on_term(signum, _frame):
        raise SystemExit(128 + signum)
    previous = signal.signal(signal.SIGTERM, on_term)
    try:
        yield browser
    except (SystemExit, KeyboardInterrupt):
        if browser.poll() is None:
            try:
                browser.terminate()
            except OSError:
                pass
        raise
    finally:
        signal.signal(signal.SIGTERM, previous)
        stop.set()
        # Wake a blocked Wayland listener immediately. If a check is already
        # in progress, its query and apply subprocesses are each bounded.
        if monitor is not None:
            try:
                wake_write.send(b"\0")
            except OSError:
                pass
            monitor.join(timeout=7)
            wake_read.close()
            wake_write.close()


def run_configured(profile, target, rotation):
    # Configured pages remain independent of local HTTP readiness and never
    # receive setup-navigation recovery. Rotation is reconciled on display events.
    with chromium_session(profile, target, rotation) as browser:
        return browser.wait()


def run_setup(profile, rotation="normal"):
    for attempt in range(2):
        # The graphical session and system web service start independently.
        # Never start Chromium on the setup URL before loopback HTTP is ready.
        print("Waiting for local setup HTTP 200.", flush=True)
        if not wait_for_status(SETUP_URL, 200, HTTP_WAIT_SECONDS):
            print("Local setup readiness timed out; Chromium was not started.", flush=True)
            return 1
        print("Local setup HTTP 200 confirmed.", flush=True)
        print("Launching setup Chromium.", flush=True)
        token = secrets.token_hex(16)
        with chromium_session(profile, f"{SETUP_URL}?launch={token}", rotation) as browser:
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
            # One clean Chromium restart while the systemd display service
            # stays active. Never remove or recreate the browser profile.
            print("Setup navigation not confirmed; restarting Chromium once.", flush=True)
            browser.terminate()
            try:
                browser.wait(timeout=10)
            except subprocess.TimeoutExpired:
                print("Chromium did not exit promptly; systemd will stop the service.", flush=True)
                return 1
        target, rotation = settings()
        if target:
            return run_configured(profile, target, rotation)
    return 1  # The loop always returns on the second attempt.


def main():
    profile = Path.home() / ".local/share/spaceland-kiosk/chromium"
    profile.mkdir(parents=True, exist_ok=True)
    target, rotation = settings()
    if target:
        return run_configured(profile, target, rotation)
    return run_setup(profile, rotation)


if __name__ == "__main__":
    raise SystemExit(main())
