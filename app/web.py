"""Server-rendered HTTPS administration MVP. No root access."""
import base64, hashlib, ipaddress, os, secrets, socket, sqlite3, time
from pathlib import Path
from urllib.parse import urlsplit
import psutil
from flask import Flask, abort, make_response, redirect, render_template, request, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from common import AUTH, CONTROL, STATE, rpc, hostname_aliases
from setup_navigation import NavigationTracker, valid_token

APP_VERSION="0.1.10"
DB=STATE/"web/sessions.db"
COOKIE="sk_session"
app=Flask(__name__)
setup_navigation = NavigationTracker()
# Embed the small original logo from a local asset. The same markup also
# works on the loopback setup screen, whose HTTP routes intentionally permit
# only the setup page and its stylesheet. No extra route or external request.
BRAND_LOGO="data:image/webp;base64,"+base64.b64encode(
    (Path(__file__).resolve().parent/"static/starman.webp").read_bytes()
).decode("ascii")

@app.context_processor
def brand_context():
    return {"brand_logo":BRAND_LOGO,"app_version":APP_VERSION}

app.config["MAX_CONTENT_LENGTH"]=16384
app.wsgi_app=ProxyFix(app.wsgi_app,x_for=1,x_proto=1)
def db():
    c=sqlite3.connect(DB,timeout=5)
    c.row_factory=sqlite3.Row
    c.executescript("""
        CREATE TABLE IF NOT EXISTS session(id TEXT PRIMARY KEY, csrf TEXT NOT NULL, actor TEXT, created REAL NOT NULL, seen REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS failure(source TEXT NOT NULL, stamp REAL NOT NULL);
    """)
    return c

def digest(v): return hashlib.sha256(v.encode()).hexdigest()
def get_session():
    raw=request.cookies.get(COOKIE,"")
    if not raw or len(raw)>128: return None
    t=time.time()
    with db() as c:
        row=c.execute("SELECT * FROM session WHERE id=?",(digest(raw),)).fetchone()
        if row is None: return None
        if t-row["seen"]>1800 or t-row["created"]>28800:
            c.execute("DELETE FROM session WHERE id=?",(row["id"],)); return None
        if t-row["seen"]>60:
            c.execute("UPDATE session SET seen=? WHERE id=?",(t,row["id"]))
        return dict(row)
def new_session(actor=None,old=None):
    raw=secrets.token_urlsafe(32); csrf=secrets.token_urlsafe(32); now=time.time()
    with db() as c:
        c.execute("DELETE FROM session WHERE seen<? OR created<?",(now-1800,now-28800))
        if old: c.execute("DELETE FROM session WHERE id=?",(old["id"],))
        c.execute("INSERT INTO session VALUES(?,?,?,?,?)",(digest(raw),csrf,actor,now,now))
    return raw,csrf
def cookie(response,raw):
    response.set_cookie(COOKIE,raw,secure=True,httponly=True,samesite="Strict",max_age=28800)
    return response
def csrf_valid(s):
    return s and secrets.compare_digest(s["csrf"].encode(),request.form.get("csrf","").encode())
def local_addresses():
    result=[]
    for name,addrs in psutil.net_if_addrs().items():
        if name=="lo": continue
        for a in addrs:
            if a.family not in (socket.AF_INET,socket.AF_INET6): continue
            ip=a.address.split("%")[0]
            try:
                obj=ipaddress.ip_address(ip)
                if not (obj.is_loopback or obj.is_link_local or obj.is_unspecified): result.append(ip)
            except ValueError: pass
    return result
def hostnames():
    return hostname_aliases() | {"localhost","127.0.0.1","::1",*(ip.lower() for ip in local_addresses())}
@app.before_request
def validate_request():
    try: host=urlsplit("//"+request.host).hostname
    except ValueError: abort(400)
    if not host or host.lower().rstrip(".") not in hostnames(): abort(400)
    if not request.is_secure and (request.remote_addr!="127.0.0.1" or request.path not in ("/setup","/static/style.css")): abort(403)
    if request.method=="POST":
        origin=request.headers.get("Origin")
        if origin and origin.lower()!="https://"+request.host.lower():
            app.logger.warning("POST rejected: %s", "null Origin" if origin=="null" else "Origin mismatch")
            abort(403)
@app.after_request
def headers(response):
    response.headers["Cache-Control"]="no-store"
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Referrer-Policy"]="same-origin"
    response.headers["Content-Security-Policy"]="default-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response
@app.errorhandler(403)
def forbidden(error):
    return render_template("forbidden.html", message="This request could not be verified. Open the sign-in page again and retry."),403

@app.get("/setup")
def setup():
    if request.remote_addr not in ("127.0.0.1","::1"): abort(404)
    # Only the local launcher probes navigation liveness. Keep the normal
    # untagged health check and setup document unchanged.
    launch = request.args.get("launch")
    probe = request.args.get("probe")
    if probe is not None:
        if launch is not None or not valid_token(probe): abort(400)
        return "", 204 if setup_navigation.confirmed(probe) else 202
    if launch is not None and not valid_token(launch): abort(400)
    try: fingerprint=(STATE/"certificate-fingerprint").read_text().strip()
    except OSError: fingerprint="Unavailable"
    page = render_template("setup.html",hostname=socket.gethostname(),
                           addresses=local_addresses(),fingerprint=fingerprint)
    if launch is not None and request.method == "GET":
        setup_navigation.observe(launch)
    return page

