"""One accepted Unix socket connection; only exposes pi PAM verification."""
import json
import pwd
import socket
import struct

import PAM

MAX_REQUEST = 4096

def authenticate(password):
    def converse(auth, queries, data):
        replies = []
        for _prompt, kind in queries:
            if kind == PAM.PAM_PROMPT_ECHO_OFF:
                replies.append((password, 0))
            elif kind == PAM.PAM_PROMPT_ECHO_ON:
                replies.append(("pi", 0))
            elif kind in (PAM.PAM_ERROR_MSG, PAM.PAM_TEXT_INFO):
                replies.append(("", 0))
            else:
                return None
        return replies

    session = PAM.pam()
    session.start("spaceland-kiosk")
    session.set_item(PAM.PAM_USER, "pi")
    session.set_item(PAM.PAM_CONV, converse)
    try:
        session.authenticate()
        session.acct_mgmt()
        return True
    except PAM.error:
        return False

def handle(conn):
    conn.settimeout(5)
    peer = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                           struct.calcsize("3i"))
    _, uid, _ = struct.unpack("3i", peer)
    if uid != pwd.getpwnam("sk-web").pw_uid:
        return False
    with conn.makefile("rb") as request_file:
        raw = request_file.readline(MAX_REQUEST + 1)
    if not raw.endswith(b"\n") or len(raw) > MAX_REQUEST:
        return False
    request = json.loads(raw)
    if type(request) is not dict or set(request) != {"username", "password"}:
        return False
    if request["username"] != "pi" or type(request["password"]) is not str:
        return False
    password = request["password"]
    if not password or "\0" in password or len(password.encode("utf-8")) > 1024:
        return False
    return authenticate(password)

def main():
    # systemd passes its accepted AF_UNIX socket as stdin (fd 0).
    with socket.fromfd(0, socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        ok = False
        try:
            ok = handle(conn)
        except Exception:
            # Fail closed; never put request data or passwords in logs.
            pass
        try:
            conn.sendall(b'{"ok":true}\n' if ok else b'{"ok":false}\n')
        except OSError:
            pass

if __name__ == "__main__":
    main()
