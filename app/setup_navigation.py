"""Local setup navigation liveness and bounded, boot-local recovery.

The setup page already reloads every eight seconds. Two requests for the same
random launch ID, separated in time, are evidence that Chromium has loaded the
document and is processing that reload cycle (not proof of physical rendering).
No browser debugger, extra listener, persistent state, or privileged action.
"""
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SETUP_URL = "http://127.0.0.1:8765/setup"
HTTP_WAIT_SECONDS = 60
NAVIGATION_WAIT_SECONDS = 45
MIN_RELOAD_INTERVAL = 4
OBSERVATION_TTL = 120
MAX_OBSERVATIONS = 32
TOKEN = re.compile(r"[0-9a-f]{32}")


def valid_token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


class NavigationTracker:
    """In-memory observations, bounded and safe for Gunicorn's threads."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.observations = {}
        self.lock = threading.Lock()

    def _prune(self, now):
        for token, (_, last) in list(self.observations.items()):
            if now - last >= OBSERVATION_TTL:
                del self.observations[token]

    def observe(self, token):
        if not valid_token(token):
            return
        with self.lock:
            now = self.clock()
            self._prune(now)
            first, _ = self.observations.pop(token, (now, now))
            self.observations[token] = (first, now)
            while len(self.observations) > MAX_OBSERVATIONS:
                self.observations.pop(next(iter(self.observations)))

    def confirmed(self, token):
        if not valid_token(token):
            return False
        with self.lock:
            self._prune(self.clock())
            first, last = self.observations.get(token, (0, 0))
            return last - first >= MIN_RELOAD_INTERVAL


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The loopback readiness check must never follow an unexpected redirect.
        return None


def loopback_status(url, timeout):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(url, timeout=timeout) as response:
        return response.status if response.geturl() == url else None


def wait_for_status(url, expected, timeout, process=None, *,
                    status=loopback_status, clock=time.monotonic, sleep=time.sleep):
    """Poll a bounded local HTTP check; abort early if Chromium exits."""
    deadline = clock() + timeout
    while True:
        if process is not None and process.poll() is not None:
            return False
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        try:
            if status(url, min(2, remaining)) == expected:
                return True
        except (OSError, urllib.error.URLError, ValueError):
            pass
        remaining = deadline - clock()
        if remaining > 0:
            sleep(min(1, remaining))


def claim_setup_retry(runtime=None):
    """Claim at most one recovery attempt per boot-local kiosk runtime.

    Fail safely if the marker cannot be created. Never delete it here: a
    systemd service restart must not reset the recovery budget.
    """
    root = Path(runtime if runtime is not None else
                os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    marker = root / "spaceland-kiosk-setup-retry"
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError:
        return False
    os.close(fd)
    return True
