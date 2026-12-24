"""Accounts and sessions.

- Owner: signs in with Steam (once linked) or with the backup password (data/auth.json).
  Only the owner can manage the admin list.
- Admins: SteamID64s in data/admins.json, sign in with Steam only.
Sessions live in memory; every request re-checks the SteamID against the admin list,
so removing an admin logs them out immediately."""
import functools
import hashlib
import hmac
import secrets
import threading
import time

from .util import DATA, load_json, log, save_json

AUTH_FILE = DATA / "auth.json"
ADMINS_FILE = DATA / "admins.json"
ITERATIONS = 600_000
SESSION_TTL = 12 * 3600

_sessions = {}
_lock = threading.Lock()
_failures = []  # failed password logins (global: behind a tunnel every client looks like 127.0.0.1)
MAX_FAILURES = 10
WINDOW = 300


# ---------------------------------------------------------------- password (owner backup)
def is_configured():
    return AUTH_FILE.exists() or bool(owner_steamid())


def has_password():
    return AUTH_FILE.exists()


def _hash(password, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations).hex()


def set_password(username, password):
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters.")
    salt = secrets.token_hex(16)
    save_json(AUTH_FILE, {"username": username, "salt": salt, "iterations": ITERATIONS,
                          "hash": _hash(password, salt, ITERATIONS)})
    with _lock:
        for t in [t for t, s in _sessions.items() if s["method"] == "password"]:
            _sessions.pop(t, None)


# ---------------------------------------------------------------- first-run setup
# While no owner exists (no password and no owner SteamID), a one-time setup code is printed to the
# console/log at start. Only someone who can read the server's console or log file can use it to
# become the owner, from any browser (VPS over http://IP:port included). It stops working the moment
# an owner exists, and a new one is made at every start while setup is still pending.
_setup_lock = threading.Lock()
_setup_code = None
_setup_failures = []
CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # no 0/O, 1/I


class AlreadySetUp(Exception):
    pass


class BadSetupCode(Exception):
    pass


def setup_pending():
    return not is_configured()


def new_setup_code():
    """Make (and return) this run's setup code, if setup is still pending."""
    global _setup_code
    with _setup_lock:
        if is_configured():
            _setup_code = None
            return None
        raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))  # ~60 bits
        _setup_code = raw
        return "-".join(raw[i:i + 4] for i in range(0, 12, 4))


def _normalize(code):
    return "".join(ch for ch in str(code or "").upper() if ch.isalnum())


def check_setup_code(code):
    """Raises BadSetupCode / AlreadySetUp. Rate limited like password logins."""
    now = time.time()
    with _setup_lock:
        if is_configured():
            raise AlreadySetUp()
        _setup_failures[:] = [t for t in _setup_failures if now - t < WINDOW]
        if len(_setup_failures) >= MAX_FAILURES:
            raise BadSetupCode("Too many wrong setup codes. Wait 5 minutes.")
        if not _setup_code or not hmac.compare_digest(_normalize(code), _setup_code):
            _setup_failures.append(now)
            raise BadSetupCode("Wrong setup code. Copy it from the server console or data/arma-forge.log.")


def _use_code():
    global _setup_code
    _setup_code = None


def setup_password(username, password, code):
    global _setup_code
    username = (username or "").strip()
    if not username or len(username) > 64:
        raise ValueError("Username must be 1-64 characters.")
    if len(password or "") < 10:
        raise ValueError("Password must be at least 10 characters.")
    check_setup_code(code)
    with _setup_lock:
        if is_configured():
            raise AlreadySetUp()
        set_password(username, password)
        _use_code()
    log(f"First-run setup: owner password created for '{username}' (setup code used)")


def setup_owner_steam(steamid, name="", avatar=""):
    """Called after Steam confirmed the sign-in that a valid setup code started."""
    with _setup_lock:
        if is_configured():
            raise AlreadySetUp()
        set_owner(steamid, name, avatar)
        _use_code()
    log(f"First-run setup: Steam account {name} ({steamid}) is now the owner (setup code used)")


def locked_out():
    now = time.time()
    with _lock:
        _failures[:] = [t for t in _failures if now - t < WINDOW]
        return len(_failures) >= MAX_FAILURES


def login(username, password, ip):
    if locked_out():
        log(f"Login blocked (too many failures) from {ip}", "WARN")
        return None
    a = load_json(AUTH_FILE, None)
    ok = bool(a) and hmac.compare_digest((username or "").encode(), a["username"].encode()) and hmac.compare_digest(
        _hash(password or "", a["salt"], a["iterations"]), a["hash"])
    if not ok:
        with _lock:
            _failures.append(time.time())
        log(f"Failed password login for '{username}' from {ip}", "WARN")
        time.sleep(1)
        return None
    log(f"Owner '{a['username']}' logged in with password from {ip}")
    return _new_session({"user": a["username"], "role": "owner", "steamid": owner_steamid(),
                         "method": "password", "avatar": ""})


