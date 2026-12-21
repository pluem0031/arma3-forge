"""Sign in through Steam (OpenID 2.0) + SteamID helpers. No Steam Web API key needed."""
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

OPENID = "https://steamcommunity.com/openid/login"
NS = "http://specs.openid.net/auth/2.0"
IDSEL = "http://specs.openid.net/auth/2.0/identifier_select"
CLAIMED_RX = re.compile(r"^https://steamcommunity\.com/openid/id/(7656119\d{10})$")
CALLBACK = "/auth/steam/callback"

_states = {}   # state -> {"purpose", "session", "expires"}
_nonces = {}   # response_nonce -> expiry
_lock = threading.Lock()


def new_state(purpose="login", session_token=None):
    s = secrets.token_urlsafe(16)
    now = time.time()
    with _lock:
        for k in [k for k, v in _states.items() if v["expires"] < now]:
            _states.pop(k, None)
        _states[s] = {"purpose": purpose, "session": session_token, "expires": now + 600}
    return s


def take_state(s):
    with _lock:
        st = _states.pop(s or "", None)
    if not st or st["expires"] < time.time():
        return None
    return st


def login_url(base, state):
    return_to = f"{base}{CALLBACK}?state={urllib.parse.quote(state)}"
    params = {
        "openid.ns": NS, "openid.mode": "checkid_setup", "openid.return_to": return_to,
        "openid.realm": base, "openid.identity": IDSEL, "openid.claimed_id": IDSEL,
    }
    return OPENID + "?" + urllib.parse.urlencode(params)


def _nonce_ok(nonce):
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})Z", nonce or "")
    if not m:
        return False
    ts = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    now = time.time()
    if abs(now - ts) > 300:
        return False
    with _lock:
        for k in [k for k, v in _nonces.items() if v < now]:
            _nonces.pop(k, None)
        if nonce in _nonces:
            return False  # replay
        _nonces[nonce] = now + 600
    return True


def verify(params, base):
    """Validate Steam's OpenID response. Returns SteamID64 or raises ValueError."""
    p = {k: v for k, v in params.items() if k.startswith("openid.")}
    if p.get("openid.mode") != "id_res":
        raise ValueError("Steam sign-in was cancelled.")
    if p.get("openid.op_endpoint") != OPENID:
        raise ValueError("Unexpected OpenID provider.")
    rt = p.get("openid.return_to", "")
    if not rt.startswith(base + CALLBACK + "?"):
        raise ValueError("OpenID return address does not match this site.")
    if urllib.parse.parse_qs(urllib.parse.urlparse(rt).query).get("state", [""])[0] != params.get("state"):
        raise ValueError("OpenID state mismatch.")
    m = CLAIMED_RX.match(p.get("openid.claimed_id", ""))
    if not m or p.get("openid.identity") != p.get("openid.claimed_id"):
        raise ValueError("Invalid Steam identity.")
    signed = set((p.get("openid.signed") or "").split(","))
    if not {"op_endpoint", "claimed_id", "identity", "return_to", "response_nonce", "assoc_handle"} <= signed:
        raise ValueError("Steam response is missing signed fields.")
    if not _nonce_ok(p.get("openid.response_nonce")):
        raise ValueError("Steam response expired or was already used. Try again.")
    check = dict(p)
    check["openid.mode"] = "check_authentication"
    req = urllib.request.Request(OPENID, data=urllib.parse.urlencode(check).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read().decode("utf-8", errors="replace")
    if "is_valid:true" not in body.split("\n"):
        raise ValueError("Steam could not confirm this sign-in.")
    return m.group(1)


# ---------------------------------------------------------------- SteamID helpers
def _xml_field(xml, tag):
    """Read one tag from Steam's profile XML (often not strictly valid XML, so no full parser)."""
    m = re.search(rf"<{tag}>\s*(?:<!\[CDATA\[(.*?)\]\]>|([^<]*))\s*</{tag}>", xml, re.S)
    return ((m.group(1) if m and m.group(1) is not None else m.group(2) if m else "") or "").strip()


def _profile_xml(url):
    with urllib.request.urlopen(url, timeout=8) as r:
        return r.read().decode("utf-8", errors="replace")


def profile(steamid):
    """Public profile name + avatar (best effort, no API key)."""
    try:
        xml = _profile_xml(f"https://steamcommunity.com/profiles/{steamid}/?xml=1")
    except OSError:
        return {"name": "", "avatar": ""}
    avatar = _xml_field(xml, "avatarMedium")
    return {"name": _xml_field(xml, "steamID"),
            "avatar": avatar if avatar.startswith("https://") else ""}


def resolve(text):
    """Accept SteamID64, STEAM_0:X:Y, [U:1:N], /profiles/<id> URL or /id/<vanity> URL."""
    t = (text or "").strip()
    m = re.search(r"(7656119\d{10})", t)
    if m:
        return m.group(1)
    m = re.match(r"^STEAM_[0-5]:([01]):(\d+)$", t, re.I)
    if m:
        return str(76561197960265728 + int(m.group(2)) * 2 + int(m.group(1)))
    m = re.match(r"^\[?U:1:(\d+)\]?$", t, re.I)
    if m:
        return str(76561197960265728 + int(m.group(1)))
    m = re.search(r"steamcommunity\.com/id/([A-Za-z0-9_-]+)", t)
    vanity = m.group(1) if m else (t if re.fullmatch(r"[A-Za-z0-9_-]{2,32}", t) else None)
    if vanity:
        try:
            sid = _xml_field(_profile_xml(f"https://steamcommunity.com/id/{vanity}/?xml=1"), "steamID64")
            if re.fullmatch(r"7656119\d{10}", sid):
                return sid
        except OSError:
            pass
    raise ValueError("Could not read a SteamID from that. Paste a SteamID64 or a Steam profile link.")
