"""HTTP server: static web UI + JSON API."""
import ipaddress
import json
import mimetypes
import os
import re
import socket
import ssl
import sys
import urllib.request
import threading
import traceback
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import osdep, auth, autoupdate, importer, jobs, missions, mods, profiles, publicapi, scoreboard, selfupdate, settings, steam, steamauth
from .util import DATA, STATIC, load_json, log, log_since, save_json

WEB_FILE = DATA / "web.json"
# host 0.0.0.0 = reachable at http://<server IP>:<port> (VPS); 127.0.0.1 = this PC / tunnel only.
# An existing data/web.json keeps whatever host it already has.
WEB_DEFAULTS = {"host": "0.0.0.0", "port": 8090, "certfile": "", "keyfile": ""}
LISTEN_CHOICES = ("0.0.0.0", "127.0.0.1", "::")
COOKIE = "fw_session"
MAX_BODY = 5 * 1024 * 1024

ROUTES = []


def route(method, pattern):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco


class ApiError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


# ====================================================================== API
@route("GET", "/api/me")
def api_me(h, body, q):
    s = h.session
    return {"user": s["user"], "role": s["role"], "steamid": s.get("steamid"),
            "method": s["method"], "avatar": s.get("avatar", ""),
            "platform": "windows" if osdep.IS_WIN else "linux"}


def owner_only(h, what="manage admins"):
    if h.session["role"] != "owner":
        raise ApiError(f"Only the owner can {what}.", 403)


def guard_profile(h, pid, data):
    """Admins may edit profiles, but not the fields that decide which program runs on this PC."""
    if h.session["role"] == "owner" or not isinstance(data, dict):
        return
    changed = profiles.owner_field_changes(pid, data)
    if changed:
        log(f"Blocked: admin {h.session['user']} tried to change {', '.join(changed)} of profile {pid}", "WARN")
        raise ApiError("เฉพาะเจ้าของเท่านั้นที่แก้ได้: " + ", ".join(changed), 403)


# ---- admins (owner only)
@route("GET", "/api/admins")
def api_admins(h, body, q):
    owner_only(h)
    return {"owner": auth.owner_info(), "admins": auth.list_admins(),
            "sessions": auth.active_sessions(), "has_password": auth.has_password()}


@route("POST", "/api/admins")
def api_admins_add(h, body, q):
    owner_only(h)
    sid = steamauth.resolve(body.get("text", ""))
    prof = steamauth.profile(sid)
    name = str(body.get("note") or "").strip() or prof["name"] or sid
    return auth.add_admin(sid, name, prof["avatar"], added_by=h.session["user"])


@route("DELETE", "/api/admins/(?P<sid>7656119[0-9]{10})")
def api_admins_remove(h, body, q, sid):
    owner_only(h)
    if not auth.remove_admin(sid, removed_by=h.session["user"]):
        raise ApiError("Not in the admin list.", 404)
    return {"ok": True}


@route("POST", "/api/logout")
def api_logout(h, body, q):
    auth.logout(h.token)
    h.extra_headers.append(("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"))
    return {"ok": True}


# ---- Discord scoreboard (OCAP recordings -> webhook)
@route("GET", "/api/scoreboard")
def api_scoreboard(h, body, q):
    return scoreboard.public()


@route("PUT", "/api/scoreboard")
def api_scoreboard_put(h, body, q):
    try:
        r = scoreboard.update(body)
    except ValueError as e:
        raise ApiError(str(e))
    log(f"Scoreboard settings changed by {h.session['user']}")
    return r


@route("POST", "/api/scoreboard/post")
def api_scoreboard_post(h, body, q):
    try:
        status = scoreboard.post_manual(str(body.get("key", "")))
    except (FileNotFoundError, RuntimeError) as e:
        raise ApiError(str(e))
    log(f"Scoreboard {body.get('key')} sent manually by {h.session['user']}")
    return {"status": status}


# ---- settings
@route("GET", "/api/settings")
def api_settings(h, body, q):
    return settings.public()


@route("PUT", "/api/settings")
def api_settings_put(h, body, q):
    owner_only(h, "change Settings (paths, Steam account)")
    return settings.update(body)


# ---- web access (owner only): the public domain(s) this panel is reached through
HOST_RX = re.compile(r"^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))*(:\d{1,5})?$")


@route("GET", "/api/web")
def api_web(h, body, q):
    owner_only(h)
    cfg = dict(WEB_DEFAULTS)
    cfg.update(load_json(WEB_FILE, {}))
    run_host, run_port = h.server.server_address[:2]
    return {"public_hosts": Handler.public_hosts, "host": cfg["host"], "port": int(cfg["port"]),
            "running_host": run_host, "running_port": run_port, "listen_choices": list(LISTEN_CHOICES),
            "https": bool(cfg.get("certfile") and cfg.get("keyfile")), "api_key": publicapi.has_key()}


