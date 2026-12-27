"""Root-owned first-boot provisioning, independent of signed app releases.

check: read-only preflight on an existing kiosk.
adopt: record an already provisioned kiosk, without replacing settings or keys.
boot: initialize only an explicitly sealed image; otherwise require its marker.
display-check: prevent automatic graphical login to a privileged account.
Never log cloud-init inputs, local password hashes or private keys.
"""
import datetime
import fcntl
import grp
import ipaddress
import json
import os
import pwd
import re
import socket
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

STATE = Path("/var/lib/spaceland-kiosk")
CONFIG = STATE / "config.json"
WEB = STATE / "web"
TLS = Path("/etc/spaceland-kiosk/tls")
CERT = TLS / "server.crt"
KEY = TLS / "server.key"
FINGERPRINT = STATE / "certificate-fingerprint"
MARKER = STATE / "provisioned.json"
PENDING = STATE / "image-pending"
READY = Path("/run/spaceland-kiosk-ready")
LOCK = Path("/run/lock/spaceland-kiosk.lock")
MACHINE_ID = Path("/etc/machine-id")
LIGHTDM_CONFIG = Path("/etc/lightdm/lightdm.conf")
LIGHTDM_SEALED = Path("/etc/spaceland-kiosk/lightdm-sealed.conf")
SYSTEMCTL = "/usr/bin/systemctl"
NM = "/usr/bin/nmcli"
OPENSSL = "/usr/bin/openssl"
SEAL = b"spaceland-kiosk-image-v1\n"


class ProvisionError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ProvisionError(message)


def command(*args, timeout=15, allowed=(0,)):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, timeout=timeout,
                            env={**os.environ, "LC_ALL": "C"})
    if result.returncode not in allowed:
        # Never repeat inputs, stderr or outputs, which might include secrets.
        raise ProvisionError(f"{Path(args[0]).name} failed (exit {result.returncode}).")
    return result.stdout


def safe_path(path, directory=False, owner=0, private=False):
    st = path.lstat()
    require((stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode))
            and st.st_uid == owner and not st.st_mode & 0o022,
            f"Unexpected permissions or type: {path}")
    if private:
        require(not st.st_mode & 0o077, f"Permissions too broad: {path}")


def valid_hostname(name):
    return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name)
                and re.search(r"[a-z]", name)
                and name not in ("localhost", "localhost6", "raspberrypi",
                                 "kiosk-unconfigured", "spaceland-kiosk"))


def identity():
    machine = MACHINE_ID.read_text().strip()
    require(bool(re.fullmatch(r"[0-9a-f]{32}", machine)) and machine != "0" * 32,
            "Machine identity missing or invalid.")
    hostname = command("/usr/bin/hostnamectl", "--static").strip()
    require(valid_hostname(hostname), "Specify a unique kiosk hostname in Raspberry Pi Imager.")
    require(socket.gethostname().lower() == hostname, "Runtime hostname differs from static hostname.")
    return machine, hostname


def status_ok(result, info):
    return result in (0, 2) and info.get("status") == "done" and not info.get("errors")


def verify_cloud():
    result = subprocess.run(["/usr/bin/cloud-init", "status", "--format=json"],
                            capture_output=True, text=True, timeout=15)
    try:
        data = json.loads(result.stdout)
    except ValueError:
        raise ProvisionError("Cannot read Cloud-init completion status.") from None
    require(status_ok(result.returncode, data), "Cloud-init has not completed successfully.")
    fields = dict(line.split("=", 1) for line in command(
        SYSTEMCTL, "show", "cloud-final.service", "-p", "Result",
        "-p", "ExecMainStatus", "-p", "ActiveState").splitlines() if "=" in line)
    require(fields.get("Result") == "success" and fields.get("ExecMainStatus") == "0"
            and fields.get("ActiveState") == "active", "Cloud-init final service did not complete.")
    print("PASS: Cloud-init completed (recoverable warnings are permitted).", flush=True)


