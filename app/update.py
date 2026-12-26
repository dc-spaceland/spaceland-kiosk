"""Manual, bounded-scope OS/Chromium package update (v0.1)."""
import datetime, fcntl, os, shutil, subprocess
from common import UPDATE, LOCK, atomic_json
from control import kioskctl, SERVICE

def state(s,m):
    atomic_json(UPDATE,{"state":s,"message":m,"time":datetime.datetime.now(datetime.timezone.utc).isoformat()})

def apt(*args,capture=False):
    return subprocess.run(["/usr/bin/apt-get","-o","Dpkg::Lock::Timeout=30",
        "-o","Acquire::Retries=2","-o","Acquire::http::Timeout=30",
        "-o","Acquire::https::Timeout=30",*args],
        env={**os.environ,"DEBIAN_FRONTEND":"noninteractive","LC_ALL":"C"},
        text=True,stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,check=True)

def main():
    with open(LOCK,"a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        try:
            if shutil.disk_usage("/").free < 2*1024**3:
                state("failed","Less than 2 GiB free; update not started."); return 1
            state("running","Checking package lists.")
            apt("update")
            audit=subprocess.run(["/usr/bin/dpkg","--audit"],capture_output=True,text=True,check=True)
            if audit.stdout.strip():
                state("failed","dpkg reports unfinished package transactions; use SSH to investigate."); return 1
            state("running","Checking proposed package changes.")
            plan=apt("-s","upgrade","--with-new-pkgs",capture=True).stdout
            if any(line.startswith(("Remv ","Purg ")) for line in plan.splitlines()):
                state("failed","Package removals proposed; update deferred."); return 1
            if any("DOWNGRADED" in line for line in plan.splitlines()):
                state("failed","Package downgrade proposed; update deferred."); return 1
            state("running","Installing available OS and Chromium updates.")
            before=subprocess.run(["/usr/bin/dpkg-query","-W","-f=${Version}","chromium"],capture_output=True,text=True).stdout
            apt("-y","-o","Dpkg::Options::=--force-confold","upgrade","--with-new-pkgs")
            after=subprocess.run(["/usr/bin/dpkg-query","-W","-f=${Version}","chromium"],capture_output=True,text=True).stdout
            if before!=after:
                try: kioskctl("--no-block","restart",SERVICE)
                except Exception:
                    state("succeeded","Packages installed; restart Chromium manually. Review reboot requirements."); return 0
            state("succeeded","Packages installed. Review reboot requirements; no automatic reboot.")
            return 0
        except subprocess.CalledProcessError:
            state("failed","Package manager returned an error. Inspect the update service journal."); return 1
        except Exception:
            state("failed","Update interrupted or failed. Inspect the update service journal."); return 1
        finally:
            try: apt("clean")
            except Exception: pass
if __name__=="__main__": raise SystemExit(main())