@route("PUT", "/api/web")
def api_web_put(h, body, q):
    """public_hosts apply at once; port / listen address are saved and apply after a restart."""
    owner_only(h)
    cfg = load_json(WEB_FILE, {})
    if "public_hosts" in body:
        raw = body.get("public_hosts") or []
        if isinstance(raw, str):
            raw = re.split(r"[\s,]+", raw)
        hosts = []
        for x in raw:
            x = re.sub(r"^https?://", "", str(x).strip().lower()).rstrip("/")
            if not x:
                continue
            if not HOST_RX.match(x):
                raise ApiError(f"'{x}' is not a valid domain name or IP:port.")
            if x not in hosts:
                hosts.append(x)
        cfg["public_hosts"] = hosts
        Handler.public_hosts = hosts  # applies at once, no restart
    if "port" in body:
        try:
            port = int(body["port"])
        except (TypeError, ValueError):
            raise ApiError("Port must be a number.")
        if not 1 <= port <= 65535:
            raise ApiError("Port must be 1-65535.")
        cfg["port"] = port
    if "host" in body:
        if body["host"] not in LISTEN_CHOICES:
            raise ApiError("Listen address must be one of " + ", ".join(LISTEN_CHOICES))
        cfg["host"] = body["host"]
    save_json(WEB_FILE, cfg)
    run_host, run_port = h.server.server_address[:2]
    merged = dict(WEB_DEFAULTS, **cfg)
    restart = int(merged["port"]) != run_port or merged["host"] != run_host
    log(f"Web access changed by {h.session['user']}: listen {merged['host']}:{merged['port']}, "
        f"public {Handler.public_hosts or 'none'}" + (" (restart needed)" if restart else ""))
    return {"public_hosts": Handler.public_hosts, "host": merged["host"], "port": int(merged["port"]),
            "restart_needed": restart}


@route("POST", "/api/web/api-key")
def api_web_key_new(h, body, q):
    owner_only(h)
    key = publicapi.new_key()
    log(f"Public API key created by {h.session['user']}")
    return {"key": key}


@route("DELETE", "/api/web/api-key")
def api_web_key_revoke(h, body, q):
    owner_only(h)
    publicapi.revoke_key()
    log(f"Public API key revoked by {h.session['user']}")
    return {"ok": True}


# ---- steam / jobs
@route("POST", "/api/steamcmd/install")
def api_steamcmd_install(h, body, q):
    return jobs.get(steam.install_steamcmd().id).info()


@route("POST", "/api/steam/login")
def api_steam_login(h, body, q):
    return steam.steam_login_only(body.get("guard_code", "")).info()


@route("POST", "/api/server/update")
def api_server_update(h, body, q):
    with profiles._lock:
        on = [p["name"] for _, p, _ in profiles.running()]
        if on:
            raise ApiError("อัปเดตไฟล์เซิร์ฟ Arma 3 ไม่ได้ขณะเซิร์ฟเปิดอยู่: " + ", ".join(on) + " กด Stop ก่อน")
        return steam.update_server(body.get("guard_code", "")).info()


@route("GET", "/api/jobs")
def api_jobs(h, body, q):
    return jobs.all_jobs()


@route("GET", "/api/jobs/(?P<jid>[a-f0-9]+)")
def api_job(h, body, q, jid):
    j = jobs.get(jid)
    if not j:
        raise ApiError("job not found", 404)
    return j.info(int(q.get("since", ["0"])[0]))


@route("POST", "/api/jobs/(?P<jid>[a-f0-9]+)/input")
def api_job_input(h, body, q, jid):
    j = jobs.get(jid)
    if not j or not j.send_input(str(body.get("text", ""))):
        raise ApiError("job is not running")
    return {"ok": True}


@route("POST", "/api/jobs/(?P<jid>[a-f0-9]+)/kill")
def api_job_kill(h, body, q, jid):
    j = jobs.get(jid)
    return {"ok": bool(j and j.kill())}


# ---- mods
@route("GET", "/api/mods")
def api_mods(h, body, q):
    used = profiles.used_mod_ids()
    out = mods.all_mods()
    for m in out:
        m["used"] = m["id"] in used
        m["update_available"] = m["type"] == "steam" and bool(m.get("path")) and \
            (m.get("steam_updated") or 0) > (m.get("installed_updated") or 0)
        m["keys"] = [k.name for k in mods.mod_keys(m)]
    return out


@route("POST", "/api/mods/steam")
def api_mods_add_steam(h, body, q):
    ids = mods.parse_ids(body.get("text", ""))
    if not ids:
        raise ApiError("Paste a Workshop ID or link.")
    added = mods.add_steam(ids)
    return {"added": added, **_download_added(body, added)}


def _download_added(body, added):
    """Start downloading mods that were just added. They stay in the library when it can't start now."""
    if not body.get("download", True) or not added:
        return {"job": None}
    try:
        return {"job": mods.download([m["id"] for m in added], guard_code=body.get("guard_code", "")).info()}
    except RuntimeError as e:
        return {"job": None, "warning": f"เพิ่มม็อดแล้ว {len(added)} ตัว แต่ยังไม่ได้โหลด: {e}"}


