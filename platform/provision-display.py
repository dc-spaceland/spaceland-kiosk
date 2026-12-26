"""Unprivileged display gate. Launch signed application only after initialization."""
import html
import ipaddress
import os
import socket
import stat
import subprocess
import time
from pathlib import Path

READY = Path("/run/spaceland-kiosk-ready")
LAUNCH = "/opt/spaceland-kiosk/current/app/launch.py"


def provisioned(path=READY):
    try:
        st = path.lstat()
        return (stat.S_ISREG(st.st_mode) and st.st_uid == 0
                and not st.st_mode & 0o022 and path.read_bytes() == b"ready\n")
    except OSError:
        return False


def init_failed():
    try:
        return subprocess.run(
            ["/usr/bin/systemctl", "is-failed", "--quiet", "spaceland-kiosk-init.service"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def wait_for_provisioning(timeout=180):
    """Wait in the user service, never in the graphical system service."""
    if provisioned():
        return True
    print("Waiting for device initialization before opening Chromium.", flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if provisioned():
            return True
        if init_failed():
            return False
        time.sleep(1)
    return provisioned()


def address_list():
    import psutil
    ips = set()
    for addrs in psutil.net_if_addrs().values():
        for addr in addrs:
            if addr.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            try:
                ip = ipaddress.ip_address(addr.address.split("%")[0])
                if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                    ips.add(str(ip))
            except ValueError:
                pass
    return ", ".join(sorted(ips)) or "No network address yet"


def error_page(host, addresses):
    return """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kiosk provisioning incomplete</title><style>
*{box-sizing:border-box}body{margin:0;background:#111c28;color:#eef3fa;font:24px system-ui,sans-serif;min-height:100vh;display:grid;place-items:center;padding:5vw}
main{max-width:900px;border-left:5px solid #e74949;padding:32px 44px;background:#1b2b3b}
h1{font-size:clamp(32px,5vw,58px);margin:0 0 20px}p{line-height:1.5}
address,code{font-style:normal;overflow-wrap:anywhere;color:#8ccaff}small{color:#b9c9da}
</style></head><body><main><h1>Provisioning incomplete</h1>
<p>This kiosk is not ready for use. Administration is disabled until provisioning succeeds.</p>
<p>Hostname: <strong>""" + html.escape(host) + """</strong><br>
Network: <address>""" + html.escape(addresses) + """</address></p>
<p>Check the hostname and pi account configured in Raspberry Pi Imager.</p>
<small>For troubleshooting, use an authorized local or SSH session and inspect the journal for spaceland-kiosk-init.service.</small>
</main></body></html>"""


def main():
    if wait_for_provisioning():
        os.execv("/usr/bin/python3", ["/usr/bin/python3", LAUNCH])
    # Use a disposable profile in the user runtime directory, not the normal
    # kiosk's cookies, preferences or singleton lock. No web server required.
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    directory = runtime / "spaceland-kiosk-provision-error"
    directory.mkdir(mode=0o700, exist_ok=True)
    page = directory / "index.html"
    page.write_text(error_page(socket.gethostname(), address_list()), encoding="utf-8")
    print("Provisioning incomplete; displaying local error page.", flush=True)
    os.execv("/usr/bin/chromium", ["/usr/bin/chromium", "--ozone-platform=wayland",
               "--kiosk", "--no-first-run", "--no-default-browser-check", "--noerrdialogs",
               "--password-store=basic", f"--user-data-dir={directory / 'profile'}", page.as_uri()])


if __name__ == "__main__":
    main()