def throttled(source):
    with db() as c:
        c.execute("DELETE FROM failure WHERE stamp<?",(time.time()-300,))
        return (c.execute("SELECT count(*) FROM failure WHERE source=?",(source,)).fetchone()[0]>=5 or
                c.execute("SELECT count(*) FROM failure").fetchone()[0]>=30)
@app.route("/login",methods=["GET","POST"])
def login():
    s=get_session()
    if s and s["actor"]: return redirect(url_for("dashboard"))
    if request.method=="GET":
        if s: return render_template("login.html",csrf=s["csrf"],error=None)
        raw,csrf=new_session()
        return cookie(make_response(render_template("login.html",csrf=csrf,error=None)),raw)
    if not csrf_valid(s):
        app.logger.warning("Login rejected: %s", "missing or expired session" if not s else "CSRF mismatch")
        # Do not authenticate or reuse a mismatched token. Offer a fresh GET.
        return render_template("forbidden.html", message="Your sign-in session could not be verified. Open the sign-in page again and retry. If the problem continues, check that cookies are enabled for this kiosk."),403
    source=request.remote_addr or "unknown"
    if throttled(source):
        return render_template("login.html",csrf=s["csrf"],error="Too many attempts. Wait five minutes."),429
    username=request.form.get("username","")
    password=request.form.get("password","")
    ok=False
    try:
        if username=="pi" and 0<len(password.encode("utf-8"))<=1024 and "\0" not in password:
            ok=rpc(AUTH,{"username":"pi","password":password},timeout=16).get("ok") is True
    except (OSError,ValueError): pass
    if not ok:
        with db() as c: c.execute("INSERT INTO failure VALUES(?,?)",(source,time.time()))
        app.logger.warning("Local admin login rejected")
        return render_template("login.html",csrf=s["csrf"],error="Sign-in failed."),401
    app.logger.info("Local admin login accepted")
    raw,_=new_session("pi",s)
    return cookie(redirect(url_for("dashboard")),raw)
@app.post("/logout")
def logout():
    s=get_session()
    if not csrf_valid(s) or not s["actor"]: abort(403)
    with db() as c: c.execute("DELETE FROM session WHERE id=?",(s["id"],))
    res=redirect(url_for("login")); res.delete_cookie(COOKIE,secure=True,httponly=True,samesite="Strict")
    return res

def metrics():
    memory=psutil.virtual_memory(); disk=psutil.disk_usage("/")
    try: temp=round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text())/1000,1)
    except (OSError,ValueError): temp=None
    return {"host":socket.gethostname(),"ips":local_addresses(),"uptime":int(time.time()-psutil.boot_time()),
            "cpu":psutil.cpu_percent(interval=0.1),"memory":memory.percent,"disk":disk.percent,
            "disk_free":round(disk.free/1024**3,2),"temp":temp}
@app.get("/")
def dashboard():
    s=get_session()
    if not s or not s["actor"]: return redirect(url_for("login"))
    try: status=rpc(CONTROL,{"action":"status"})
    except (OSError,ValueError): status={"ok":False,"message":"Control service unavailable."}
    return render_template("dashboard.html",csrf=s["csrf"],status=status,m=metrics(),
                           version=APP_VERSION,notice=request.args.get("notice","")[:180],
                           failed=request.args.get("failed")=="1")
@app.post("/action")
def action():
    s=get_session()
    if not s or not s["actor"]: return redirect(url_for("login"))
    if not csrf_valid(s): abort(403)
    a=request.form.get("action","")
    if a not in ("set_url","set_rotation","set_hostname","set_schedule","restart","reboot","update","app_update"): abort(400)
    if a in ("set_hostname","reboot","update","app_update") and request.form.get("confirm")!="yes":
        return redirect(url_for("dashboard",notice="Confirm the requested operation first.",failed=1))
    payload={"action":a}
    if a=="set_url": payload["url"]=request.form.get("url","")
    if a=="set_rotation": payload["rotation"]=request.form.get("rotation","")
    if a=="set_hostname": payload["hostname"]=request.form.get("hostname","")
    if a=="set_schedule":
        payload.update(enabled=request.form.get("enabled")=="yes",weekday=request.form.get("weekday",""),
                       time=request.form.get("time",""),auto_reboot=request.form.get("auto_reboot")=="yes",
                       include_os=request.form.get("include_os")=="yes",include_app=request.form.get("include_app")=="yes")
    try: result=rpc(CONTROL,payload)
    except (OSError,ValueError): result={"ok":False,"message":"Control service unavailable."}
    return redirect(url_for("dashboard",notice=result.get("message","Operation requested."),failed=0 if result.get("ok") else 1))