@route("POST", "/api/mods/local")
def api_mods_add_local(h, body, q):
    return mods.add_local(body.get("path", ""), body.get("name", ""))


@route("POST", "/api/mods/scan-local")
def api_mods_scan(h, body, q):
    return {"added": mods.scan_local_folders()}


@route("POST", "/api/mods/import-preset")
def api_mods_import(h, body, q):
    ids, added = mods.import_launcher_preset(body.get("html", ""))
    result = {"ids": ids, "added": added, **_download_added(body, added)}
    if body.get("profile_id"):
        # like FASTER: the preset becomes the Server+Client list, in the preset's order
        p = profiles.get(body["profile_id"])
        library = {m["id"] for m in mods.all_mods()}
        ids = [i for i in ids if i in library]  # leaves out links that are not Arma 3 mods
        old = {e["id"]: e for e in p["mods"]}
        entries = [{"id": i, "client": True, "server": False, "hc": bool(old.get(i, {}).get("hc")), "opt": False}
                   for i in ids]
        for e in p["mods"]:
            if e["id"] not in ids and (e.get("server") or e.get("hc") or e.get("opt")):
                entries.append({**e, "client": False})
        profiles.update(p["id"], {"mods": entries})
    return result


@route("POST", "/api/mods/check-updates")
def api_mods_check(h, body, q):
    return {"outdated": mods.check_updates()}


@route("GET", "/api/mods/auto-update")
def api_autoupdate(h, body, q):
    return autoupdate.public()


@route("PUT", "/api/mods/auto-update")
def api_autoupdate_put(h, body, q):
    try:
        r = autoupdate.update(body)
    except (ValueError, TypeError) as e:
        raise ApiError(str(e))
    log(f"Mod auto-update settings changed by {h.session['user']}")
    return r


@route("POST", "/api/mods/auto-update/run")
def api_autoupdate_run(h, body, q):
    if autoupdate.public()["pending"]:
        raise ApiError("มีงานอัปเดตค้างอยู่แล้ว (รอรีสตาร์ท/กำลังโหลด)")
    autoupdate.run_now()
    log(f"Mod auto-update check started by {h.session['user']}")
    return {"ok": True}


@route("POST", "/api/mods/auto-update/cancel")
def api_autoupdate_cancel(h, body, q):
    log(f"Pending mod auto-update cancelled by {h.session['user']}")
    return autoupdate.cancel()


@route("POST", "/api/mods/auto-update/test")
def api_autoupdate_test(h, body, q):
    try:
        autoupdate.test_webhook()
    except RuntimeError as e:
        raise ApiError(str(e))
    return {"ok": True}


@route("POST", "/api/mods/download")
def api_mods_download(h, body, q):
    ids = body.get("ids") or []
    if not ids and not body.get("all"):
        raise ApiError("No Workshop mods selected.")
    if body.get("all"):
        ids = [m["id"] for m in mods.all_mods() if m["type"] == "steam"]
    if body.get("outdated_only"):
        outdated = set(mods.check_updates())
        ids = [i for i in ids if i in outdated or not (mods.get(i) or {}).get("path")]
        if not ids:
            return {"job": None, "message": "All mods are up to date."}
    with profiles._lock:  # no server can start while the old files are being deleted
        if body.get("purge"):
            profiles.require_mods_free(ids, "ลบแล้วโหลดใหม่")
        return {"job": mods.download(ids, purge=bool(body.get("purge")),
                                     guard_code=body.get("guard_code", "")).info()}


@route("POST", "/api/mods/delete")
def api_mods_delete(h, body, q):
    ids = body.get("ids") or []
    if body.get("all"):
        ids = [m["id"] for m in mods.all_mods()]
    with profiles._lock:
        profiles.require_mods_free(ids, "ลบม็อด")
        for i in ids:
            mods.delete(i)
    return {"deleted": len(ids)}


@route("POST", "/api/mods/purge-unused")
def api_mods_purge(h, body, q):
    with profiles._lock:
        keep = profiles.used_mod_ids(strict=True) | set(profiles.mods_in_use([m["id"] for m in mods.all_mods()]))
        return {"removed": mods.purge_unused(keep)}


@route("PUT", "/api/mods/(?P<mid>[A-Za-z0-9_]+)")
def api_mod_rename(h, body, q, mid):
    with profiles._lock:
        profiles.require_mods_free([mid], "เปลี่ยนชื่อม็อด")
        if not mods.get(mid):
            raise ApiError("mod not found", 404)
        mods.rename(mid, str(body.get("name", "")).strip() or mid)
    return mods.get(mid)


# ---- profiles
@route("GET", "/api/profiles")
def api_profiles(h, body, q):
    return profiles.list_profiles()


