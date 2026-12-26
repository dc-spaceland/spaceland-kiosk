"""Small shared local-only contracts for the v0.1 prototype."""
import datetime
import json
import os
import re
import socket
import struct
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

STATE=Path("/var/lib/spaceland-kiosk")
CONFIG=STATE/"config.json"
UPDATE=STATE/"update.json"
APP_UPDATE=STATE/"application-update.json"
APP_TRANSACTION=STATE/"application-update-transaction.json"
RENAME=STATE/"hostname-change.json"
SCHEDULE=STATE/"schedule.json"
SCHEDULE_STATE=STATE/"schedule-state.json"
SCHEDULE_DEFAULT={"enabled":False,"weekday":0,"time":"03:00","auto_reboot":False,"include_os":True,"include_app":True}
LOCK=Path("/run/lock/spaceland-kiosk.lock")
AUTH="/run/spaceland-kiosk-auth.sock"
CONTROL="/run/spaceland-kiosk-control.sock"
MAX_REQUEST=16384
ROTATIONS=("normal","90","180","270")

def validate_schedule(enabled, weekday, clock, auto_reboot, include_os=True, include_app=False):
    if any(type(v) is not bool for v in (enabled,auto_reboot,include_os,include_app)):
        raise ValueError("Invalid update schedule options.")
    if type(weekday) is not str or weekday not in tuple(str(n) for n in range(7)):
        raise ValueError("Select a day of the week.")
    if type(clock) is not str or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",clock):
        raise ValueError("Enter a valid 24-hour time.")
    if enabled and not (include_os or include_app):
        raise ValueError("Select at least one update type.")
    return {"enabled":enabled,"weekday":int(weekday),"time":clock,"auto_reboot":auto_reboot,
            "include_os":include_os,"include_app":include_app}

def schedule_settings():
    cfg=read_json(SCHEDULE)
    if cfg is None:
        return dict(SCHEDULE_DEFAULT)
    # Do not silently enable app updates on already-configured OS schedules.
    return {**SCHEDULE_DEFAULT,"include_app":False,**cfg}

def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

def validate_rotation(value):
    if type(value) is not str or value not in ROTATIONS:
        raise ValueError("Choose a valid display rotation.")
    return value

def validate_hostname(value):
    if type(value) is not str:
        raise ValueError("Enter a valid hostname.")
    name=value.strip().lower()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",name) or not re.search(r"[a-z]",name) or name in ("localhost","localhost6"):
        raise ValueError("Enter a unique hostname of 1–63 letters, digits or hyphens, with a letter and no leading or trailing hyphen.")
    return name

def hostname_aliases(hostname=None, resolv_text=None):
    """Accepted device names from the local hostname and DNS search domains."""
    name=(socket.gethostname() if hostname is None else hostname).lower().rstrip(".")
    def valid_dns(value):
        return bool(value) and len(value)<=253 and all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in value.split(".")
        )
    if not valid_dns(name):
        return set()
    short=name.split(".",1)[0]
    names={name,short,short+".local"}
    if resolv_text is None:
        try:
            resolv_text=Path("/etc/resolv.conf").read_text()
        except OSError:
            resolv_text=""
    for line in resolv_text.splitlines():
        parts=line.split("#",1)[0].split(";",1)[0].split()
        if parts and parts[0] in ("search","domain"):
            for suffix in parts[1:]:
                fqdn=short+"."+suffix.lower().rstrip(".")
                if valid_dns(fqdn):
                    names.add(fqdn)
    return names

def read_json(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default

def atomic_json(path, value, mode=0o644, group=None):
    fd,tmp=tempfile.mkstemp(prefix="."+path.name+"-",dir=path.parent)
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(value,f,separators=(",",":")); f.write("\n")
            f.flush(); os.fsync(f.fileno())
        if group is not None:
            os.chown(tmp,0,group)
        os.chmod(tmp,mode)
        os.replace(tmp,path)
        dfd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def validate_url(url):
    if type(url) is not str or len(url)>4096:
        raise ValueError("URL is too long or invalid.")
    url=url.strip()
    if not url: return None
    if any(ord(c)<=32 or ord(c)==127 for c in url) or "\\" in url:
        raise ValueError("Invalid URL.")
    try:
        p=urlsplit(url)
        if p.scheme not in ("http","https") or not p.hostname or p.username is not None or p.password is not None:
            raise ValueError()
        _=p.port
    except ValueError:
        raise ValueError("Enter an HTTP or HTTPS URL without embedded credentials.") from None
    return url

def rpc(path, payload, timeout=16):
    data=json.dumps(payload,separators=(",",":"),ensure_ascii=False).encode()+b"\n"
    if len(data)>MAX_REQUEST: raise ValueError("Request too large.")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(timeout); s.connect(path); s.sendall(data)
        with s.makefile("rb") as f:
            raw=f.readline(65537)
    if not raw.endswith(b"\n") or len(raw)>65536: raise OSError("Invalid local reply")
    return json.loads(raw)

def peer_uid(conn):
    return struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i")))[1]

def request(conn):
    conn.settimeout(10)
    with conn.makefile("rb") as f:
        raw=f.readline(MAX_REQUEST+1)
    if not raw.endswith(b"\n") or len(raw)>MAX_REQUEST: raise ValueError("Invalid request")
    data=json.loads(raw)
    if type(data) is not dict: raise ValueError("Invalid request")
    return data
