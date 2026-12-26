"""Shared manual/scheduled, bounded-scope OS/Chromium package update."""
import fcntl
import os
import shutil
import subprocess

from common import UPDATE, SCHEDULE_STATE, LOCK, atomic_json, read_json, utc_now, boot_id
from control import kioskctl, SERVICE, SYSTEMCTL, run, APP_UPDATER, updater_available

def job_context():
    queued=read_json(UPDATE,{})
    if queued.get("state")=="queued" and queued.get("source")=="scheduled":
        claim=read_json(SCHEDULE_STATE,{})
        if (queued.get("boot_id")!=boot_id() or claim.get("state")!="claimed" or
                claim.get("occurrence")!=queued.get("occurrence")):
            raise ValueError("Scheduled update claim is missing or from a previous boot.")
        return {"source":"scheduled","occurrence":claim["occurrence"],
                "revision":claim["revision"],"date":claim["date"],
                "auto_reboot":queued.get("auto_reboot") is True,
                "include_os":queued.get("include_os",True) is True,
                "include_app":queued.get("include_app",False) is True}
    return {"source":"manual","auto_reboot":False,"include_os":True,"include_app":False}

def state(job,s,m):
    info={**job,"state":s,"message":m,"time":utc_now()}
    atomic_json(UPDATE,info)
    if job["source"]=="scheduled":
        atomic_json(SCHEDULE_STATE,info)

def apt(*args,capture=False):
    return subprocess.run(["/usr/bin/apt-get","-o","Dpkg::Lock::Timeout=30",
        "-o","Acquire::Retries=2","-o","Acquire::http::Timeout=30",
        "-o","Acquire::https::Timeout=30",*args],
        env={**os.environ,"DEBIAN_FRONTEND":"noninteractive","LC_ALL":"C"},
        text=True,stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,check=True)

def install_packages(job):
    """Return (exit code, safe to consider scheduled reboot)."""
    if shutil.disk_usage("/").free < 2*1024**3:
        state(job,"failed","Less than 2 GiB free; update not started."); return 1,False
    state(job,"running","Checking package lists.")
    apt("update")
    audit=subprocess.run(["/usr/bin/dpkg","--audit"],capture_output=True,text=True,check=True)
    if audit.stdout.strip():
        state(job,"failed","dpkg reports unfinished package transactions; use SSH to investigate."); return 1,False
    state(job,"running","Checking proposed package changes.")
    plan=apt("-s","upgrade","--with-new-pkgs",capture=True).stdout
    if any(line.startswith(("Remv ","Purg ")) for line in plan.splitlines()):
        state(job,"failed","Package removals proposed; update deferred."); return 1,False
    if any("DOWNGRADED" in line for line in plan.splitlines()):
        state(job,"failed","Package downgrade proposed; update deferred."); return 1,False
    state(job,"running","Installing available OS and Chromium updates.")
    before=subprocess.run(["/usr/bin/dpkg-query","-W","-f=${Version}","chromium"],capture_output=True,text=True).stdout
    apt("-y","-o","Dpkg::Options::=--force-confold","upgrade","--with-new-pkgs")
    after=subprocess.run(["/usr/bin/dpkg-query","-W","-f=${Version}","chromium"],capture_output=True,text=True).stdout
    if before!=after:
        try: kioskctl("--no-block","restart",SERVICE)
        except Exception:
            state(job,"succeeded","Packages installed; restart Chromium manually. Review reboot requirements."); return 0,False
    return 0,True

def finish(job):
    if job["source"]=="scheduled" and job.get("include_os",True) and job["auto_reboot"] and os.path.exists("/run/reboot-required"):
        try:
            run(["/usr/bin/systemd-run","--quiet","--collect","--unit=spaceland-kiosk-reboot",
                 "--on-active=5s","--timer-property=AccuracySec=1s","--timer-property=RemainAfterElapse=no",
                 SYSTEMCTL,"reboot"])
        except (OSError,subprocess.SubprocessError):
            state(job,"succeeded","Packages installed; automatic reboot could not be queued. Reboot manually.")
        else:
            state(job,"succeeded","Scheduled updates succeeded; required reboot queued.")
    else:
        message=("Selected updates completed. Review reboot requirements; no automatic reboot."
                 if job.get("include_app") else "Packages installed. Review reboot requirements; no automatic reboot.")
        state(job,"succeeded",message)

def main():
    with open(LOCK,"a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try:
            job=job_context()
        except ValueError as exc:
            claim=read_json(SCHEDULE_STATE,{})
            orphan={**claim,"state":"interrupted","time":utc_now(),"message":str(exc)}
            atomic_json(SCHEDULE_STATE,orphan)
            atomic_json(UPDATE,{**orphan,"source":"scheduled"})
            return 1
        # OS packages first, then the signed application. A failed or
        # partially completed selected scope prevents automatic reboot.
        if job.get("include_os",True):
            try:
                result,finished=install_packages(job)
            except subprocess.CalledProcessError:
                state(job,"failed","Package manager returned an error. Inspect the update service journal."); return 1
            except Exception:
                state(job,"failed","Update interrupted or failed. Inspect the update service journal."); return 1
            finally:
                try: apt("clean")
                except Exception: pass
            if not finished:
                return result
        if job.get("include_app",False):
            state(job,"running","Checking signed application release.")
            try:
                if not updater_available():
                    raise RuntimeError("Signed updater is unavailable.")
                # The stable bootstrap inherits this exact lock descriptor;
                # no lock release/race between OS and application scopes.
                fd=lock.fileno()
                subprocess.run(["/usr/bin/python3",APP_UPDATER,"scheduled",str(fd)],
                               pass_fds=(fd,),check=True,timeout=900)
            except (OSError,RuntimeError,subprocess.SubprocessError):
                state(job,"failed","Scheduled application update failed. Inspect application update status and journal."); return 1
        finish(job)
        return 0

if __name__=="__main__": raise SystemExit(main())