@route("POST", "/api/profiles")
def api_profiles_create(h, body, q):
    return profiles.create(body.get("name", ""), body.get("copy_from"))


@route("GET", "/api/profiles/(?P<pid>[a-f0-9]+)")
def api_profile(h, body, q, pid):
    return profiles.get(pid)


@route("PUT", "/api/profiles/(?P<pid>[a-f0-9]+)")
def api_profile_put(h, body, q, pid):
    guard_profile(h, pid, body)
    return profiles.update(pid, body)


@route("DELETE", "/api/profiles/(?P<pid>[a-f0-9]+)")
def api_profile_delete(h, body, q, pid):
    profiles.delete(pid)
    return {"ok": True}


@route("GET", "/api/profiles/(?P<pid>[a-f0-9]+)/preview")
def api_profile_preview(h, body, q, pid):
    return profiles.preview(pid)


@route("POST", "/api/profiles/(?P<pid>[a-f0-9]+)/save")
def api_profile_save(h, body, q, pid):
    if body.get("profile"):
        guard_profile(h, pid, body["profile"])
        profiles.update(pid, body["profile"])
    return {"dir": profiles.write_files(pid), "preview": profiles.preview(pid), "manual": profiles.get(pid)["manual"]}


@route("POST", "/api/profiles/(?P<pid>[a-f0-9]+)/take-form")
def api_profile_take_form(h, body, q, pid):
    p = profiles.take_form(pid, body.get("panel"), body.get("key", ""))
    return {"manual": p["manual"], "differences": profiles.differences(p)}


@route("POST", "/api/profiles/(?P<pid>[a-f0-9]+)/launch")
def api_profile_launch(h, body, q, pid):
    try:
        return profiles.launch(pid)
    except (RuntimeError, OSError) as e:
        log(f"Launch failed for profile {pid}: {e}", "ERROR")  # so it shows in Logs, not just a popup
        raise


@route("POST", "/api/profiles/(?P<pid>[a-f0-9]+)/stop")
def api_profile_stop(h, body, q, pid):
    return {"ok": profiles.stop(pid)}


@route("GET", "/api/profiles/(?P<pid>[a-f0-9]+)/rpt")
def api_profile_rpt(h, body, q, pid):
    return profiles.rpt(pid, int(q.get("offset", ["-1"])[0]), q.get("file", [None])[0])


@route("POST", "/api/profiles/(?P<pid>[a-f0-9]+)/keys/copy")
def api_keys_copy(h, body, q, pid):
    p = profiles.get(pid)
    ids = [e["id"] for e in p["mods"] if e.get("client") or e.get("opt") or e.get("server")]
    return {"copied": mods.copy_keys(ids)}


@route("POST", "/api/keys/clear")
def api_keys_clear(h, body, q):
    return {"removed": mods.clear_keys()}


@route("GET", "/api/missions")
def api_missions(h, body, q):
    return profiles.missions()


@route("GET", "/api/mods/progress")
def api_mods_progress(h, body, q):
    from . import progress
    return progress.current() or {"job": None, "items": {}}


@route("GET", "/api/missions/files")
def api_mission_files(h, body, q):
    return missions.listing()


@route("GET", "/api/missions/download")
def api_mission_download(h, body, q):
    try:
        f = missions.find(q.get("name", [""])[0])
    except FileNotFoundError as e:
        raise ApiError(str(e), 404)
    log(f"{h.session['user']} downloaded mission {f.name}")
    return f  # a Path is streamed as a file download


class _Counted:
    """The upload stream; remembers how much is still to come."""
    def __init__(self, h):
        self.h = h

    def read(self, n):
        data = self.h.rfile.read(n)
        self.h.unread -= len(data)
        return data


@route("POST", "/api/missions/upload")
def api_mission_upload(h, body, q):
    # raw file body (not JSON); name + overwrite come in the query string
    n = h._length()
    if n > missions.MAX_UPLOAD:
        raise ApiError(f"ไฟล์ใหญ่เกิน {missions.MAX_UPLOAD // (1024 * 1024)} MB", 413)
    s = h.session
    return missions.save(q.get("name", [""])[0], _Counted(h), n, q.get("overwrite", ["0"])[0] == "1",
                         f"{s['user']} ({s.get('steamid') or s['method']})")


@route("GET", "/api/status")
def api_status(h, body, q):
    return {"servers": profiles.status(), "jobs": [j for j in jobs.all_jobs() if j["status"] == "running"]}


@route("GET", "/api/import/faster")
def api_import_find(h, body, q):
    f = importer.find_config()
    return {"path": str(f) if f else None}


@route("POST", "/api/import/faster")
def api_import_faster(h, body, q):
    owner_only(h, "import FASTER settings")  # it overwrites Settings and profiles
    return importer.run(body.get("path") or None, overwrite=bool(body.get("overwrite")))


# ---- Arma Forge self-update (source fixed to the GitHub repo in selfupdate.py)
@route("GET", "/api/selfupdate")
def api_selfupdate(h, body, q):
    return selfupdate.status()


