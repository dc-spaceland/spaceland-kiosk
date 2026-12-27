"""Sanitize a private staged filesystem before copying it into a new image.

No target ARM binaries are executed. The source partitions must be mounted
read-only by build-image.sh. The staging tree is never shipped.
"""
import os
import re
import shutil
import stat
import sys
from pathlib import Path

SEAL = b"spaceland-kiosk-image-v1\n"
PLACEHOLDER = "kiosk-unconfigured"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def rows(path):
    return [line.split(":") for line in path.read_text().splitlines() if line]


def put(path, data, mode=0o644, uid=0, gid=0):
    require(not path.is_symlink() and path.parent.resolve() == path.parent,
            f"Unexpected symlink in staging tree: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def account_files(source):
    users = rows(source / "passwd")
    groups = rows(source / "group")
    shadow = rows(source / "shadow")
    gshadow = rows(source / "gshadow")
    require(all(len(row) == 7 for row in users) and all(len(row) == 4 for row in groups)
            and all(len(row) == 9 for row in shadow) and all(len(row) == 4 for row in gshadow),
            "Unexpected local account database format.")
    by_name = {row[0]: row for row in users}
    require({"pi", "kiosk", "sk-web", "root"} <= by_name.keys(), "Missing required reference accounts.")
    require(all(row[0] in ("pi", "kiosk", "nobody") or int(row[2]) < 1000
                for row in users), "Unexpected human account on reference image.")
    pi_gid = by_name["pi"][3]
    require(all(row[0] == "pi" or row[3] != pi_gid for row in users),
            "Another account shares the pi primary group.")
    require(any(row[0] == "pi" and row[2] == pi_gid for row in groups),
            "Unexpected pi primary group.")
    # Raspberry Pi OS userconf-pi configures the existing UID-1000
    # account; removing it prevents Imager from setting the new password.
    # Preserve its UID, group membership and shell, but NEVER its old hash.
    pi = by_name["pi"]
    require(pi[2:4] == ["1000", "1000"] and pi[5:] == ["/home/pi", "/bin/bash"],
            "Expected the stock Raspberry Pi administrator at UID/GID 1000.")
    require(any(row[0] == "sudo" and "pi" in row[3].split(",") for row in groups),
            "Reference administrator is missing sudo membership.")
    for row in users:
        row[1] = "x"
        if row[0] == "pi":
            row[4] = ""  # Drop any reference-device personal description.
    for row in groups:
        row[1] = "x"
    for row in shadow:
        row[1] = "!"  # Erase, not just prefix, every original password hash.
        if row[0] == "pi":
            row[2:] = ["", "0", "99999", "7", "", "", ""]
    for row in gshadow:
        row[1] = "!"
    require({row[0] for row in users} == {row[0] for row in shadow},
            "Local passwd and shadow entries disagree.")
    return {name: "".join(":".join(row) + "\n" for row in data)
            for name, data in (("passwd", users), ("group", groups), ("shadow", shadow), ("gshadow", gshadow))}, by_name


def copy_regular(src, dst, mode, uid=0, gid=0):
    require(src.is_file() and not src.is_symlink(), f"Required regular file missing: {src}")
    put(dst, src.read_bytes(), mode, uid, gid)


def make_dir(path, mode, uid=0, gid=0):
    require(not path.is_symlink() and path.parent.resolve() == path.parent,
            f"Unexpected symlink: {path}")
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def sanitize_accounts(source, stage):
    files, original = account_files(source / "etc")
    for name, data in files.items():
        old = (source / "etc" / name).stat()
        put(stage / "etc" / name, data, stat.S_IMODE(old.st_mode), old.st_uid, old.st_gid)
    # The original home was excluded by rsync. Recreate an empty private
    # directory; userconf-pi does not create a home when the name is unchanged.
    home = stage / "home/pi"
    make_dir(home, 0o700, 1000, 1000)
    require(not any(home.iterdir()), "Reference administrator home is not empty.")
    return original


def display_home(source, stage, users, repo):
    kiosk = users["kiosk"]
    uid, gid = int(kiosk[2]), int(kiosk[3])
    require(kiosk[5] == "/home/kiosk", "Unexpected kiosk home location.")
    home = stage / "home/kiosk"
    for directory in (home, home / ".config", home / ".config/labwc",
                      home / ".config/systemd", home / ".config/systemd/user"):
        make_dir(directory, 0o700, uid, gid)
    for name, mode in (("autostart", 0o755), ("rc.xml", 0o644)):
        copy_regular(source / "home/kiosk/.config/labwc" / name,
                     home / ".config/labwc" / name, mode, uid, gid)
    copy_regular(repo / "platform/spaceland-kiosk-display.service",
                 home / ".config/systemd/user/spaceland-kiosk-display.service", 0o644, uid, gid)


def copy_application(source, stage, repo):
    src = source / "opt/spaceland-kiosk"
    dst = stage / "opt/spaceland-kiosk"
    current = src / "current"
    require(current.is_symlink(), "Missing active release symlink.")
    target = os.readlink(current)
    require(re.fullmatch(r"releases/[a-zA-Z0-9._-]+", target) is not None
            and target.split("/")[-1] not in (".", ".."), "Unsafe active release path.")
    release = src / target
    require(release.is_dir() and not release.is_symlink() and
            (release / "app/web.py").is_file(), "Invalid active release.")
    require(re.search(r'^APP_VERSION="0\.1\.9"$', (release / "app/web.py").read_text(),
                      flags=re.MULTILINE), "Expected the tested v0.1.9 application.")
    make_dir(dst, 0o755)
    make_dir(dst / "releases", 0o755)
    shutil.copytree(release, dst / target, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (dst / "current").symlink_to(target)
    make_dir(dst / "bootstrap", 0o755)
    for name in ("app-updater.py", "release-signing.pub", "provision.py", "provision-display.py"):
        original = src / "bootstrap" / name
        reviewed = repo / "platform" / name
        require(original.is_file() and reviewed.is_file(), f"Missing bootstrap file: {name}")
        if name != "provision.py":
            require(original.read_bytes() == reviewed.read_bytes(),
                    f"Reference bootstrap differs from reviewed branch: {name}")
        copy_regular(reviewed, dst / "bootstrap" / name, 0o644)
    state = stage / "var/lib/spaceland-kiosk"
    make_dir(state, 0o755)
    put(state / "image-pending", SEAL, 0o600)
    make_dir(stage / "etc/spaceland-kiosk", 0o755)
    make_dir(stage / "etc/spaceland-kiosk/tls", 0o700)
    # userconf-pi can invoke raspi-config to disable or change LightDM
    # autologin. Preserve the verified reference config outside its reach.
    lightdm = source / "etc/lightdm/lightdm.conf"
    actual = lightdm.read_text()
    for key, wanted in (("autologin-user", "kiosk"),
                        ("user-session", "rpd-labwc"),
                        ("autologin-session", "rpd-labwc")):
        found = re.findall(r"^\s*" + re.escape(key) + r"\s*=\s*([^\r\n]*)",
                           actual, flags=re.MULTILINE)
        require(found and all(value.strip() == wanted for value in found),
                f"Unexpected reference LightDM setting: {key}")
    copy_regular(lightdm, stage / "etc/spaceland-kiosk/lightdm-sealed.conf", 0o644)


def verify_platform(stage, repo):
    system = stage / "etc/systemd/system"
    name = "60-kiosk-provisioning.conf"
    expected = {
        system / "spaceland-kiosk-init.service": "spaceland-kiosk-init.service",
        system / "lightdm.service.d" / name: "provisioning-lightdm.conf",
        system / "plymouth-quit-wait.service.d" / name: "provisioning-plymouth.conf",
        stage / "etc/systemd/user/spaceland-kiosk-display.service.d" / name: "provisioning-display.conf",
    }
    for unit in ("nginx.service", "spaceland-kiosk-web.service",
                 "spaceland-kiosk-os-update.service", "spaceland-kiosk-schedule.service",
                 "spaceland-kiosk-app-update.service"):
        expected[system / (unit + ".d") / name] = "provisioning-gate.conf"
    for path, filename in expected.items():
        require(path.is_file() and not path.is_symlink() and
                path.read_bytes() == (repo / "platform" / filename).read_bytes(),
                f"Reference platform differs from tested branch: {path.name}")
    require((system / "cloud-final.service.wants/spaceland-kiosk-init.service").is_symlink(),
            "Missing corrected Cloud-init startup link.")
    for name in ("spaceland-kiosk-init.service", "nginx.service", "spaceland-kiosk-web.service"):
        require(not (system / "multi-user.target.wants" / name).is_symlink(),
                f"Outdated direct multi-user startup link: {name}")


def disable_cloud_package_install(text):
    """Keep identity provisioning independent of software repository access."""
    lines = text.splitlines(keepends=True)
    module = re.compile(r"^\s*-\s+package[-_]update[-_]upgrade[-_]install\s*(?:#.*)?$")
    matches = [i for i, line in enumerate(lines) if module.fullmatch(line.rstrip("\r\n"))]
    require(len(matches) == 1, "Expected exactly one Cloud-init package-install module.")
    index = matches[0]
    preceding_keys = [line.split(":", 1)[0] for line in lines[:index]
                      if re.match(r"^[a-zA-Z_][a-zA-Z0-9_-]*:", line)]
    require(preceding_keys and preceding_keys[-1] == "cloud_final_modules",
            "Cloud-init package-install module is in an unexpected stage.")
    lines[index] = "  # Kiosk packages are preinstalled; use the kiosk OS updater.\n"
    return "".join(lines)


def require_installed_package(status, name):
    for stanza in re.split(r"\n\s*\n", status):
        if (re.search(r"^Package: " + re.escape(name) + r"$", stanza, re.MULTILINE)
                and re.search(r"^Status: (?:install|hold) ok installed$", stanza, re.MULTILINE)):
            return
    raise ValueError(f"Required baked package is not installed: {name}")


def configure_cloud_init(stage):
    # Imager may include avahi-daemon in its user-data packages list. It
    # is already baked into this image, so APT must not run during first
    # boot (repository access and a synchronized clock are not guaranteed).
    require_installed_package((stage / "var/lib/dpkg/status").read_text(), "avahi-daemon")
    path = stage / "etc/cloud/cloud.cfg"
    require(path.is_file() and not path.is_symlink(), "Missing stock Cloud-init config.")
    # Fail rather than silently overriding an unexpected distro config.
    for dropin in (stage / "etc/cloud/cloud.cfg.d").glob("*.cfg"):
        require(not re.search(r"^cloud_final_modules:", dropin.read_text(), re.MULTILINE),
                "Unexpected Cloud-init final module list override.")
    old = path.stat()
    put(path, disable_cloud_package_install(path.read_text()),
        stat.S_IMODE(old.st_mode), old.st_uid, old.st_gid)
    print("PASS: preinstalled avahi-daemon; first boot does not run APT.", flush=True)


def clean_system(stage):
    etc = stage / "etc"
    put(etc / "hostname", PLACEHOLDER + "\n")
    put(etc / "hosts", "127.0.0.1\tlocalhost\n::1\tlocalhost ip6-localhost ip6-loopback\n"
        "ff02::1\tip6-allnodes\nff02::2\tip6-allrouters\n127.0.1.1\t" + PLACEHOLDER + "\n")
    put(etc / "machine-id", "uninitialized\n")
    dbus = stage / "var/lib/dbus/machine-id"
    require(dbus.parent.resolve() == dbus.parent, "Unexpected D-Bus directory symlink.")
    dbus.parent.mkdir(parents=True, exist_ok=True)
    dbus.unlink(missing_ok=True)
    dbus.symlink_to("/etc/machine-id")
    put(etc / "resolv.conf", "# Managed by NetworkManager on first boot.\n")
    for directory in ("var/lib/cloud", "var/lib/NetworkManager", "etc/NetworkManager/system-connections",
                      "etc/netplan", "var/lib/apt/lists", "var/cache/apt/archives"):
        path = stage / directory
        require(path.is_dir() and not path.is_symlink(), f"Missing expected directory: {directory}")
    # Imager controls SSH enablement. Never retain the previous device's links.
    for rel in ("etc/systemd/system/multi-user.target.wants/ssh.service",
                "etc/systemd/system/sockets.target.wants/ssh.socket"):
        path = stage / rel
        if path.is_symlink():
            path.unlink()
    # Use a final, explicit override even if a later customization restores an
    # older autologin.conf. A normal console login always requires credentials.
    put(etc / "systemd/system/getty@tty1.service.d/zz-spaceland-no-autologin.conf",
        "[Service]\nExecStart=\nExecStart=-/sbin/agetty --noclear %I $TERM\n")


def boot_seed(boot):
    put(boot / "user-data", "#cloud-config\n# Customize this image using Raspberry Pi Imager.\n")
    put(boot / "meta-data", "instance-id: iid-kiosk-unconfigured\n")
    put(boot / "network-config", "version: 2\nethernets:\n  eth0:\n    dhcp4: true\n    optional: true\n")


def rewrite_fstab(text, boot_partuuid, root_partuuid):
    result = []
    found = set()
    for line in text.splitlines():
        fields = line.split("#", 1)[0].split()
        if len(fields) >= 2 and fields[1] in ("/", "/boot/firmware"):
            require(fields[1] not in found and fields[0].startswith("PARTUUID="),
                    "Unsupported reference filesystem table.")
            found.add(fields[1])
            fields[0] = "PARTUUID=" + (root_partuuid if fields[1] == "/" else boot_partuuid)
            line = "\t".join(fields)
        elif fields and fields[1:2] not in (["/proc"],):
            # No additional persistent mounts, swap or device-specific paths
            # are accepted into a reusable image.
            raise ValueError("Unexpected extra mount in reference fstab.")
        result.append(line)
    require(found == {"/", "/boot/firmware"}, "Missing root or boot partition.")
    return "\n".join(result) + "\n"


def rewrite_cmdline(text, partuuid):
    words = text.split()
    require(sum(word.startswith("root=") for word in words) == 1,
            "Expected exactly one root device argument.")
    words = ["root=PARTUUID=" + partuuid if word.startswith("root=") else word
             for word in words if not word.startswith(("init=", "systemd.run=", "systemd.run_success_action="))]
    return " ".join(words) + "\n"


def audit(stage, old_host, boot, old_password_hash=b''):
    # Search textual configuration for the previous hostname and private-key
    # headers. Only report filenames, never dump actual matching content.
    needle = old_host.encode().lower()
    pattern = re.compile(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
    for area in (stage / "etc", stage / "home", stage / "var/lib", stage / "opt", boot):
        for directory, dirs, files in os.walk(area, followlinks=False):
            for name in files:
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                    continue
                # Package databases and binary assets may contain arbitrary
                # bytes; inspect textual configuration only.
                raw = path.read_bytes()
                if b"\0" in raw[:8192]:
                    continue
                if needle in raw.lower() or pattern.search(raw) or (old_password_hash and old_password_hash in raw):
                    raise ValueError(f"Device-specific hostname or credential material remains: {path.relative_to(stage) if path.is_relative_to(stage) else path.relative_to(boot)}")
    home = stage / "home/pi"
    require(home.is_dir() and not home.is_symlink() and not any(home.iterdir()),
            "Expected an empty administrator home.")
    pi = [row for row in rows(stage / "etc/passwd") if row[0] == "pi"]
    pi_shadow = [row for row in rows(stage / "etc/shadow") if row[0] == "pi"]
    require(len(pi) == 1 and pi[0][2:4] == ["1000", "1000"] and
            len(pi_shadow) == 1 and pi_shadow[0][1] == "!",
            "Expected the locked UID-1000 administrator without a password hash.")
    require(not any((stage / "etc/ssh").glob("ssh_host_*")), "SSH host keys remain.")
    require(not any((stage / "etc/spaceland-kiosk/tls").iterdir()), "TLS identity remains.")
    require(not any((stage / "var/lib/cloud").iterdir()), "Cloud-init cache remains.")
    print("PASS: staged identity and configuration audit.", flush=True)


def main():
    require(len(sys.argv) == 7 and os.geteuid() == 0, "Run through the root image builder.")
    source, stage, boot, repo = [Path(p).resolve() for p in sys.argv[1:5]]
    boot_uuid, root_uuid = sys.argv[5:7]
    require(source != stage and source.is_dir() and stage.is_dir() and boot.is_dir(),
            "Unsafe staging paths.")
    # Never operate on the host root or the read-only reference tree.
    require(stage != Path("/") and boot != Path("/") and stage not in source.parents
            and source not in stage.parents and boot not in (stage, source),
            "Unsafe staging paths.")
    old_host = (source / "etc/hostname").read_text().strip()
    require(bool(re.fullmatch(r"[a-zA-Z0-9-]{1,63}", old_host)) and
            old_host.lower() != PLACEHOLDER, "Expected a provisioned reference hostname.")
    verify_platform(stage, repo)
    users = sanitize_accounts(source, stage)
    display_home(source, stage, users, repo)
    copy_application(source, stage, repo)
    clean_system(stage)
    configure_cloud_init(stage)
    fstab = rewrite_fstab((stage / "etc/fstab").read_text(), boot_uuid, root_uuid)
    put(stage / "etc/fstab", fstab)
    cmdline = rewrite_cmdline((boot / "cmdline.txt").read_text(), root_uuid)
    put(boot / "cmdline.txt", cmdline)
    boot_seed(boot)
    audit(stage, old_host, boot, next((row[1].encode() for row in rows(source / 'etc/shadow') if row[0] == 'pi' and row[1].startswith('$')), b''))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        print(f"Image sealing stopped: {exc}", file=sys.stderr)
        sys.exit(1)