def verify_accounts():
    pi, kiosk, web = [pwd.getpwnam(n) for n in ("pi", "kiosk", "sk-web")]
    require(len({pi.pw_uid, kiosk.pw_uid, web.pw_uid, 0}) == 4,
            "Administrator, display and web accounts must be distinct.")
    pi_groups = set(os.getgrouplist("pi", pi.pw_gid))
    require(grp.getgrnam("sudo").gr_gid in pi_groups, "pi is not in the sudo group.")
    privileged = {g.gr_gid for g in grp.getgrall() if g.gr_name in ("sudo", "root", "shadow", "adm")}
    for account in (kiosk, web):
        require(not privileged.intersection(os.getgrouplist(account.pw_name, account.pw_gid)),
                f"{account.pw_name} unexpectedly has administrative group membership.")
    # passwd -S returns only password status, never the password or hash.
    for user, expected in (("pi", "P"), ("kiosk", "L")):
        status = command("/usr/bin/passwd", "-S", user).split()
        require(len(status) >= 2 and status[1] == expected,
                f"{user} account password status is not suitable for kiosk provisioning.")
    # Modern Raspberry Pi OS uses a crypt hash. Detect missing/locked/expired
    # passwords without printing the local shadow record.
    fields = command("/usr/bin/getent", "shadow", "pi").strip().split(":")
    require(len(fields) >= 8 and fields[1].startswith("$") and fields[2] not in ("", "0"),
            "Configure a usable, non-expired pi password in Imager.")
    today = (datetime.date.today() - datetime.date(1970, 1, 1)).days
    require(not fields[7] or int(fields[7]) < 0 or int(fields[7]) > today,
            "pi account has expired.")
    if fields[4] and int(fields[4]) >= 0:
        require(int(fields[2]) + int(fields[4]) >= today, "pi password has expired.")
    print("PASS: pi administrator has a usable password; kiosk account is locked.", flush=True)
    return kiosk, web


def safe_display_config(text):
    """LightDM --show-config prefixes settings with their source identifiers."""
    def values(key):
        return re.findall(r"^\s*(?:[A-Za-z]+\s+)?"+re.escape(key)+r"\s*=\s*([^\r\n]*)",
                          text, flags=re.MULTILINE)
    def only(key, expected):
        found = values(key)
        return bool(found) and all(v.strip() == expected for v in found)
    return (only("autologin-user", "kiosk") and only("user-session", "rpd-labwc")
            and only("autologin-session", "rpd-labwc"))


def restore_sealed_display_config():
    """Preserve kiosk-only autologin after Raspberry Pi's first-boot userconf."""
    if not PENDING.exists():
        return
    safe_path(PENDING, private=True)
    require(PENDING.read_bytes() == SEAL, "Invalid image seal.")
    safe_path(LIGHTDM_SEALED)
    safe_path(LIGHTDM_CONFIG)
    approved = LIGHTDM_SEALED.read_bytes()
    require(safe_display_config(approved.decode()),
            "Sealed LightDM configuration does not restrict autologin to kiosk.")
    if LIGHTDM_CONFIG.read_bytes() != approved:
        atomic_write(LIGHTDM_CONFIG, approved)
        print("PASS: restored kiosk-only graphical auto-login after OS user setup.", flush=True)


def verify_display():
    kiosk = pwd.getpwnam("kiosk")
    privileged = {g.gr_gid for g in grp.getgrall()
                  if g.gr_name in ("sudo", "root", "shadow", "adm")}
    require(kiosk.pw_uid != 0 and not privileged.intersection(
        os.getgrouplist("kiosk", kiosk.pw_gid)), "Display account has administrative privileges.")
    status = command("/usr/bin/passwd", "-S", "kiosk").split()
    require(len(status) >= 2 and status[1] == "L", "Display account is not password-locked.")
    # LightDM on Raspberry Pi OS may print its effective settings to stderr.
    result = subprocess.run(["/usr/sbin/lightdm", "--show-config"],
                            capture_output=True, text=True, timeout=15,
                            env={**os.environ, "LC_ALL": "C"})
    require(result.returncode == 0 and safe_display_config(result.stdout + "\n" + result.stderr),
            "LightDM must autologin only the kiosk account using rpd-labwc.")
    print("PASS: graphical auto-login is restricted to the kiosk account.", flush=True)


def dhcp_profiles():
    active = set(command(NM, "-g", "UUID", "connection", "show", "--active").splitlines())
    for line in command(NM, "-t", "-f", "UUID,TYPE", "connection", "show").splitlines():
        ident, _, kind = line.partition(":")
        if kind not in ("ethernet", "wifi", "802-3-ethernet", "802-11-wireless"):
            continue
        ident = str(uuid.UUID(ident))
        if command(NM, "-g", "ipv4.method", "connection", "show", "uuid", ident).strip() == "auto":
            yield ident, ident in active