@route("POST", "/api/selfupdate/check")
def api_selfupdate_check(h, body, q):
    owner_only(h, "check for Arma Forge updates")
    return selfupdate.check()


@route("POST", "/api/selfupdate/apply")
def api_selfupdate_apply(h, body, q):
    owner_only(h, "update Arma Forge")
    return selfupdate.apply(body.get("sha"), h.session["user"])


@route("GET", "/api/log")
def api_log(h, body, q):
    return log_since(int(q.get("since", ["0"])[0]))


# ====================================================================== handler
class Handler(BaseHTTPRequestHandler):
    server_version = "ArmaForge"
    timeout = 120  # a connection that sends nothing must not hold a thread forever
    sys_version = ""
    secure = False
    public_hosts = []  # e.g. ["arma.example.com"] when served through Cloudflare Tunnel

    def log_message(self, fmt, *args):  # quiet default access log
        pass

    # ---------------------------------------------------------- helpers
    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        self.answered = True
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data: https:; style-src 'self'; script-src 'self'; frame-ancestors 'none'")
        for k, v in getattr(self, "extra_headers", []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_file(self, path):
        """Stream a file as a download, in chunks so big files don't fill the RAM."""
        with open(path, "rb") as fh:  # errors up to here still become a normal JSON error
            left = os.fstat(fh.fileno()).st_size
            self.answered = True
            ascii_name = re.sub(r'[^A-Za-z0-9 _.\-]', "_", path.name)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(left))
            self.send_header("Content-Disposition",
                             f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(path.name, safe='')}")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while left:
                    chunk = fh.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except OSError:  # browser cancelled; headers are out, so no error page can follow
                pass
            if left:
                self.close_connection = True

    def _token(self):
        try:
            c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return None
        return c[COOKIE].value if COOKIE in c else None

    def _is_https(self):
        return self.secure or self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def _body(self):
        n = self._length()
        if n > MAX_BODY:
            raise ApiError("request too large", 413)
        if not n:
            return {}
        raw = self.rfile.read(n)
        self.unread = 0
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise ApiError("invalid JSON")
        if not isinstance(data, dict):
            raise ApiError("the request body must be a JSON object")
        return data

    def _length(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0:
            raise ApiError("bad Content-Length")
        return n

    def _drain(self, limit):
        """Read what the browser is still sending. Closing with unread data resets the connection, and
        the browser would show "connection lost" instead of the real error."""
        left = min(self.unread, limit)
        try:
            while left > 0:
                got = self.rfile.read(min(256 * 1024, left))
                if not got:
                    break
                left -= len(got)
        except OSError:
            pass
        self.unread = 0

    def _error(self, code, msg):
        if self.answered:  # the answer was already (partly) sent, e.g. the browser went away
            self.close_connection = True
            return
        self._drain(missions.MAX_UPLOAD if getattr(self, "session", None) else 1024 * 1024)
        try:
            self._send(code, {"error": msg})
        except OSError:
            self.close_connection = True

    # ---------------------------------------------------------- dispatch
    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def _handle(self, method):
        self.extra_headers = []
        self.answered = False
        self.session = None
        self.unread = 0
        path = self.path
        try:
            self.unread = self._length()
            url = urlparse(self.path)
            path = url.path
            if path.startswith("/auth/steam") and method == "GET":
                return self._steam(path, parse_qs(url.query))
            if not path.startswith("/api/"):
                if method != "GET":
                    raise ApiError("not found", 404)
                return self._static(path)
            if path.startswith("/api/public/"):  # read-only, no login, this PC only
                fn = publicapi.ROUTES.get(path.rstrip("/"))
                if not fn or method != "GET":
                    raise ApiError("not found", 404)
                why = publicapi.allowed(self)
                if why:
                    raise ApiError(why, 403)
                return self._send(200, fn())
            if method != "GET":
                # CSRF protection: custom header + same-origin check
                if self.headers.get("X-FW") != "1":
                    raise ApiError("missing X-FW header", 403)
                origin = self.headers.get("Origin")
                allowed = {self.headers.get("Host"), self.headers.get("X-Forwarded-Host")}
                allowed.update(h.lower() for h in Handler.public_hosts)
                if origin and urlparse(origin).netloc.lower() not in {a.lower() for a in allowed if a}:
                    raise ApiError("cross-origin request blocked", 403)
            raw_upload = method == "POST" and path == "/api/missions/upload"  # route reads the file itself
            body = self._body() if method in ("POST", "PUT") and not raw_upload else {}
            if path == "/api/login" and method == "POST":
                return self._login(body)
            if path == "/api/setup":
                return self._setup(method, body)
            self.token = self._token()
            self.session = auth.check(self.token)
            if not self.session:
                raise ApiError("not logged in", 401)
            q = parse_qs(url.query)
            for m, rx, fn in ROUTES:
                if m == method:
                    mt = rx.match(path)
                    if mt:
                        if method != "GET":  # audit trail: who did what
                            s = self.session
                            log(f"[{s['role']}] {s['user']} ({s.get('steamid') or s['method']}) -> {method} {path}")
                        result = fn(self, body, q, **mt.groupdict())
                        if isinstance(result, Path):
                            return self._send_file(result)
                        return self._send(200, result)
            raise ApiError("not found", 404)
        except ApiError as e:
            self._error(e.code, str(e))
        except KeyError as e:
            self._error(404, f"not found: {e}")
        except (RuntimeError, ValueError, OSError) as e:
            self._error(400, str(e))
        except Exception as e:  # noqa: BLE001
            log(f"Unhandled error on {method} {path}: {e}\n{traceback.format_exc()}", "ERROR")
            self._error(500, "internal error, see the app log")

    def _ip(self):
        ip = self.client_address[0]
        if ip in publicapi.LOCAL_IPS and self.headers.get("Cf-Connecting-Ip"):
            ip = self.headers["Cf-Connecting-Ip"] + " (via Cloudflare)"
        return ip

    def _set_session_cookie(self, token):
        flags = "; Secure" if self._is_https() else ""
        self.extra_headers.append(("Set-Cookie", f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict{flags}"))

    def _local(self):
        """True only for a browser on this PC: loopback address, localhost Host, no proxy/tunnel headers."""
        return publicapi.is_local(self) is None

    def _setup(self, method, body):
        """First-run setup while no owner exists. Needs the one-time setup code from the console/log.
        body: {"code", "action": "password", "username", "password", "password2"}
           or {"code", "action": "steam"}  -> {"redirect": Steam sign-in URL}"""
        needed = auth.setup_pending()
        if method == "GET":
            return self._send(200, {"needed": needed, "platform": "windows" if osdep.IS_WIN else "linux"})
        if method != "POST":
            raise ApiError("not found", 404)
        if not needed:
            raise ApiError("Already set up. Sign in instead.", 409)
        action = body.get("action", "password")
        try:
            if action == "steam":
                auth.check_setup_code(body.get("code"))
                self._remember_setup_host()
                url = steamauth.login_url(self._base_url(), steamauth.new_state("setup"))
                return self._send(200, {"redirect": url})
            if action != "password":
                raise ApiError("unknown action")
            username, password = str(body.get("username", "")), str(body.get("password", ""))
            if password != str(body.get("password2", password)):
                raise ApiError("Passwords do not match.")
            auth.setup_password(username, password, body.get("code"))
        except auth.AlreadySetUp:
            raise ApiError("Already set up. Sign in instead.", 409)
        except auth.BadSetupCode as e:
            log(f"First-run setup: wrong setup code from {self._ip()}", "WARN")
            raise ApiError(str(e), 403)
        self._remember_setup_host()
        token = auth.login(username.strip(), password, self._ip())
        self._set_session_cookie(token)
        self._send(200, {"ok": True})

    def _remember_setup_host(self):
        """The address the owner used during setup is trusted for Steam sign-in from then on
        (e.g. http://203.0.113.5:8090 on a VPS with no domain). Only reachable with a valid setup code."""
        host = (self.headers.get("Host") or "").lower()
        name = host.split("]")[0] + "]" if host.startswith("[") else host.split(":")[0]
        if not host or name in ("localhost", "127.0.0.1", "[::1]") or not HOST_RX.match(host):
            return
        if host not in Handler.public_hosts:
            Handler.public_hosts = Handler.public_hosts + [host]
            cfg = load_json(WEB_FILE, {})
            cfg["public_hosts"] = Handler.public_hosts
            save_json(WEB_FILE, cfg)
            log(f"First-run setup: '{host}' saved as this panel's public address (Settings > Web access)")

    def _login(self, body):
        if not auth.has_password():
            raise ApiError("Password login is not set up. Sign in through Steam, or run " + osdep.SETUP_PASSWORD_HINT + " on the server PC.", 503)
        token = auth.login(str(body.get("username", "")), str(body.get("password", "")), self._ip())
        if not token:
            raise ApiError("Wrong username or password (or too many attempts, wait 5 minutes).", 401)
        self._set_session_cookie(token)
        self._send(200, {"ok": True})

    def _base_url(self):
        """Public base URL for Steam's return address. Only known hosts are accepted, so nobody can
        make us accept a Steam assertion that was issued for some other site."""
        host = (self.headers.get("Host") or "").lower()
        hosts = [h.lower() for h in Handler.public_hosts]
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host
        if host in hosts:
            pass
        elif self.headers.get("Cf-Connecting-Ip") and hosts:
            host = hosts[0]  # cloudflared rewrote Host to localhost
        elif name in ("localhost", "127.0.0.1", "[::1]") and not self.headers.get("Cf-Connecting-Ip"):
            pass
        elif self._host_is_our_ip(host):
            pass  # http://<this server's IP>:<port>, e.g. a VPS without a domain
        else:
            raise ApiError(f"Unknown host '{host}'. The owner can add it under Settings > Web access "
                           "(public domain), or in data/web.json.", 400)
        scheme = "https" if self._is_https() else "http"
        return f"{scheme}://{host}"

    def _host_is_our_ip(self, host):
        """Host is an IP literal equal to the local address this very connection came in on, so it
        is genuinely this server (no other site can get Steam to return to it). Not via proxies:
        behind NAT/proxies the public address is saved at setup or set in Settings instead."""
        if any(self.headers.get(x) for x in publicapi.PROXY_HEADERS):
            return False
        if host.startswith("["):
            name = host[1:host.find("]")]
        else:
            name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        try:
            want = ipaddress.ip_address(name)
            local = ipaddress.ip_address(self.connection.getsockname()[0].split("%")[0])
        except ValueError:
            return False
        if getattr(local, "ipv4_mapped", None):
            local = local.ipv4_mapped
        return want == local and not want.is_unspecified

    def _page(self, title, msg, redirect=None):
        meta = f'<meta http-equiv="refresh" content="0;url={redirect}">' if redirect else ""
        esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
        html = (f'<!DOCTYPE html><html><head><meta charset="utf-8">{meta}<title>{esc(title)}</title>'
                f'<link rel="stylesheet" href="/style.css"></head><body><div class="login"><div class="login-box">'
                f'<h1>{esc(title)}</h1><p>{esc(msg)}</p><a href="/">กลับหน้าล็อกอิน</a></div></div></body></html>')
        self._send(200, html.encode(), "text/html; charset=utf-8")

    def _steam(self, path, q):
        """Steam OpenID (no API key, nothing tied to any particular account or domain).
        /auth/steam                 sign in; only SteamIDs the owner added (or the owner) get in
        /auth/steam?purpose=link    signed-in owner links (or changes) their own Steam account
        First-run "make this Steam account the owner" starts from POST /api/setup (needs the setup code)."""
        one = {k: v[0] for k, v in q.items()}
        base = self._base_url()
        if path == "/auth/steam":
            purpose = one.get("purpose", "login")
            session = None
            if purpose == "link":
                session = self._token()
                s = auth.check(session)
                if not s or s["role"] != "owner":
                    return self._page("ทำไม่ได้", "ต้องเข้าสู่ระบบเป็นเจ้าของก่อน จึงจะผูกบัญชี Steam ได้")
            elif purpose != "login":
                raise ApiError("not found", 404)
            self.send_response(302)
            self.send_header("Location", steamauth.login_url(base, steamauth.new_state(purpose, session)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if path == steamauth.CALLBACK:
            st = steamauth.take_state(one.get("state"))
            if not st:
                return self._page("ล็อกอินไม่สำเร็จ", "ลิงก์ล็อกอินหมดอายุแล้ว ลองกดเข้าสู่ระบบด้วย Steam ใหม่อีกครั้ง")
            try:
                sid = steamauth.verify(one, base)
            except (ValueError, OSError) as e:
                log(f"Steam sign-in failed from {self._ip()}: {e}", "WARN")
                return self._page("ล็อกอินไม่สำเร็จ", str(e))
            prof = steamauth.profile(sid)
            if st["purpose"] == "setup":  # this state was only issued after a valid setup code
                try:
                    auth.setup_owner_steam(sid, prof["name"], prof["avatar"])
                except auth.AlreadySetUp:
                    return self._page("ตั้งค่าแล้ว", "มีเจ้าของอยู่แล้ว เข้าสู่ระบบตามปกติได้เลย")
            elif st["purpose"] == "link":
                # The state was issued to that owner session only, is single-use and expires in
                # 10 min. (The SameSite=Strict cookie is not sent on Steam's cross-site redirect.)
                s = auth.check(st["session"])
                if not s or s["role"] != "owner":
                    return self._page("ทำไม่ได้", "เซสชันเจ้าของหมดอายุหรือเปลี่ยนไป ลองใหม่จากหน้า Admins")
                if auth.role_for(sid) == "admin":
                    auth.remove_admin(sid, removed_by=s["user"])  # becomes the owner instead
                auth.set_owner(sid, prof["name"], prof["avatar"])
                log(f"Owner {s['user']} linked Steam account {prof['name']} ({sid}) as owner")
                return self._page("ผูกบัญชีแล้ว", f"บัญชี Steam {prof['name'] or sid} เป็นเจ้าของแล้ว", redirect="/#admins")
            token = auth.steam_login(sid, prof["name"], prof["avatar"], self._ip())
            if not token:
                return self._page("ไม่มีสิทธิ์เข้าใช้งาน",
                                  f"บัญชี Steam {prof['name'] or ''} ({sid}) ไม่ได้อยู่ในรายชื่อแอดมิน ติดต่อเจ้าของเซิร์ฟเพื่อขอสิทธิ์")
            self._set_session_cookie(token)
            return self._page("เข้าสู่ระบบแล้ว", "กำลังพาไปหน้าแรก…", redirect="/")
        raise ApiError("not found", 404)

    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        f = (STATIC / path.lstrip("/")).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file():
            raise ApiError("not found", 404)
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype)


def _lan_ips():
    ips = []
    try:  # the address the OS would use to reach the internet (connect() on UDP sends nothing)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ips.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.append(info[4][0])
    except OSError:
        pass
    out = []
    for ip in ips:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if not a.is_loopback and not a.is_link_local and ip not in out:
            out.append(ip)
    return out


def _public_ip():
    """Best effort, 3 s. Set ARMA_FORGE_NO_PUBLIC_IP=1 to skip asking an outside service."""
    if os.environ.get("ARMA_FORGE_NO_PUBLIC_IP"):
        return None
    try:
        req = urllib.request.Request("https://api.ipify.org", headers={"User-Agent": "ArmaForge"})
        with urllib.request.urlopen(req, timeout=3) as r:
            ip = r.read(64).decode().strip()
        return ip if ipaddress.ip_address(ip).is_global else None
    except (OSError, ValueError):
        return None


def startup_banner(cfg, scheme):
    """Tell whoever started the panel where to open it, plus the first-run setup code if needed."""
    port, listen = int(cfg["port"]), cfg["host"]
    urls = [(f"{scheme}://localhost:{port}", "this computer")]
    if listen in ("0.0.0.0", "::"):
        lan = _lan_ips()
        pub = _public_ip()
        if pub and pub not in lan:
            urls.append((f"{scheme}://{pub}:{port}", "internet (public IP; open the port in the firewall)"))
        for ip in lan:
            kind = "internet (public IP)" if ipaddress.ip_address(ip).is_global else "local network (LAN)"
            urls.append((f"{scheme}://{ip}:{port}", kind))
    elif listen not in ("127.0.0.1", "localhost"):
        urls.append((f"{scheme}://{listen}:{port}", "listen address"))
    for hst in Handler.public_hosts:
        urls.append((f"https://{hst}" if ":" not in hst else f"{scheme}://{hst}", "public address (Settings)"))

    bar = "=" * 66
    lines = ["", bar, "  Arma Forge is running. Open it in a browser:"]
    lines += [f"    {u:<34} {k}" for u, k in urls]
    if listen in ("127.0.0.1", "localhost"):
        lines.append(f"  (listening on {listen} only: other machines can't reach it directly)")
    code = auth.new_setup_code()
    if code:
        lines += ["", "  FIRST-RUN SETUP - no owner account yet.",
                  f"  Setup code:  {code}",
                  "  Open the panel, enter this code and create the owner login (or use Steam).",
                  "  The code works once and is replaced at every restart until setup is done.",
                  f"  (Console fallback: {osdep.SETUP_PASSWORD_HINT})"]
    lines += [bar, ""]
    for ln in lines:
        log(ln) if ln.strip() else print(ln, flush=True)


class WebServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, handler)

    def server_bind(self):
        if self.address_family == socket.AF_INET6:  # "::" = IPv6 and IPv4
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()

    def handle_error(self, request, client_address):
        """A browser that closes a connection early is normal: no traceback for that."""
        e = sys.exc_info()[1]
        if not isinstance(e, OSError):
            log(f"Web connection error from {client_address[0]}: {e!r}", "WARN")


def serve():
    cfg = dict(WEB_DEFAULTS)
    cfg.update(load_json(WEB_FILE, {}))
    Handler.public_hosts = list(cfg.get("public_hosts") or [])
    # On Windows SO_REUSEADDR lets a second copy bind the same port and silently share it, so it stays
    # off there. On Linux it only allows re-binding over TIME_WAIT leftovers (a second listener is still
    # refused); without it a quick restart (systemd, crash loop) fails for ~60 s with "address in use".
    WebServer.allow_reuse_address = not osdep.IS_WIN
    try:
        httpd = WebServer((cfg["host"], int(cfg["port"])), Handler)
    except OSError as e:
        log(f"Can't listen on {cfg['host']} port {cfg['port']} - is Arma Forge already running? ({e})", "ERROR")
        raise SystemExit(1)
    scheme = "http"
    if cfg.get("certfile") and cfg.get("keyfile"):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cfg["certfile"], cfg["keyfile"])
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True,
                                       do_handshake_on_connect=False)  # done per connection, in its own thread
        Handler.secure = True
        scheme = "https"
    if settings.get().get("check_mod_updates_on_start"):
        def check_on_start():
            try:
                mods.check_updates()
            except RuntimeError as e:
                log(f"Mod update check on start failed: {e}", "WARN")
        threading.Thread(target=check_on_start, daemon=True).start()
    scoreboard.start()
    autoupdate.start()
    selfupdate.start()
    startup_banner(cfg, scheme)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("Shutting down")
