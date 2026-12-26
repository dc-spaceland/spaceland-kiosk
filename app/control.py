"""Root-only socket-activated management broker. No arbitrary commands."""
import datetime, fcntl, grp, json, os, pwd, socket, subprocess, sys, uuid
from common import CONFIG, UPDATE, APP_UPDATE, APP_TRANSACTION, RENAME, LOCK, SCHEDULE, SCHEDULE_STATE, atomic_json, read_json, request, peer_uid, validate_url, validate_rotation, validate_hostname, validate_schedule, schedule_settings, utc_now, boot_id
SYSTEMCTL="/usr/bin/systemctl"
SERVICE="spaceland-kiosk-display.service"
UPDATE_SERVICE="spaceland-kiosk-os-update.service"
APP_UPDATE_SERVICE="spaceland-kiosk-app-update.service"
APP_RECOVERY_SERVICE="spaceland-kiosk-app-recovery.service"
APP_UPDATER="/opt/spaceland-kiosk/bootstrap/app-updater.py"
SCHEDULE_TIMER="spaceland-kiosk-schedule.timer"
REBOOT_TIMER="spaceland-kiosk-reboot.timer"
REBOOT_SERVICE="spaceland-kiosk-reboot.service"
RENAME_SCRIPT="/opt/spaceland-kiosk/current/app/hostname_change.py"

def run(args, timeout=8, check=True):
    return subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=check)

def kioskctl(*args, check=True, timeout=8):
    uid=pwd.getpwnam("kiosk").pw_uid
    runtime=f"/run/user/{uid}"
    return run(["/usr/sbin/runuser","-u","kiosk","--","/usr/bin/env",
        f"XDG_RUNTIME_DIR={runtime}",f"DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus",
        SYSTEMCTL,"--user",*args],check=check,timeout=timeout)

def unit_state(unit):
    return run([SYSTEMCTL,"show",unit,"-p","ActiveState","--value"],check=False).stdout.strip()

def update_state():
    info=read_json(UPDATE,{"state":"never","message":"No OS update requested."})
    if info.get("state") in ("queued","running") and unit_state(UPDATE_SERVICE) not in ("activating","active","deactivating","reloading"):
        return {**info,"state":"interrupted","message":"Previous update did not report completion."}
    return info

def update_busy():
    return any(unit_state(unit) in ("activating","active","deactivating","reloading")
               for unit in (UPDATE_SERVICE,APP_UPDATE_SERVICE))

def updater_available():
    return os.path.isfile(APP_UPDATER) and unit_state(APP_RECOVERY_SERVICE)=="active"

def app_update_state():
    info=read_json(APP_UPDATE,{"state":"never","message":"No application update requested."})
    if info.get("state") in ("queued","running") and not update_busy():
        return {**info,"state":"interrupted","message":"Application update interrupted. Check the journal or reboot for recovery."}
    return info

def queue_app_update():
    info={"state":"queued","message":"Application update queued.","time":utc_now(),"source":"manual"}
    atomic_json(APP_UPDATE,info)
    try:
        run([SYSTEMCTL,"--no-block","start",APP_UPDATE_SERVICE])
    except (OSError,subprocess.SubprocessError):
        atomic_json(APP_UPDATE,{**info,"state":"failed","message":"Could not start application update service."})
        raise

def queue_update(source="manual", occurrence=None, auto_reboot=False, include_os=True, include_app=False):
    info={"state":"queued","message":"Scheduled update queued." if source=="scheduled" else "OS update queued.","time":utc_now(),
          "source":source,"boot_id":boot_id(),"auto_reboot":auto_reboot,"include_os":include_os,"include_app":include_app}
    if occurrence:
        info["occurrence"]=occurrence
    atomic_json(UPDATE,info)
    try:
        run([SYSTEMCTL,"--no-block","start",UPDATE_SERVICE])
    except (OSError,subprocess.SubprocessError):
        atomic_json(UPDATE,{**info,"state":"failed","message":"Could not start update service."})
        raise

def schedule_status():
    info=read_json(SCHEDULE_STATE,{"state":"never"})
    if info.get("state") in ("claimed","queued","running") and not update_busy():
        info={**info,"state":"interrupted","message":"Scheduled update did not report completion."}
    return info

def reboot_pending():
    return any(unit_state(unit) in ("active","activating","deactivating","reloading")
               for unit in (REBOOT_TIMER,REBOOT_SERVICE))

