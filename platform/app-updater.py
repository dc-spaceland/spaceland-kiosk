#!/usr/bin/python3
"""Stable, root-owned signed application update/recovery bootstrap (API 1).

Never imports the application being replaced. Only verifies and installs
same-platform, same-schema signed releases from the fixed public repository.
"""
import datetime as dt
import fcntl
import hashlib
import json
import os
import platform
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

BASE = Path("/opt/spaceland-kiosk")
RELEASES = BASE / "releases"
CURRENT = BASE / "current"
KEY = BASE / "bootstrap/release-signing.pub"
STATE = Path("/var/lib/spaceland-kiosk")
RESULT = STATE / "application-update.json"
TRANSACTION = STATE / "application-update-transaction.json"
FAILED = STATE / "application-failed-release.json"
LOCK = Path("/run/lock/spaceland-kiosk.lock")
REPO = "dc-spaceland/spaceland-kiosk"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD = f"https://github.com/{REPO}/releases/download"
ALLOWED_HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com",
                 "objects.githubusercontent.com", "github-releases.githubusercontent.com"}
ARTIFACT = "spaceland-kiosk.tar.gz"
PLATFORM = "raspberry-pi-os-trixie-arm64"
VERSION = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")
RELEASE_NAME = re.compile(r"releases/(?:[0-9]+\.[0-9]+\.[0-9]+|git-[0-9a-f]{40}|signed-[0-9]+\.[0-9]+\.[0-9]+-[0-9a-f]{12})")
MAX_ARCHIVE = 16 * 1024**2
MAX_EXTRACTED = 32 * 1024**2
REQUIRED = {
    "app/web.py", "app/common.py", "app/control.py", "app/auth.py", "app/update.py",
    "app/launch.py", "app/display.py", "app/hostname_change.py", "app/schedule.py",
    "app/templates/login.html", "app/templates/forbidden.html", "app/templates/dashboard.html",
    "app/templates/setup.html", "app/templates/_brand.html",
    "app/static/style.css", "app/static/starman.webp",
}
WEB = "spaceland-kiosk-web.service"
DISPLAY = "spaceland-kiosk-display.service"