# ---------------------------------------------------------------- admins (SteamIDs)
_admins_lock = threading.RLock()


def _exclusive(fn):
    """One change to admins.json at a time, so two at once can't undo each other."""
    @functools.wraps(fn)
    def inner(*a, **kw):
        with _admins_lock:
            return fn(*a, **kw)
    return inner


def _admins():
    return load_json(ADMINS_FILE, lambda: {"owner": None, "admins": []})


def owner_steamid():
    return _admins().get("owner") and _admins()["owner"].get("steamid")


def owner_info():
    return _admins().get("owner")


@_exclusive
def set_owner(steamid, name="", avatar=""):
    d = _admins()
    d["owner"] = {"steamid": steamid, "name": name, "avatar": avatar, "linked": int(time.time())}
    d["admins"] = [a for a in d["admins"] if a["steamid"] != steamid]
    save_json(ADMINS_FILE, d)
    log(f"Owner Steam account linked: {name} ({steamid})")


def list_admins():
    return _admins()["admins"]


@_exclusive
def add_admin(steamid, name="", avatar="", added_by=""):
    d = _admins()
    if d.get("owner") and d["owner"]["steamid"] == steamid:
        raise ValueError("That SteamID is the owner.")
    if any(a["steamid"] == steamid for a in d["admins"]):
        raise ValueError("Already an admin.")
    entry = {"steamid": steamid, "name": name, "avatar": avatar, "added_by": added_by, "added": int(time.time())}
    d["admins"].append(entry)
    save_json(ADMINS_FILE, d)
    log(f"{added_by} added admin {name} ({steamid})")
    return entry


@_exclusive
def remove_admin(steamid, removed_by=""):
    d = _admins()
    before = len(d["admins"])
    d["admins"] = [a for a in d["admins"] if a["steamid"] != steamid]
    save_json(ADMINS_FILE, d)
    with _lock:
        for t in [t for t, s in _sessions.items() if s.get("steamid") == steamid and s["role"] != "owner"]:
            _sessions.pop(t, None)
    if len(d["admins"]) < before:
        log(f"{removed_by} removed admin {steamid} (their sessions were ended)")
        return True
    return False


def role_for(steamid):
    if not steamid:
        return None
    d = _admins()
    if d.get("owner") and d["owner"]["steamid"] == steamid:
        return "owner"
    if any(a["steamid"] == steamid for a in d["admins"]):
        return "admin"
    return None


@_exclusive
def steam_login(steamid, name, avatar, ip):
    role = role_for(steamid)
    if not role:
        log(f"Steam login refused for {name} ({steamid}) from {ip}: not an admin", "WARN")
        return None
    log(f"{role.capitalize()} {name} ({steamid}) logged in with Steam from {ip}")
    # keep the stored name/avatar fresh
    d = _admins()
    for a in ([d["owner"]] if d.get("owner") else []) + d["admins"]:
        if a["steamid"] == steamid and name:
            a["name"], a["avatar"] = name, avatar
    save_json(ADMINS_FILE, d)
    return _new_session({"user": name or steamid, "role": role, "steamid": steamid,
                         "method": "steam", "avatar": avatar})


# ---------------------------------------------------------------- sessions
def _new_session(info):
    token = secrets.token_urlsafe(32)
    info = dict(info, expires=time.time() + SESSION_TTL, created=time.time())
    with _lock:
        for t in [t for t, s in _sessions.items() if s["expires"] < time.time()]:
            _sessions.pop(t, None)
        _sessions[token] = info
    return token


def check(token):
    """Return the session dict, or None. Steam sessions are re-validated against the admin list."""
    if not token:
        return None
    with _lock:
        s = _sessions.get(token)
        if not s:
            return None
        if s["expires"] < time.time():
            _sessions.pop(token, None)
            return None
    if s["method"] == "steam":
        role = role_for(s["steamid"])
        if not role:
            logout(token)
            return None
        s["role"] = role
    return s


def logout(token):
    with _lock:
        _sessions.pop(token, None)


def active_sessions():
    now = time.time()
    with _lock:
        return [{"user": s["user"], "steamid": s.get("steamid"), "role": s["role"], "method": s["method"],
                 "since": s["created"]} for s in _sessions.values() if s["expires"] > now]
