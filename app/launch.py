"""Launch Chromium as the ordinary kiosk user with its persistent profile."""
import os, socket, time, urllib.request, urllib.error
from pathlib import Path
from common import CONFIG, read_json, validate_url
from display import apply_rotation
profile=Path.home()/".local/share/spaceland-kiosk/chromium"
profile.mkdir(parents=True,exist_ok=True)
target=None
rotation="normal"
try:
    cfg=read_json(CONFIG,{"url":None})
    rotation=cfg.get("rotation","normal")
    target=validate_url(cfg.get("url") or "")
except Exception:
    pass
if not target:
    target="http://127.0.0.1:8765/setup"
    # The graphical session and system HTTPS service start independently.
    for _ in range(15):
        try:
            with urllib.request.urlopen(target,timeout=1) as r:
                if r.status==200: break
        except (OSError,urllib.error.URLError):
            time.sleep(1)
apply_rotation(rotation)
os.execv("/usr/bin/chromium",[
    "/usr/bin/chromium","--ozone-platform=wayland","--kiosk","--no-first-run",
    "--no-default-browser-check","--noerrdialogs","--password-store=basic",
    f"--user-data-dir={profile}",target])