def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def write_json(path, value):
    fd, temp = tempfile.mkstemp(prefix="."+path.name+"-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f, sort_keys=True, separators=(",", ":"))
            f.write("\n")
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
        os.replace(temp, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def read_json(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default

def status(source, state, message, **fields):
    write_json(RESULT, {"source":source,"state":state,"message":message,
                        "time":dt.datetime.now(dt.timezone.utc).isoformat(),**fields})
    print(f"application-update source={source} state={state} {message}", flush=True)

def run(*args, timeout=30, check=True):
    return subprocess.run(args, check=check, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ,"LC_ALL":"C"})

def version_tuple(value):
    if type(value) is not str or not VERSION.fullmatch(value):
        raise ValueError("Invalid stable release version.")
    return tuple(map(int,value.split(".")))

def version_at(path):
    match = re.search(r'^APP_VERSION="([^"]+)"$', (path/"app/web.py").read_text(), re.M)
    if not match:
        raise ValueError("Installed app version cannot be identified.")
    version_tuple(match.group(1))
    return match.group(1)

def release_path(target):
    if type(target) is not str or not RELEASE_NAME.fullmatch(target):
        raise ValueError("Unexpected application release path.")
    path = BASE / target
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != 0 or path.stat().st_mode & 0o022:
        raise ValueError("Release directory is not root-owned and protected.")
    return path

def current_target():
    if not CURRENT.is_symlink():
        raise ValueError("Current application is not a release link.")
    target = os.readlink(CURRENT)
    release_path(target)
    return target

def switch_to(target):
    release_path(target)
    tmp = Path(tempfile.mkdtemp(prefix=".switch-", dir=BASE))
    try:
        link = tmp/"current"
        link.symlink_to(target)
        os.replace(link, CURRENT)
        sync_dir(BASE)
    finally:
        shutil.rmtree(tmp)

def valid_url(url):
    p = urlsplit(url)
    if p.scheme != "https" or p.hostname not in ALLOWED_HOSTS or p.username is not None or p.password is not None or p.port not in (None,443):
        raise ValueError("Release service redirected to an unapproved endpoint.")

class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        valid_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def fetch(url, limit):
    valid_url(url)
    opener = urllib.request.build_opener(SafeRedirect())
    req = urllib.request.Request(url, headers={"User-Agent":"Spaceland-Kiosk-Updater/1"})
    with opener.open(req, timeout=20) as response:
        valid_url(response.geturl())
        raw=response.read(limit+1)
    if len(raw)>limit:
        raise ValueError("Release asset exceeds its size limit.")
    return raw

def latest_tag():
    try:
        data=json.loads(fetch(API, 1024**2))
    except urllib.error.HTTPError as exc:
        if exc.code==404:
            return None
        raise
    tag=data.get("tag_name")
    if data.get("draft") is not False or data.get("prerelease") is not False or type(tag) is not str or not tag.startswith("v"):
        raise ValueError("GitHub did not return a stable release.")
    version_tuple(tag[1:])
    return tag

def verify_manifest(manifest, signature, tag, directory):
    if len(signature)!=64:
        raise ValueError("Invalid Ed25519 signature size.")
    mp=directory/"manifest.json"; sp=directory/"manifest.sig"
    mp.write_bytes(manifest); sp.write_bytes(signature)
    verify=run("/usr/bin/openssl","pkeyutl","-verify","-pubin","-inkey",str(KEY),
               "-rawin","-in",str(mp),"-sigfile",str(sp),check=False)
    if verify.returncode!=0:
        raise ValueError("Release signature verification failed.")
    info=json.loads(manifest)
    expected={"format","version","platform","bootstrap_api","state_schema","artifact","size","sha256","commit"}
    if type(info) is not dict or set(info)!=expected:
        raise ValueError("Unexpected signed manifest schema.")
    if (type(info["format"]) is not int or info["format"]!=1 or info["platform"]!=PLATFORM
        or type(info["bootstrap_api"]) is not int or info["bootstrap_api"]!=1
        or type(info["state_schema"]) is not int or info["state_schema"]!=1 or info["artifact"]!=ARTIFACT):
        raise ValueError("Release requires an incompatible platform, bootstrap or state schema.")
    version_tuple(info["version"])
    if tag != "v"+info["version"]:
        raise ValueError("Release tag does not match the signed version.")
    if (type(info["size"]) is not int or not 0 < info["size"] <= MAX_ARCHIVE
        or type(info["sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}",info["sha256"])
        or type(info["commit"]) is not str or not re.fullmatch(r"[0-9a-f]{40}",info["commit"])):
        raise ValueError("Invalid signed release size, digest or commit.")
    return info

def extract(archive, stage):
    """No symlinks, hardlinks, traversal, devices, special modes or oversize files."""
    seen=set(); total=0; count=0
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            count+=1
            name=member.name.rstrip("/")
            parts=PurePosixPath(name).parts
            if (count>256 or not parts or parts[0]!="app" or len(parts)>8
                or "/".join(parts)!=name or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*",p) for p in parts)
                or name in seen):
                raise ValueError("Unsafe or duplicate archive path.")
            seen.add(name)
            path=stage.joinpath(*parts)
            if member.isdir():
                path.mkdir(parents=True,exist_ok=True,mode=0o755)
                continue
            if not member.isfile() or member.size<0 or len(parts)<2:
                raise ValueError("Unsafe archive member type.")
            if path.suffix.lower() not in (".py",".html",".css",".js",".json",".webp",".png",".jpg",".svg",".ico",".txt"):
                raise ValueError("Unexpected application file type.")
            total+=member.size
            if total>MAX_EXTRACTED:
                raise ValueError("Uncompressed application exceeds size limit.")
            path.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
            with tar.extractfile(member) as src, path.open("xb") as dst:
                shutil.copyfileobj(src,dst)
                os.fchmod(dst.fileno(),0o644)
                dst.flush(); os.fsync(dst.fileno())
    if not all((stage/name).is_file() for name in REQUIRED):
        raise ValueError("Release is missing required application files.")
    for file in stage.rglob("*.py"):
        compile(file.read_bytes(),str(file),"exec")
    for directory in sorted((p for p in stage.rglob("*") if p.is_dir()),key=lambda p:len(p.parts),reverse=True):
        sync_dir(directory)
    sync_dir(stage)

def displayctl(*args, check=True, timeout=30):
    uid=pwd.getpwnam("kiosk").pw_uid
    runtime=f"/run/user/{uid}"
    return run("/usr/sbin/runuser","-u","kiosk","--","/usr/bin/env",
               f"XDG_RUNTIME_DIR={runtime}",f"DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus",
               "/usr/bin/systemctl","--user",*args,check=check,timeout=timeout)

BROKER_CHECK = """import socket,json
with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
    s.settimeout(10)
    s.connect('/run/spaceland-kiosk-control.sock')
    s.sendall(b'{"action":"status"}\\n')
    with s.makefile('rb') as f:
        response=json.loads(f.readline(65537))
    assert response.get('ok') is True
"""

def health(version, display_active):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:8765/setup",timeout=3) as response:
        page=response.read(512*1024)
        if response.status!=200 or b"Spaceland Kiosk Setup" not in page or ("v="+version).encode() not in page:
            raise RuntimeError("Application setup health/version check failed.")
    run("/usr/sbin/runuser","-u","sk-web","--","/usr/bin/python3","-c",BROKER_CHECK,timeout=16)
    if display_active and displayctl("is-active","--quiet",DISPLAY,check=False).returncode!=0:
        raise RuntimeError("Display service is no longer active.")

def wait_ready(version, display_active, deadline=90):
    until=time.monotonic()+deadline
    while True:
        try:
            health(version,display_active)
            return
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            if time.monotonic()>=until:
                raise RuntimeError("Application readiness check timed out.") from None
            time.sleep(2)

def clear_transaction():
    TRANSACTION.unlink(missing_ok=True)
    sync_dir(TRANSACTION.parent)

def rollback(transaction, *, at_boot=False):
    previous=transaction["previous"]
    target_version=version_at(release_path(previous))
    switch_to(previous)
    if not at_boot:
        run("/usr/bin/systemctl","restart",WEB,timeout=60)
        if transaction.get("display_active") and transaction.get("display_changed"):
            displayctl("restart",DISPLAY,timeout=105)
        wait_ready(target_version,transaction.get("display_active",False),deadline=45)
    write_json(FAILED,{"version":transaction.get("version"),"sha256":transaction.get("sha256")})
    status(transaction.get("source","recovery"),"rolled_back",
           f"Restored application {target_version} after incomplete or failed update.",
           version=target_version,attempted=transaction.get("version"))
    clear_transaction()

def cleanup_staging():
    # A power cut before activation may leave downloads or staged releases.
    # The caller holds the global lock; never follow symlinks or remove a release.
    for pattern in (".download-*",".stage-*"):
        for path in RELEASES.glob(pattern):
            try:
                if not path.is_symlink() and path.is_dir() and path.stat().st_uid==0:
                    shutil.rmtree(path)
            except OSError:
                pass

def recover():
    transaction=read_json(TRANSACTION)
    if transaction:
        # At boot, the web, scheduler and graphical display have not started.
        rollback(transaction,at_boot=True)
    cleanup_staging()

def changed_display(old,new):
    return any((old/"app"/name).read_bytes()!=(new/"app"/name).read_bytes()
               for name in ("launch.py","common.py","display.py"))

def activate(stage, manifest, source):
    previous=current_target()
    old=release_path(previous)
    release=f"releases/signed-{manifest['version']}-{manifest['sha256'][:12]}"
    destination=BASE/release
    if destination.exists() or destination.is_symlink():
        # Only a failed previous attempt can have the same newer target.
        if current_target()==release or destination.is_symlink():
            raise ValueError("Candidate release path is already in use.")
        release_path(release)
        shutil.rmtree(destination)
    os.chmod(stage,0o755)
    os.replace(stage,destination); sync_dir(RELEASES)
    transaction={"source":source,"previous":previous,"candidate":release,
                 "version":manifest["version"],"sha256":manifest["sha256"],"display_changed":changed_display(old,destination),
                 "display_active":displayctl("is-active","--quiet",DISPLAY,check=False).returncode==0}
    write_json(TRANSACTION,transaction)
    try:
        status(source,"running","Activating signed release; checking local service health.",version=manifest["version"])
        switch_to(release)
        run("/usr/bin/systemctl","restart",WEB,timeout=60)
        if transaction["display_active"] and transaction["display_changed"]:
            displayctl("restart",DISPLAY,timeout=105)
        wait_ready(manifest["version"],transaction["display_active"])
        # Keep the mutation lock throughout the stability observation.
        until=time.monotonic()+60
        while time.monotonic()<until:
            time.sleep(min(5,max(0,until-time.monotonic())))
            health(manifest["version"],transaction["display_active"])
        status(source,"succeeded",f"Installed signed release {manifest['version']}.",version=manifest["version"])
        clear_transaction()
    except Exception as exc:
        print(f"Activation failed: {type(exc).__name__}: {exc}",flush=True)
        try:
            rollback(transaction)
        except Exception as rollback_error:
            print(f"Rollback failed: {type(rollback_error).__name__}: {rollback_error}",flush=True)
            status(source,"failed","Automatic rollback could not be verified. Reboot to run boot recovery or use SSH.",
                   version=manifest["version"])
        return 1
    # Keep only the current and immediately previous signed releases; older
    # development Git deployments remain untouched for manual inspection.
    for path in RELEASES.glob("signed-*"):
        if f"releases/{path.name}" not in (release,previous) and RELEASE_NAME.fullmatch(f"releases/{path.name}"):
            try:
                release_path(f"releases/{path.name}")
                shutil.rmtree(path)
            except (OSError,ValueError):
                pass
    return 0

def apply(source):
    try:
        if TRANSACTION.exists():
            rollback(read_json(TRANSACTION))
            return 1
        if platform.machine()!="aarch64" or "VERSION_CODENAME=trixie" not in Path("/etc/os-release").read_text().splitlines():
            raise ValueError("Unsupported device platform.")
        cleanup_staging()
        current=version_at(release_path(current_target()))
        status(source,"running","Checking the latest stable signed GitHub release.",version=current)
        tag=latest_tag()
        if tag is None:
            status(source,"succeeded","No published application release is available.",version=current)
            return 0
        with tempfile.TemporaryDirectory(prefix=".download-",dir=RELEASES) as directory:
            temp=Path(directory); root=f"{DOWNLOAD}/{tag}"
            manifest=verify_manifest(fetch(root+"/manifest.json",16384),
                                     fetch(root+"/manifest.sig",64),tag,temp)
            if version_tuple(manifest["version"])<=version_tuple(current):
                status(source,"succeeded",f"Already running {current}; no newer verified release.",version=current)
                return 0
            failed=read_json(FAILED,{})
            if source=="scheduled" and failed.get("version")==manifest["version"]:
                raise ValueError("Previously failed version requires a manual retry.")
            if shutil.disk_usage(RELEASES).free<128*1024**2+MAX_EXTRACTED+manifest["size"]:
                raise ValueError("Not enough free disk space for a verified application release.")
            archive=fetch(root+"/"+ARTIFACT,manifest["size"])
            if len(archive)!=manifest["size"] or hashlib.sha256(archive).hexdigest()!=manifest["sha256"]:
                raise ValueError("Application archive digest or size does not match the signed manifest.")
            bundle=temp/ARTIFACT; bundle.write_bytes(archive)
            stage=Path(tempfile.mkdtemp(prefix=".stage-",dir=RELEASES))
            try:
                extract(bundle,stage)
                if version_at(stage)!=manifest["version"]:
                    raise ValueError("Application code version does not match the signed manifest.")
                return activate(stage,manifest,source)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
    except Exception as exc:
        print(f"Update failed: {type(exc).__name__}: {exc}",flush=True)
        status(source,"failed",f"Application update failed: {type(exc).__name__}. Check the update journal.")
        return 1

def main():
    if os.geteuid()!=0:
        raise SystemExit("Run the installed bootstrap as root.")
    args=sys.argv[1:]
    if args==["recover"]:
        with LOCK.open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            recover()
        return 0
    if args==["manual"]:
        with LOCK.open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            return apply("manual")
    if len(args)==2 and args[0]=="scheduled":
        # The scheduler's OS worker passes its already-locked file descriptor.
        # Reject arbitrary FDs and do not reacquire a second open description.
        fd=int(args[1]); actual=os.fstat(fd); expected=LOCK.stat()
        if (actual.st_dev,actual.st_ino)!=(expected.st_dev,expected.st_ino):
            raise SystemExit("Scheduled update did not inherit the operation lock.")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return apply("scheduled")
    raise SystemExit("Unsupported bootstrap operation.")

if __name__=="__main__":
    raise SystemExit(main())
