"""One-shot privileged hostname change, run by the existing delayed reboot timer.

Runs outside the request broker's read-only /etc sandbox. Only the fixed,
validated hostname argument is accepted. No remote commands or persistent
additional services. The existing TLS private key is retained.
"""
import fcntl
import ipaddress
import os
import pwd
import socket
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from common import STATE, RENAME, LOCK, atomic_json, hostname_aliases, validate_hostname
from control import SERVICE, kioskctl

HOSTS = Path("/etc/hosts")
CERT = Path("/etc/spaceland-kiosk/tls/server.crt")
KEY = CERT.with_name("server.key")
FINGERPRINT = STATE / "certificate-fingerprint"
NM = "/usr/bin/nmcli"
HOSTNAMECTL = "/usr/bin/hostnamectl"
OPENSSL = "/usr/bin/openssl"
DHCP_FIELDS = ("ipv4.dhcp-send-hostname", "ipv4.dhcp-hostname", "ipv4.dhcp-fqdn")

def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True,
                          timeout=15, env={**os.environ, "LC_ALL": "C"}).stdout

def update_hosts(text, old, new):
    """Preserve unrelated mappings and replace the Debian local host entry."""
    old_short = old.lower().split(".", 1)[0]
    lines = []
    found = False
    for line in text.splitlines(keepends=True):
        body, sep, comment = line.rstrip("\r\n").partition("#")
        parts = body.split()
        if parts and parts[0] == "127.0.1.1":
            if not found:
                aliases = []
                for name in parts[1:]:
                    lower = name.lower().rstrip(".")
                    if lower == old_short:
                        continue
                    if lower.startswith(old_short + "."):
                        name = new + name[len(old_short):]
                    if name.lower() != new and name not in aliases:
                        aliases.append(name)
                parts = ["127.0.1.1", new, *aliases]
                found = True
            else:
                parts = [parts[0], *[alias for alias in parts[1:]
                         if alias.lower() != old_short and not alias.lower().startswith(old_short + ".")]]
            line = ("\t".join(parts[:2]) + (" " + " ".join(parts[2:]) if len(parts) > 2 else "")) if len(parts)>1 else ""
            if sep:
                line += ("  " if line else "") + "#" + comment
            if line:
                line += "\n"
        lines.append(line)
    result = "".join(lines)
    if not found:
        result = result.rstrip("\n") + f"\n127.0.1.1\t{new}\n"
    return result

def replace_file(path, data):
    """Atomic root-owned replacement with the original permissions."""
    st = path.stat()
    fd, temp = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            os.fchmod(file.fileno(), stat.S_IMODE(st.st_mode))
            os.fchown(file.fileno(), st.st_uid, st.st_gid)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def dhcp_profiles():
    """Snapshot only saved Ethernet/Wi-Fi profiles using DHCPv4."""
    rows = run(NM, "-t", "-f", "UUID,TYPE", "connection", "show")
    for row in rows.splitlines():
        ident, _, kind = row.partition(":")
        if kind not in ("ethernet", "wifi", "802-3-ethernet", "802-11-wireless"):
            continue
        ident = str(uuid.UUID(ident))
        if run(NM, "-g", "ipv4.method", "connection", "show", "uuid", ident).strip() != "auto":
            continue
        values = [run(NM, "-g", field, "--escape", "no", "connection", "show", "uuid", ident).rstrip("\n")
                  for field in DHCP_FIELDS]
        # nmcli's ternary values may be shown as 'default', '-1 (default)',
        # or 'yes'/'no'; reset to equivalent accepted input on rollback.
        send = values[0].split()[0] if values[0].split() else "default"
        send = {"-1": "default", "0": "no", "1": "yes", "--": "default"}.get(send, send)
        if send not in ("yes", "no", "default", "true", "false"):
            raise ValueError("Unsupported DHCP hostname-send setting.")
        yield ident, (send, *(v if v != "--" else "" for v in values[1:]))

def modify_profile(ident, values):
    args = [NM, "--wait", "10", "connection", "modify", "uuid", ident]
    for field, value in zip(DHCP_FIELDS, values):
        args.extend([field, value])
    run(*args)

def certificate_san(new):
    import psutil
    names = hostname_aliases(new)
    if not names:
        raise ValueError("Cannot construct certificate names.")
    ips = set()
    for addrs in psutil.net_if_addrs().values():
        for addr in addrs:
            if addr.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            ip = ipaddress.ip_address(addr.address.split("%")[0])
            if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                ips.add(str(ip))
    return ",".join(["DNS:" + n for n in sorted(names)] + ["IP:" + ip for ip in sorted(ips)])

