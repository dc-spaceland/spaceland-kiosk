"""Root-only socket-activated management broker. No arbitrary commands."""
import datetime, fcntl, grp, json, os, pwd, socket, subprocess, sys, uuid
from common import CONFIG, UPDATE, LOCK, atomic_json, read_json, request, peer_uid, validate_url, validate_rotation
SYSTEMCTL="/usr/bin/systemctl"
SERVICE="spaceland-kiosk-display.service"
UPDATE_SERVICE="spaceland-kiosk-os-update.service"
REBOOT_TIMER="spaceland-kiosk-reboot.timer"

def run(args, timeout=8, check=True):
    return subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=check)

def kioskctl(*args, check=True):
    uid=pwd.getpwnam("kiosk").pw_uid
    runtime=f"/run/user/{uid}"
    return run(["/usr/sbin/runuser","-u","kiosk","--","/usr/bin/env",
        f"XDG_RUNTIME_DIR={runtime}",f"DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus",
        SYSTEMCTL,"--user",*args],check=check)

def unit_state(unit):
    return run([SYSTEMCTL,"show",unit,"-p","ActiveState","--value"],check=False).stdout.strip()

def update_state():
    info=read_json(UPDATE,{"state":"never","message":"No OS update requested."})
    if info.get("state") in ("queued","running") and unit_state(UPDATE_SERVICE) not in ("activating","active","deactivating","reloading"):
        return {"state":"interrupted","message":"Previous update did not report completion.","time":info.get("time")}
    return info

def status():
    cfg=read_json(CONFIG,{"url":None})
    try:
        raw=kioskctl("show",SERVICE,"-p","ActiveState","-p","MainPID","-p","NRestarts",check=False).stdout
        browser=dict(line.split("=",1) for line in raw.splitlines() if "=" in line)
    except (OSError,subprocess.SubprocessError):
        browser={}
    return {"ok":True,"url":cfg.get("url"),"rotation":cfg.get("rotation","normal"),"browser":browser,"update":update_state(),
            "reboot_pending":unit_state(REBOOT_TIMER) in ("active","activating"),
            "reboot_required":os.path.exists("/run/reboot-required")}

def dispatch(data):
    action=data.get("action")
    if action=="status" and set(data)=={"action"}:
        return status()
    fields={"set_url":("url",validate_url),"set_rotation":("rotation",validate_rotation)}
    if type(action) is not str or action not in (*fields,"restart","reboot","update"):
        raise ValueError("Unsupported operation.")
    field=fields.get(action)
    if set(data)!=({"action",field[0]} if field else {"action"}): raise ValueError("Invalid operation arguments.")
    value=field[1](data[field[0]]) if field else None
    with open(LOCK,"a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return {"ok":False,"message":"Another operation is in progress."}
        if unit_state(UPDATE_SERVICE) in ("activating","active","deactivating","reloading"):
            return {"ok":False,"message":"An OS update is in progress."}
        if unit_state(REBOOT_TIMER) in ("active","activating"):
            return {"ok":False,"message":"A reboot has already been queued."}
        if field:
            cfg=read_json(CONFIG,{"url":None})
            cfg[field[0]]=value
            atomic_json(CONFIG,cfg,0o640,grp.getgrnam("kiosk").gr_gid)
            label="URL" if action=="set_url" else "Display rotation"
            try: kioskctl("--no-block","restart",SERVICE)
            except (OSError,subprocess.SubprocessError):
                return {"ok":False,"message":f"{label} saved, but restarting Chromium failed. Try Restart browser or reboot."}
            return {"ok":True,"message":f"{label} saved. Browser restart requested."}
        if action=="restart":
            kioskctl("--no-block","restart",SERVICE)
            return {"ok":True,"message":"Browser restart requested."}
        if action=="update":
            atomic_json(UPDATE,{"state":"queued","message":"OS update queued.","time":datetime.datetime.now(datetime.timezone.utc).isoformat()})
            try: run([SYSTEMCTL,"--no-block","start",UPDATE_SERVICE])
            except subprocess.SubprocessError:
                atomic_json(UPDATE,{"state":"failed","message":"Could not start update service."})
                raise
            return {"ok":True,"message":"OS update queued. Check the dashboard for progress."}
        run(["/usr/bin/systemd-run","--quiet","--unit=spaceland-kiosk-reboot",
             "--on-active=5s",SYSTEMCTL,"reboot"])
        return {"ok":True,"message":"Reboot queued. Reconnect in a moment."}

def main():
    with socket.fromfd(0,socket.AF_UNIX,socket.SOCK_STREAM) as conn:
        result={"ok":False,"message":"Request denied."}
        action="unknown"
        try:
            if peer_uid(conn)==pwd.getpwnam("sk-web").pw_uid:
                data=request(conn); action=data.get("action","unknown")
                if type(action) is not str or action not in ("status","set_url","set_rotation","restart","reboot","update"):
                    action="unknown"
                result=dispatch(data)
        except ValueError as exc:
            result={"ok":False,"message":str(exc)}
        except Exception:
            result={"ok":False,"message":"Local operation failed. Check the device journal."}
        # Journal only a known action and outcome, never the request or URL.
        if action!="status":
            print(f"web-account=pi action={action} ok={result['ok']}",flush=True)
        try: conn.sendall(json.dumps(result,separators=(",",":")).encode()+b"\n")
        except OSError: pass
if __name__=="__main__": main()
