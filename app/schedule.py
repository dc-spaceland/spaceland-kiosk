"""Short systemd timer tick: claim one local weekly OS update occurrence."""
import datetime as dt
import fcntl
from zoneinfo import ZoneInfo

from common import LOCK, APP_TRANSACTION, SCHEDULE_STATE, atomic_json, read_json, schedule_settings, utc_now
from control import queue_update, reboot_pending, update_busy

WINDOW = dt.timedelta(minutes=30)

def local_zone():
    with open("/etc/localtime", "rb") as tz:
        return ZoneInfo.from_file(tz)

def valid_local_start(day, clock, zone):
    """First valid instant for a local wall time; first fold for repeated times."""
    wall = dt.datetime.combine(day, dt.time.fromisoformat(clock))
    for minute in range(181):
        local = wall + dt.timedelta(minutes=minute)
        candidates = []
        for fold in (0, 1):
            candidate = local.replace(tzinfo=zone, fold=fold)
            utc = candidate.astimezone(dt.timezone.utc)
            if utc.astimezone(zone).replace(tzinfo=None) == local:
                candidates.append(utc)
        if candidates:
            return min(candidates)
    raise ValueError("Could not resolve scheduled local time.")

def due_occurrence(now, cfg):
    """Find most recent selected weekly slot, excluding pre-configuration slots."""
    if not cfg.get("enabled"):
        return None
    day = now.date() - dt.timedelta(days=(now.weekday()-cfg["weekday"]) % 7)
    slot = valid_local_start(day, cfg["time"], now.tzinfo)
    utc = now.astimezone(dt.timezone.utc)
    if slot > utc:
        day -= dt.timedelta(days=7)
        slot = valid_local_start(day, cfg["time"], now.tzinfo)
    if slot < dt.datetime.fromisoformat(cfg["created_at"]):
        return None
    return {"revision":cfg["revision"],"date":day.isoformat(),
            "occurrence":cfg["revision"]+":"+day.isoformat(),
            "missed":utc-slot>WINDOW}

def tick(now=None):
    with open(LOCK,"a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # Retry at the next minute until the occurrence window closes.
        cfg=schedule_settings()
        if not cfg.get("enabled"):
            return 0
        due=due_occurrence(now or dt.datetime.now(local_zone()),cfg)
        if due is None:
            return 0
        last=read_json(SCHEDULE_STATE,{})
        if last.get("revision")==due["revision"] and last.get("date","")>=due["date"]:
            return 0
        info={k:due[k] for k in ("revision","date","occurrence")}
        if due["missed"]:
            atomic_json(SCHEDULE_STATE,{**info,"state":"missed","time":utc_now(),
                         "message":"Scheduled update missed its 30-minute start window."})
            return 0
        if APP_TRANSACTION.exists() or update_busy() or reboot_pending():
            return 0
        # Claim durably before starting the existing worker; no duplicate if
        # the machine restarts during the claim or the DST hour repeats.
        atomic_json(SCHEDULE_STATE,{**info,"state":"claimed","time":utc_now(),
                    "message":"Scheduled update claimed."})
        try:
            queue_update("scheduled",due["occurrence"],cfg["auto_reboot"],cfg.get("include_os",True),cfg.get("include_app",False))
        except Exception as exc:
            atomic_json(SCHEDULE_STATE,{**info,"state":"failed","time":utc_now(),
                        "message":"Could not start scheduled update."})
            print(f"Scheduled update could not start: {type(exc).__name__}",flush=True)
            return 1
        return 0

if __name__=="__main__":
    raise SystemExit(tick())