def configure_dhcp(profiles):
    # Do not touch credentials, static addresses, gateways or DNS servers.
    for ident, active in profiles:
        command(NM, "--wait", "10", "connection", "modify", "uuid", ident,
                "ipv4.dhcp-send-hostname", "yes", "ipv4.dhcp-hostname", "", "ipv4.dhcp-fqdn", "")
    for ident, active in profiles:
        if active:
            try:
                command(NM, "--wait", "15", "connection", "up", "uuid", ident, timeout=20)
            except (ProvisionError, subprocess.TimeoutExpired):
                print("WARNING: DHCP reactivation did not finish; NetworkManager will manage connectivity.",
                      flush=True)


def dns_name(value):
    return len(value) <= 253 and all(re.fullmatch(
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in value.split("."))


def certificate_san(host, resolv_text, interfaces):
    names = {host, host + ".local"}
    for line in resolv_text.splitlines():
        fields = line.split("#", 1)[0].split(";", 1)[0].split()
        if fields and fields[0] in ("search", "domain"):
            for suffix in fields[1:]:
                name = host + "." + suffix.lower().rstrip(".")
                if dns_name(name):
                    names.add(name)
    ips = set()
    for addrs in interfaces.values():
        for addr in addrs:
            if addr.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            ip = ipaddress.ip_address(addr.address.split("%")[0])
            if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                ips.add(str(ip))
    return ",".join(["DNS:" + n for n in sorted(names)] + ["IP:" + i for i in sorted(ips)])


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, content, mode=0o644, uid=0, gid=0):
    fd, name = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            os.fchown(out.fileno(), uid, gid)
            os.fchmod(out.fileno(), mode)
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def fingerprint():
    return command(OPENSSL, "x509", "-in", str(CERT), "-noout", "-fingerprint", "-sha256").strip()


def verify_existing(kiosk, web):
    safe_path(STATE, directory=True)
    safe_path(CONFIG)
    require(CONFIG.stat().st_gid == kiosk.pw_gid, "Unexpected kiosk configuration group.")
    require(type(json.loads(CONFIG.read_text())) is dict, "Invalid existing kiosk configuration.")
    safe_path(WEB, directory=True, owner=web.pw_uid, private=True)
    safe_path(TLS, directory=True, private=True)
    safe_path(KEY, private=True)
    safe_path(CERT)
    safe_path(FINGERPRINT)
    require(command(OPENSSL, "x509", "-in", str(CERT), "-pubkey", "-noout") ==
            command(OPENSSL, "pkey", "-in", str(KEY), "-pubout"),
            "TLS certificate does not match its private key.")
    require(FINGERPRINT.read_text().strip() == fingerprint(), "TLS fingerprint mismatch.")
    print("PASS: existing configuration, web directory and TLS identity.", flush=True)


def grow_root_filesystem():
    """Expand partition 2 on the sealed 6-GiB image, then its ext4 filesystem."""
    root = Path(command("/usr/bin/findmnt", "-n", "-o", "SOURCE", "/").strip()).resolve()
    require(root.parent == Path("/dev") and root.is_block_device(),
            "Root filesystem is not a supported direct block partition.")
    number = (Path("/sys/class/block") / root.name / "partition").read_text().strip()
    parent = command("/usr/bin/lsblk", "-ndo", "PKNAME", str(root)).strip()
    require(number == "2" and re.fullmatch(r"[a-zA-Z0-9_-]+", parent) is not None,
            "Unexpected root partition layout.")
    disk = Path("/dev") / parent
    require(disk.is_block_device(), "Root disk is not available.")
    result = subprocess.run(["/usr/bin/growpart", str(disk), number],
                            capture_output=True, text=True, timeout=60,
                            env={**os.environ, "LC_ALL": "C"})
    require(result.returncode == 0 or (result.returncode == 1 and
            "NOCHANGE:" in result.stdout + result.stderr),
            "Root partition expansion failed. Check growpart on the device.")
    command("/usr/sbin/resize2fs", str(root), timeout=90)
    print("PASS: root filesystem expanded to the available card space.", flush=True)


def configure_hosts(host):
    path = Path("/etc/hosts")
    safe_path(path)
    lines = []
    for line in path.read_text().splitlines():
        if line.split("#", 1)[0].split()[:1] == ["127.0.1.1"]:
            continue
        lines.append(line)
    lines.append("127.0.1.1\t" + host)
    atomic_write(path, ("\n".join(lines) + "\n").encode())