def rename_state(pending):
    info=read_json(RENAME,{"state":"never"})
    if info.get("state") in ("queued","running") and not pending:
        return {**info,"state":"interrupted","message":"Hostname change was interrupted. Check the actual hostname and the device journal before retrying."}
    return info

def status():
    cfg=read_json(CONFIG,{"url":None})
    try:
        raw=kioskctl("show",SERVICE,"-p","ActiveState","-p","MainPID","-p","NRestarts",check=False).stdout
        browser=dict(line.split("=",1) for line in raw.splitlines() if "=" in line)
    except (OSError,subprocess.SubprocessError):
        browser={}
    pending=reboot_pending()
    return {"ok":True,"url":cfg.get("url"),"rotation":cfg.get("rotation","normal"),"browser":browser,"update":update_state(),
            "reboot_pending":pending,"hostname_change":rename_state(pending),
            "schedule":schedule_settings(),"schedule_status":schedule_status(),
            "scheduler_available":unit_state(SCHEDULE_TIMER)=="active",
            "updater_available":updater_available(),"app_update":app_update_state(),
            "app_recovery_pending":APP_TRANSACTION.exists(),
            "reboot_required":os.path.exists("/run/reboot-required")}

def dispatch(data):
    action=data.get("action")
    if action=="status" and set(data)=={"action"}:
        return status()
    fields={"set_url":("url",validate_url),"set_rotation":("rotation",validate_rotation)}
    if type(action) is not str or action not in (*fields,"set_hostname","set_schedule","restart","reboot","update","app_update"):
        raise ValueError("Unsupported operation.")
    field=fields.get(action)
    if action=="set_schedule":
        expected={"action","enabled","weekday","time","auto_reboot","include_os","include_app"}
    else:
        expected={"action",field[0]} if field else ({"action","hostname"} if action=="set_hostname" else {"action"})
    if set(data)!=expected: raise ValueError("Invalid operation arguments.")
    value=field[1](data[field[0]]) if field else None
    hostname=validate_hostname(data["hostname"]) if action=="set_hostname" else None
    schedule=validate_schedule(data["enabled"],data["weekday"],data["time"],data["auto_reboot"],data["include_os"],data["include_app"]) if action=="set_schedule" else None
    with open(LOCK,"a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return {"ok":False,"message":"Another operation is in progress."}
        if update_busy():
            return {"ok":False,"message":"An update is in progress."}
        if reboot_pending():
            return {"ok":False,"message":"A reboot has already been queued."}
        if APP_TRANSACTION.exists() and action not in ("app_update","reboot"):
            return {"ok":False,"message":"An application activation needs recovery. Reboot or run application update recovery first."}
        if action=="app_update":
            if not updater_available():
                return {"ok":False,"message":"Install the signed application updater platform migration first."}
            queue_app_update()
            return {"ok":True,"message":"Application update queued. The admin page may briefly disconnect."}
        if action=="set_schedule":
            if schedule["enabled"] and schedule["include_app"] and not updater_available():
                return {"ok":False,"message":"Install the signed application updater before enabling application updates."}
            if schedule["enabled"] and unit_state(SCHEDULE_TIMER)!="active":
                return {"ok":False,"message":"Scheduler timer is not active. Install the scheduler migration first."}
            previous=schedule_settings()
            if any(previous.get(key)!=value for key,value in schedule.items()):
                atomic_json(SCHEDULE,{**schedule,"revision":uuid.uuid4().hex,"created_at":utc_now()})
            return {"ok":True,"message":"Automatic update schedule saved."}
        if action=="set_hostname":
            if hostname==socket.gethostname().lower():
                return {"ok":True,"message":"Hostname is unchanged."}
            old=socket.gethostname()
            info={"state":"queued","message":"Hostname change and reboot queued.","previous":old,"hostname":hostname}
            atomic_json(RENAME,info)
            try:
                run(["/usr/bin/systemd-run","--quiet","--collect","--unit=spaceland-kiosk-reboot",
                     "--on-active=5s","--timer-property=AccuracySec=1s","--timer-property=RemainAfterElapse=no",
                     "/usr/bin/python3",RENAME_SCRIPT,hostname])
            except (OSError,subprocess.SubprocessError):
                atomic_json(RENAME,{**info,"state":"failed","message":"Could not queue the hostname change."})
                return {"ok":False,"message":"Could not queue the hostname change."}
            return {"ok":True,"message":f"Changing hostname to {hostname} and rebooting. Reconnect using the new name or IP."}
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
            queue_update()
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
                if type(action) is not str or action not in ("status","set_url","set_rotation","set_hostname","set_schedule","restart","reboot","update","app_update"):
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
