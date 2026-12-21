"""Read-only, no-login JSON for bots/tools (e.g. a Discord bot).

Answered when either:
  * the request is made on this machine itself: loopback client address, a localhost Host header
    (blocks DNS-rebinding pages) and no Cloudflare/proxy headers (so a tunnel can't reach it); or
  * it carries the public API key the owner created under Settings > Web access
    (header "Authorization: Bearer <key>" or "X-API-Key: <key>"), from anywhere, e.g. a bot on
    another machine than the VPS. Only a SHA-256 of the key is stored (data/web.json).
"""
import hashlib
import hmac
import secrets
from urllib.parse import unquote

from . import mods, profiles
from .util import DATA, load_json, save_json

WEB_FILE = DATA / "web.json"

LOCAL_IPS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
PROXY_HEADERS = ("Cf-Connecting-Ip", "Cf-Ray", "Cf-Ipcountry", "Cf-Visitor", "Cdn-Loop",
                 "X-Forwarded-For", "X-Forwarded-Host", "X-Real-Ip", "Forwarded")


def _sha(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def has_key():
    return bool(load_json(WEB_FILE, {}).get("public_api_key_sha256"))


def new_key():
    """Create (replace) the public API key. Returns the key; it is not stored, only its hash."""
    key = "afk_" + secrets.token_urlsafe(32)
    cfg = load_json(WEB_FILE, {})
    cfg["public_api_key_sha256"] = _sha(key)
    save_json(WEB_FILE, cfg)
    return key


def revoke_key():
    cfg = load_json(WEB_FILE, {})
    cfg.pop("public_api_key_sha256", None)
    save_json(WEB_FILE, cfg)


def _key_ok(handler):
    want = load_json(WEB_FILE, {}).get("public_api_key_sha256")
    if not want:
        return False
    got = handler.headers.get("X-API-Key") or ""
    auth = handler.headers.get("Authorization") or ""
    if not got and auth.lower().startswith("bearer "):
        got = auth[7:].strip()
    return bool(got) and hmac.compare_digest(_sha(got), want)


def is_local(handler):
    """None if the request comes from a browser/program on this machine, else the reason."""
    if handler.client_address[0] not in LOCAL_IPS:
        return "local requests only"
    for h in PROXY_HEADERS:
        if handler.headers.get(h) is not None:
            return "not available through a proxy/tunnel"
    host = (handler.headers.get("Host") or "").lower()
    name = host.split("]")[0] + "]" if host.startswith("[") else host.split(":")[0]
    if name not in LOCAL_HOSTS:
        return "use http://127.0.0.1 or http://localhost"
    return None


def allowed(handler):
    """None if OK, else the reason it's refused."""
    if _key_ok(handler):
        return None
    why = is_local(handler)
    if why and not has_key():
        return why + " (or create a public API key under Settings > Web access for remote bots)"
    if why:
        return why + " - send the public API key (Authorization: Bearer <key>) from other machines"
    return None


def _mod_list(p, mods_by_id):
    """Mods the server actually loads (client -mod= / server -serverMod= / headless), in load order."""
    out = []
    for e in p["mods"]:
        if not (e.get("client") or e.get("server") or e.get("hc")):
            continue  # unticked or optional-keys only: not loaded by the server
        m = mods_by_id.get(e["id"]) or {}
        steam = (m.get("type") or "steam") == "steam" and str(e["id"]).isdigit()
        out.append({
            "id": e["id"],
            "name": m.get("name") or e["id"],
            "type": m.get("type") or "unknown",
            "required_by_clients": bool(e.get("client")),
            "server_only": bool(e.get("server")) and not e.get("client"),
            "workshop_url": f"https://steamcommunity.com/sharedfiles/filedetails/?id={e['id']}" if steam else None,
            "installed": bool(m.get("path")),
            "size": m.get("size"),
        })
    return out


def servers():
    mods_by_id = {m["id"]: m for m in mods.all_mods()}
    out = []
    for st in profiles.status():
        p = profiles.get(st["id"])
        q = st.get("query") or {}
        cfg_missions = [unquote(m.get("template", "")) for m in (p.get("missions") or {}).get("list", [])
                        if m.get("enabled", True)]
        out.append({
            "id": st["id"],
            "name": st["name"],
            "running": st["running"],
            "responding": bool(q),  # running and answering Steam queries (mission loaded)
            "port": st["port"],
            "started": st["started"],
            "hostname": q.get("name") or p["server"].get("hostname"),
            "mission": unquote(q["game"]) if q.get("game") else None,
            "map": q.get("map"),
            "players": q.get("players") if q else (0 if st["running"] else None),
            "max_players": q.get("max_players") or p["server"].get("max_players"),
            "has_password": bool(p["server"].get("password")),
            "configured_missions": cfg_missions,
            "mods": _mod_list(p, mods_by_id),
        })
    return {"servers": out}


def active_mods():
    """Union of mods loaded by the servers that are running now (not every mod on the PC)."""
    by_id = {}
    running = [s for s in servers()["servers"] if s["running"]]
    for s in running:
        for m in s["mods"]:
            e = by_id.get(m["id"])
            if not e:
                e = by_id[m["id"]] = {k: v for k, v in m.items()
                                      if k not in ("required_by_clients", "server_only")}
                e["required_by_clients"] = False
                e["servers"] = []
            e["required_by_clients"] = e["required_by_clients"] or m["required_by_clients"]
            e["servers"].append(s["name"])
    return {"running_servers": [s["name"] for s in running],
            "count": len(by_id), "mods": list(by_id.values())}


ROUTES = {"/api/public/servers": servers, "/api/public/active-mods": active_mods}