def make_tls(host):
    import psutil
    TLS.mkdir(mode=0o700, exist_ok=True)
    safe_path(TLS, directory=True, private=True)
    try:
        resolv = Path("/etc/resolv.conf").read_text()
    except OSError:
        resolv = ""
    # Generate a new pair on an explicitly sealed image. On interrupted first
    # boot both files can be safely recreated before services are enabled.
    with tempfile.TemporaryDirectory(prefix=".new-", dir=TLS) as directory:
        cert, key = Path(directory) / "server.crt", Path(directory) / "server.key"
        command(OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-days", "365", "-sha256", "-subj", "/CN=" + host,
                "-addext", "subjectAltName=" + certificate_san(host, resolv, psutil.net_if_addrs()),
                "-keyout", str(key), "-out", str(cert), timeout=30)
        atomic_write(KEY, key.read_bytes(), 0o600)
        atomic_write(CERT, cert.read_bytes(), 0o644)
    atomic_write(FINGERPRINT, (fingerprint() + "\n").encode())


def record(machine, host):
    atomic_write(MARKER, (json.dumps({"schema": 1, "machine_id": machine,
                                    "initial_hostname": host}) + "\n").encode(), 0o600)


def verify_marker(machine):
    safe_path(MARKER, private=True)
    data = json.loads(MARKER.read_text())
    require(data.get("schema") == 1 and data.get("machine_id") == machine,
            "Provisioning marker belongs to a different machine. Use a properly sealed image.")


def preflight():
    verify_cloud()
    machine, host = identity()
    kiosk, web = verify_accounts()
    profiles = list(dhcp_profiles())
    print(f"PASS: hostname {host}; valid machine identity; {len(profiles)} DHCP profile(s).", flush=True)
    return machine, host, kiosk, web, profiles


def adopt():
    require(not PENDING.exists(), "Cannot adopt a sealed image.")
    machine, host, kiosk, web, _ = preflight()
    verify_existing(kiosk, web)
    if MARKER.exists():
        verify_marker(machine)
    else:
        record(machine, host)
    print("PASS: existing kiosk recorded; settings and credentials unchanged.", flush=True)


def boot():
    READY.unlink(missing_ok=True)
    machine, host = identity()
    kiosk, web = verify_accounts()
    if MARKER.exists():
        verify_marker(machine)
        verify_existing(kiosk, web)
    else:
        safe_path(PENDING, private=True)
        require(PENDING.read_bytes() == SEAL, "Image was not explicitly sealed; refusing initialization.")
        verify_cloud()
        safe_path(STATE, directory=True)
        grow_root_filesystem()
        configure_hosts(host)
        profiles = list(dhcp_profiles())
        configure_dhcp(profiles)
        # Let the normal OS provisioner generate its SSH host identity first.
        # This creates only missing host keys, never changes existing ones.
        command("/usr/bin/ssh-keygen", "-A", timeout=30)
        WEB.mkdir(mode=0o700, exist_ok=True)
        os.chown(WEB, web.pw_uid, web.pw_gid)
        os.chmod(WEB, 0o700)
        atomic_write(CONFIG, b'{"url":null,"rotation":"normal"}\n', 0o640, 0, kiosk.pw_gid)
        make_tls(host)
        verify_existing(kiosk, web)
        record(machine, host)
    if PENDING.exists():
        PENDING.unlink()
        sync_dir(STATE)
    atomic_write(READY, b"ready\n")
    print("PASS: kiosk provisioning complete.", flush=True)


def main():
    require(os.geteuid() == 0, "Run as root.")
    args = sys.argv[1:]
    require(args in (["check"], ["adopt"], ["boot"], ["display-check"]),
            "Use check, adopt, boot or display-check.")
    if args == ["display-check"]:
        restore_sealed_display_config()
        verify_display()
        return
    if args == ["check"]:
        machine, host, kiosk, web, _ = preflight()
        verify_existing(kiosk, web)
        if MARKER.exists():
            verify_marker(machine)
        print("PASS: read-only provisioning preflight; no settings changed.", flush=True)
        return
    os.umask(0o077)
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args == ["adopt"]:
            adopt()
        else:
            boot()


if __name__ == "__main__":
    try:
        main()
    except ProvisionError as exc:
        print(f"Provisioning failed: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
    except Exception as exc:
        # Subprocess and parsing exceptions can contain sensitive raw values.
        print(f"Provisioning failed: {type(exc).__name__}. Check local configuration.",
              file=sys.stderr, flush=True)
        sys.exit(1)