def stop_display_for_rename():
    """Quiesce Chromium while the current hostname still owns its profile."""
    kioskctl("stop", SERVICE, timeout=105)
    account = pwd.getpwnam("kiosk")
    processes = subprocess.run(
        ["/usr/bin/pgrep", "-u", str(account.pw_uid), "-x", "chromium"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    if processes.returncode != 1:
        raise RuntimeError("Cannot confirm Chromium has stopped; profile locks left intact.")
    # The service is stopped and no Chromium process for the display user
    # remains. Unlink only the three singleton entries, as the kiosk user,
    # never the profile, cookies, or symlink targets.
    profile = Path(account.pw_dir) / ".local/share/spaceland-kiosk/chromium"
    run("/usr/sbin/runuser", "-u", "kiosk", "--", "/usr/bin/rm", "-f", "--",
        *(str(profile / name) for name in ("SingletonLock", "SingletonSocket", "SingletonCookie")))

def request_reboot():
    run("/usr/bin/systemctl", "--no-block", "reboot")

def change(new):
    new = validate_hostname(new)
    old = run(HOSTNAMECTL, "--static").strip()
    info = {"previous": old, "hostname": new}
    def state(value, message):
        atomic_json(RENAME, {**info, "state": value, "message": message})
    state("running", "Applying hostname, DHCP settings, and certificate.")
    # Capture the original state before changing anything. Keep a rollback
    # list so a failed operation never intentionally reboots a partial rename.
    undo = []
    try:
        if not old:
            raise ValueError("Static hostname missing.")
        originals = {p: p.read_bytes() for p in (HOSTS, CERT, FINGERPRINT)}
        profiles = list(dhcp_profiles())
        with tempfile.TemporaryDirectory(prefix="spaceland-rename-") as directory:
            cert = Path(directory) / "server.crt"
            run(OPENSSL, "req", "-new", "-x509", "-key", str(KEY), "-days", "365",
                "-sha256", "-subj", "/CN=" + new, "-addext", "subjectAltName=" + certificate_san(new),
                "-out", str(cert))
            fingerprint = run(OPENSSL, "x509", "-in", str(cert), "-noout",
                              "-fingerprint", "-sha256").encode()
            # Stop before modifying the hostname, so Chromium can release
            # its old hostname/PID lock. Restore the display last on failure.
            undo.append(lambda: kioskctl("--no-block", "start", SERVICE))
            stop_display_for_rename()
            for ident, values in profiles:
                if values != ("yes", "", ""):
                    undo.append(lambda ident=ident, values=values: modify_profile(ident, values))
                    # Empty override uses the current persistent hostname for leases.
                    modify_profile(ident, ("yes", "", ""))
            for path, data in ((HOSTS, update_hosts(originals[HOSTS].decode(), old, new).encode()),
                               (CERT, cert.read_bytes()), (FINGERPRINT, fingerprint)):
                undo.append(lambda path=path: replace_file(path, originals[path]))
                replace_file(path, data)
            run("/usr/sbin/nginx", "-t")
            undo.append(lambda: run(HOSTNAMECTL, "--static", "--transient", "hostname", old))
            run(HOSTNAMECTL, "--static", "--transient", "hostname", new)
            if run(HOSTNAMECTL, "--static").strip() != new:
                raise ValueError("Hostname verification failed.")
            state("succeeded", f"Hostname changed to {new}. Verify DHCP/DNS registration after reboot and check the new certificate fingerprint.")
            request_reboot()
        return 0
    except Exception as exc:
        print(f"Hostname change failed: {type(exc).__name__}: {exc}", flush=True)
        restored = True
        for restore in reversed(undo):
            try:
                restore()
            except Exception as error:
                restored = False
                print(f"Rollback step failed: {type(error).__name__}: {error}", flush=True)
        state("failed", "Hostname change failed; previous settings restored. Check the journal." if restored
              else "Hostname change failed; rollback incomplete. Use SSH to inspect the device before rebooting.")
        return 1

def main():
    if len(sys.argv) != 2 or os.geteuid() != 0:
        raise SystemExit("Expected root and one hostname.")
    with open(LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return change(sys.argv[1])

if __name__ == "__main__":
    raise SystemExit(main())
