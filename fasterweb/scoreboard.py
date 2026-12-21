"""Post an end-of-mission scoreboard to Discord.

Primary source: the server's console log, <arma>/Servers/<profile>/server_console_<pid>.log.
When a mission ends ("Game finished.") Arma writes the scoreboard there as a config block:

    class Session { mission="..."; island="..."; duration=...;
        class Player1 { name="..."; killsInfantry=..; killsSoft=..; killsArmor=..; killsAir=..;
                        killsPlayers=..; customScore=..; killsTotal=..; killed=..; }; ... };

Backup source: the OCAP recording (<arma>/recordings/*.json.gz). Some missions can't
"end scenario" properly, so no Session block is written; if an OCAP recording appears and
no log scoreboard was seen around the same time, the scoreboard is built from OCAP instead.
When both exist, OCAP only adds extras (longest kill, top weapon) to the log scoreboard.

A background thread polls both; the webhook URL is stored DPAPI-encrypted, never sent to the browser.
"""
import gzip
import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import profiles, settings
from .util import DATA, load_json, log, protect_secret, save_json, unprotect_secret

STATE_FILE = DATA / "scoreboard.json"
WEBHOOK_RX = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+$")
DEFAULTS = {
    "enabled": False,
    "webhook_enc": "",
    "recordings_dir": "",     # empty = <arma_dir>\recordings
    "min_players": 1,         # skip scoreboards with fewer players than this
    "min_minutes": 10,        # skip test runs shorter than this
    "posted": {},             # key -> "posted" | "skipped: ..." | "error: ..."   (key = log:<file>@<offset> or ocap:<file>)
    "log_offsets": {},        # console log path -> bytes already scanned
    "log_seen": [],           # [{"t": epoch, "mission": str}] scoreboards found in logs (to match OCAP backups)
    "baseline_done": False,
    "log_baseline_done": False,
}
POLL_SECONDS = 20
LOG_GRACE = 45            # wait this long after a log scoreboard appears, so OCAP can finish writing its file
OCAP_GRACE = 150          # wait this long after an OCAP file appears before treating it as the only source
MATCH_WINDOW = 600        # a log scoreboard and an OCAP file within 10 min of each other = same mission
_lock = threading.Lock()


# ================================================================ state
def _state():
    s = json.loads(json.dumps(DEFAULTS))
    s.update(load_json(STATE_FILE, {}))
    return s


def _save(s):
    s["log_seen"] = s["log_seen"][-100:]
    save_json(STATE_FILE, s)


def _set_status(key, status):
    with _lock:
        s = _state()
        s["posted"][key] = status
        _save(s)


def arma_dir():
    a = (settings.get().get("arma_dir") or "").strip()
    return Path(a) if a else None


def rec_dir(s=None):
    s = s or _state()
    if s.get("recordings_dir"):
        return Path(s["recordings_dir"])
    a = arma_dir()
    return a / "recordings" if a else None


def server_dirs():
    """[(server display name, folder)] for every profile, plus any other Servers\\_* folder."""
    a = arma_dir()
    if not a:
        return []
    out, seen = [], set()
    for p in profiles.list_profiles():
        try:
            d = profiles.profile_dir(p["id"])
        except Exception:
            continue
        out.append((p["name"], d))
        seen.add(str(d).lower())
    base = a / "Servers"
    if base.is_dir():
        for d in base.iterdir():
            if d.is_dir() and str(d).lower() not in seen:
                out.append((d.name, d))
    return out


def _webhook(s):
    return unprotect_secret(s["webhook_enc"]) if s.get("webhook_enc") else ""


# ================================================================ console log parsing
_TOKEN = re.compile(r'class\s+(\w+)\s*\{|\}\s*;|(\w+)\s*=\s*("(?:[^"]|"")*"|[^;]*);', re.S)


def parse_class_block(text):
    """Arma config text -> nested dict. Returns (dict, end_index) or (None, None) if incomplete."""
    stack, root, i = [], None, 0
    for m in _TOKEN.finditer(text):
        if m.group(1):
            node = {}
            if stack:
                stack[-1].setdefault("_classes", []).append((m.group(1), node))
            else:
                root = node
            stack.append(node)
        elif m.group(0).startswith("}"):
            if not stack:
                break
            stack.pop()
            if not stack:
                return root, m.end()
        elif stack:
            v = m.group(3).strip()
            if v.startswith('"'):
                v = v[1:-1].replace('""', '"')
            else:
                try:
                    v = float(v) if "." in v else int(v)
                except ValueError:
                    pass
            stack[-1][m.group(2)] = v
    return None, None


def find_sessions(raw: bytes, start=0):
    """Complete Session blocks in raw[start:]. Returns ([(offset, session_dict, finished_hhmmss)], resume_offset)."""
    text = raw[start:].decode("utf-8", "replace")
    out, resume = [], len(raw)
    for m in re.finditer(r"class\s+Session\s*\{", text):
        block, end = parse_class_block(text[m.start():])
        byte_off = start + len(text[:m.start()].encode("utf-8"))
        if block is None:                  # still being written: come back to it
            resume = byte_off
            break
        before = raw[max(0, byte_off - 400):byte_off].decode("utf-8", "replace")   # may lie before `start`
        fin = re.findall(r"(\d{1,2}:\d\d:\d\d) Game finished", before)
        out.append((byte_off, block, fin[-1] if fin else ""))
    return out, resume


def session_summary(sess, server_name):
    players = []
    for cname, p in sess.get("_classes", []):
        if not cname.lower().startswith("player"):
            continue
        g = lambda k: int(p.get(k, 0) or 0)
        players.append({
            "name": str(p.get("name", "?")), "inf": g("killsInfantry"), "soft": g("killsSoft"),
            "armor": g("killsArmor"), "air": g("killsAir"), "pvp": g("killsPlayers"),
            "custom": g("customScore"), "score": g("killsTotal"), "deaths": g("killed"),
        })
    players.sort(key=lambda p: (-p["score"], p["deaths"], p["name"].lower()))
    return {
        "source": "log", "server": server_name,
        "mission": str(sess.get("mission", "")), "world": str(sess.get("island", "")),
        "minutes": round(float(sess.get("duration", 0) or 0) / 60),
        "players": players,
    }


# ================================================================ OCAP parsing
def _ts(t):
    try:
        return datetime.fromisoformat(t["systemTimeUTC"]).replace(tzinfo=timezone.utc)
    except Exception:
        return None


def parse_ocap(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        d = json.load(f)
    ents = {e["id"]: e for e in d.get("entities", [])}
    players = {}

    def P(name):
        if name not in players:
            players[name] = {"name": name, "kills": 0, "veh": 0, "tk": 0, "civ": 0, "deaths": 0,
                             "longest": 0.0, "longest_weapon": ""}
        return players[name]

    for e in ents.values():
        if e.get("type") == "unit" and e.get("isPlayer"):
            P(e.get("name") or f"#{e['id']}")
    weapons = defaultdict(int)
    for ev in d.get("events", []):
        if len(ev) < 4 or ev[1] != "killed":
            continue
        vid = ev[2]
        k = ev[3] if isinstance(ev[3], list) else [ev[3], ""]
        kid, weapon = (k + ["", ""])[:2]
        dist = float(ev[4]) if len(ev) > 4 and isinstance(ev[4], (int, float)) else 0.0
        v, ke = ents.get(vid, {}), ents.get(kid, {})
        if v.get("type") == "unit" and v.get("isPlayer"):
            P(v.get("name"))["deaths"] += 1
        if not (ke.get("type") == "unit" and ke.get("isPlayer")) or kid == vid:
            continue
        pk = P(ke.get("name"))
        weapon = str(weapon or "").strip()
        if v.get("type") == "vehicle":
            pk["veh"] += 1
        elif v.get("side") == "CIV":
            pk["civ"] += 1
        elif v.get("side") and v.get("side") == ke.get("side"):
            pk["tk"] += 1
        else:
            pk["kills"] += 1
            if weapon:
                weapons[weapon] += 1
            if dist > pk["longest"]:
                pk["longest"], pk["longest_weapon"] = dist, weapon
    times = d.get("times") or []
    start, end = (_ts(times[0]), _ts(times[-1])) if times else (None, None)
    ps = sorted(players.values(), key=lambda p: (-(p["kills"] + p["veh"]), p["deaths"], p["name"].lower()))
    far = max(ps, key=lambda p: p["longest"], default=None)
    return {
        "source": "ocap", "mission": d.get("missionName", Path(path).name), "author": d.get("missionAuthor", ""),
        "world": d.get("worldName", ""), "end": end,
        "minutes": round((end - start).total_seconds() / 60) if start and end else
        round(d.get("endFrame", 0) * float(d.get("captureDelay", 1)) / 60),
        "players": ps,
        "longest": (far["name"], far["longest"], far["longest_weapon"]) if far and far["longest"] > 0 else None,
        "top_weapon": max(weapons.items(), key=lambda x: x[1]) if weapons else None,
    }


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def same_mission(a, b):
    a, b = _norm(a), _norm(b)
    return bool(a and b) and (a in b or b in a or a[:12] == b[:12])


# ================================================================ discord message
def _esc(t):
    return re.sub(r"([\\*_~`|>])", r"\\\1", str(t))


def _dur(m):
    return f"{m // 60} ชม. {m % 60} นาที" if m >= 60 else f"{m} นาที"


def _clip(text, n=1024):
    return text if len(text) <= n else text[: n - 1] + "…"


MEDALS = ["🥇", "🥈", "🥉"]
C_HEAD, C_HEAD_BACKUP, C_GOLD, C_RED, C_BLUE = 0x22C55E, 0xF59E0B, 0xF1C40F, 0xE74C3C, 0x3B82F6

NUM = ["4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def _ranking(rows, limit=4000):
    """rows: [(name, headline, details)] already sorted -> friendly ranked list (no tables, no abbreviations)."""
    out, shown = [], 0
    for i, (name, headline, details) in enumerate(rows):
        badge = MEDALS[i] if i < 3 else NUM[i - 3] if i < 3 + len(NUM) else f"**{i + 1}.**"
        line = f"{badge} **{_esc(name)}** — {headline}" + (f"\n{details}" if details else "")
        if sum(len(x) + 2 for x in out) + len(line) > limit - 60:
            break
        out.append(line)
        shown += 1
    if shown < len(rows):
        out.append(f"…และอีก {len(rows) - shown} คน")
    return "\n".join(out)


def _compose(header, podium, extras, shame, table, footer, timestamp):
    """Up to 4 embeds in one message, each with its own colour stripe."""
    embeds = [header,
              {"color": C_GOLD, "title": "🏆 MVP ของภารกิจ", "description": podium, "fields": extras}]
    if shame:
        embeds.append({"color": C_RED, "title": "🤦 ยิงพวกเดียวกัน", "description": _clip(shame, 4000)})
    embeds.append({"color": C_BLUE, "title": "📋 อันดับทั้งหมด", "description": table,
                   "footer": {"text": _clip(footer, 200)}, "timestamp": timestamp})
    return {"username": "Arma Forge Scoreboard", "embeds": embeds, "allowed_mentions": {"parse": []}}


def _podium(lines):
    """MVP = rank 1 only (the full ranking is in the blue card)."""
    if not lines:
        return "รอบนี้ไม่มีใครทำแต้มได้เลย 😅"
    name, detail = lines[0]
    return f"## 👑 {_esc(name)}\n{detail}"


def _weapon(w):
    """'M4A1 SMR 5.56MM FDE 11.5 SLK [30rd 5.56 PMAG G3 M855A1]' -> 'M4A1 SMR 5.56MM FDE 11.5 SLK' (drop the magazine)."""
    return re.sub(r"\s*\[.*?\]", "", str(w)).strip() or str(w)


def _extras_fields(ocap, ps_deaths):
    f = []
    if ocap and ocap.get("longest"):
        n, dist, w = ocap["longest"]
        f.append({"name": "🎯 ยิงไกลสุด", "inline": True, "value": _clip(f"**{_esc(n)}**\n{dist:.0f} เมตร\n*{_esc(_weapon(w))}*", 300)})
    if ocap and ocap.get("top_weapon"):
        w, n = ocap["top_weapon"]
        f.append({"name": "🔫 ปืนยอดฮิต", "inline": True, "value": _clip(f"**{_esc(_weapon(w))}**\n{n} คิล", 300)})
    dead = max(ps_deaths, key=lambda p: p[1], default=None)
    if dead and dead[1] > 0:
        f.append({"name": "💀 ตายบ่อยสุด", "inline": True, "value": f"**{_esc(dead[0])}**\n{dead[1]} ครั้ง"})
    return f


def _header(sm, color, lines):
    return {"color": color, "author": {"name": f"🖥️ {sm.get('server') or 'Arma 3 Server'}"},
            "title": _clip(f"🎖️ จบภารกิจ · {sm['mission']}", 256), "description": "\n".join(lines)}


def build_log_payload(sm, ocap=None):
    ps = sm["players"]
    veh = lambda p: p["soft"] + p["armor"] + p["air"]
    top = [p for p in ps if p["score"] > 0]
    podium = _podium([(p["name"], f"**{p['score']}** แต้ม · 🪖 ทหาร {p['inf']}"
                       + (f" · 🚗 ยาน {veh(p)}" if veh(p) > 0 else "") + (f" · 👤 ผู้เล่น {p['pvp']}" if p["pvp"] > 0 else ""))
                      for p in top])
    # negative counters = friendly kills (Arma subtracts them)
    bad = [p for p in ps if min(p["inf"], p["soft"], p["armor"], p["air"], p["pvp"]) < 0]
    shame = "\n".join(f"**{_esc(p['name'])}** — " + " · ".join(
        f"{lbl} {-p[k]}" for k, lbl in (("pvp", "ผู้เล่น"), ("inf", "ทหาร"), ("soft", "ยานเบา"),
                                        ("armor", "ยานเกราะ"), ("air", "อากาศยาน")) if p[k] < 0) for p in bad)
    header = _header(sm, C_HEAD, [
        f"🗺️ **{_esc(sm['world'])}**　⏱️ **{_dur(sm['minutes'])}**　👥 **{len(ps)}** คน",
        f"⚔️ ทหาร **{sum(max(0, p['inf']) for p in ps)}**　🚗 ยาน **{sum(max(0, veh(p)) for p in ps)}**　"
        f"☠️ ตายรวม **{sum(p['deaths'] for p in ps)}**"])
    def details(p):
        bits = [f"🪖 ทหาร {p['inf']}"]
        if veh(p):
            bits.append(f"🚗 ยาน {veh(p)}")
        if p["pvp"] > 0:
            bits.append(f"👤 ผู้เล่น {p['pvp']}")
        bits.append(f"💀 ตาย {p['deaths']}")
        if min(p["inf"], p["soft"], p["armor"], p["air"], p["pvp"]) < 0:
            bits.append("⚠️ ยิงพวกเดียวกัน")
        return "┗ " + "　".join(bits)
    table = _ranking([(p["name"], f"**{p['score']}** แต้ม", details(p)) for p in ps])
    return _compose(header, podium, _extras_fields(ocap, [(p["name"], p["deaths"]) for p in ps]), shame, table,
                    "Arma Forge · สกอร์จาก server log" + (" + OCAP" if ocap else ""),
                    datetime.now(timezone.utc).isoformat())


def build_ocap_payload(sm, backup=True):
    ps = sm["players"]
    top = [p for p in ps if p["kills"] + p["veh"] > 0]
    podium = _podium([(p["name"], f"**{p['kills']}** คิล" + (f" · 🚗 ทำลายยาน {p['veh']}" if p["veh"] else "")) for p in top])
    tks = [p for p in ps if p["tk"] or p["civ"]]
    shame = "\n".join(f"**{_esc(p['name'])}** — พวกเดียวกัน {p['tk']}" + (f" · พลเรือน {p['civ']}" if p["civ"] else "")
                      for p in tks)
    lines = [f"🗺️ **{_esc(sm['world'])}**　⏱️ **{_dur(sm['minutes'])}**　👥 **{len(ps)}** คน",
             f"⚔️ คิล **{sum(p['kills'] for p in ps)}**　🚗 ยาน **{sum(p['veh'] for p in ps)}**　"
             f"☠️ ตายรวม **{sum(p['deaths'] for p in ps)}**"]
    if backup:
        lines.append("⚠️ ภารกิจจบแบบ end scenario ไม่ได้ — สกอร์นับจากไฟล์ OCAP แทน")
    header = _header(sm, C_HEAD_BACKUP if backup else C_HEAD, lines)
    table = _ranking([(p["name"], f"**{p['kills']}** คิล",
                       "┗ " + "　".join([f"🚗 ยาน {p['veh']}"] * bool(p["veh"]) + [f"💀 ตาย {p['deaths']}"]
                                        + ["⚠️ ยิงพวกเดียวกัน"] * bool(p["tk"] or p["civ"]))) for p in ps])
    footer = "Arma Forge · สกอร์จาก OCAP" + (f" · ภารกิจโดย {sm['author']}" if sm.get("author") else "")
    ts = sm["end"].isoformat() if sm.get("end") else datetime.now(timezone.utc).isoformat()
    return _compose(header, podium, _extras_fields(sm, [(p["name"], p["deaths"]) for p in ps]), shame, table, footer, ts)


def send(payload, url=None):
    url = url or _webhook(_state())
    if not url:
        raise RuntimeError("ยังไม่ได้ใส่ลิงก์ webhook")
    req = urllib.request.Request(url + "?wait=true", data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "ArmaForge (scoreboard, 1.0)"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(float(e.headers.get("Retry-After") or 3))
                continue
            body = e.read()[:300].decode("utf-8", "replace")
            raise RuntimeError(f"Discord ตอบ HTTP {e.code}: {body}") from None


# ================================================================ finding things
def console_logs():
    """[(server name, Path)] of every server_console_*.log, newest first."""
    out = []
    for name, d in server_dirs():
        if d.is_dir():
            out += [(name, f) for f in d.glob("server_console_*.log")]
    return sorted(out, key=lambda x: x[1].stat().st_mtime, reverse=True)


def recordings():
    d = rec_dir()
    return sorted(d.glob("*.json.gz"), key=lambda p: p.stat().st_mtime, reverse=True) if d and d.is_dir() else []


def ocap_near(t, mission=None):
    """The OCAP recording written within MATCH_WINDOW of epoch t (closest first), optionally same mission."""
    best = None
    for f in recordings():
        dt = abs(f.stat().st_mtime - t)
        if dt > MATCH_WINDOW:
            continue
        if mission:
            m = re.sub(r"_\d{8}_\d{6}\.json\.gz$", "", f.name)
            if not same_mission(mission, m):
                continue
        if best is None or dt < best[0]:
            best = (dt, f)
    return best[1] if best else None


def ocap_for_session(mission, finished, approx_t):
    """OCAP file names end in _YYYYMMDD_HHMMSS (local time of the save) which equals the
    'HH:MM:SS Game finished' line in the console log. Pick the newest same-mission recording
    whose time of day is within MATCH_WINDOW of `finished` and not later than approx_t."""
    if not finished:
        return ocap_near(approx_t, mission)
    h, m, sec = (int(x) for x in finished.split(":"))
    fin_s = h * 3600 + m * 60 + sec
    best = None
    for f in recordings():
        mm = re.search(r"^(.*)_(\d{8})_(\d{6})\.json\.gz$", f.name)
        if not mm or not same_mission(mission, mm.group(1)):
            continue
        dt = datetime.strptime(mm.group(2) + mm.group(3), "%Y%m%d%H%M%S")
        tod = dt.hour * 3600 + dt.minute * 60 + dt.second
        diff = min(abs(tod - fin_s), 86400 - abs(tod - fin_s))
        if diff > MATCH_WINDOW or dt.timestamp() > approx_t + MATCH_WINDOW:
            continue
        if best is None or dt > best[0]:
            best = (dt, f)
    return best[1] if best else None


def _skip_reason(s, n_players, minutes):
    if n_players < s["min_players"]:
        return f"skipped: ผู้เล่น {n_players} คน น้อยกว่าที่ตั้งไว้"
    if minutes < s["min_minutes"]:
        return f"skipped: ยาว {minutes} นาที สั้นกว่าที่ตั้งไว้"
    return None


def post_log_session(server, path, offset, force=False, when=None):
    raw = Path(path).read_bytes()
    found, _ = find_sessions(raw, offset)
    if not found or found[0][0] != offset:
        raise FileNotFoundError("ไม่พบสกอร์บอร์ดนี้ในไฟล์ log แล้ว")
    sm = session_summary(found[0][1], server)
    s = _state()
    if not force:
        why = _skip_reason(s, len(sm["players"]), sm["minutes"])
        if why:
            return why
    ocap = None
    rec = ocap_for_session(sm["mission"], found[0][2], when or Path(path).stat().st_mtime)
    if rec:
        try:
            ocap = parse_ocap(rec)
        except Exception as e:
            log(f"Scoreboard: could not read OCAP extras from {rec.name}: {e}", "WARN")
    send(build_log_payload(sm, ocap))
    log(f"Scoreboard posted to Discord from server log: {sm['mission']} ({server})")
    return "posted"


def server_for_time(t):
    """Name of the server whose console log was being written at epoch t (best guess for OCAP files)."""
    best = None
    for server, f in console_logs():
        st = f.stat()
        if st.st_ctime - 60 <= t <= st.st_mtime + 60:
            if best is None or st.st_ctime > best[0]:
                best = (st.st_ctime, server)
    return best[1] if best else ""


def post_ocap(path, force=False, backup=True):
    sm = parse_ocap(path)
    sm["server"] = server_for_time(Path(path).stat().st_mtime)
    if not force:
        why = _skip_reason(_state(), len(sm["players"]), sm["minutes"])
        if why:
            return why
    send(build_ocap_payload(sm, backup))
    log(f"Scoreboard posted to Discord from OCAP: {sm['mission']} ({Path(path).name})")
    return "posted"


# ================================================================ web API helpers
def public():
    s = _state()
    d = rec_dir(s)
    files = [{"kind": "ocap", "key": "ocap:" + f.name, "name": f.name, "server": "OCAP", "mission":
              re.sub(r"_\d{8}_\d{6}\.json\.gz$", "", f.name), "mtime": f.stat().st_mtime,
              "status": s["posted"].get("ocap:" + f.name, "new")} for f in recordings()[:10]]
    sessions = []
    for server, f in console_logs()[:12]:
        try:
            found, _ = find_sessions(f.read_bytes())
        except OSError:
            continue
        for off, sess, fin in found:
            key = f"log:{f.name}@{off}"
            sessions.append({"kind": "log", "key": key, "name": f.name, "offset": off, "server": server,
                             "mission": str(sess.get("mission", "")), "finished": fin, "mtime": f.stat().st_mtime,
                             "players": sum(1 for c, _ in sess.get("_classes", []) if c.lower().startswith("player")),
                             "status": s["posted"].get(key, "new")})
    sessions.sort(key=lambda x: (x["mtime"], x["offset"]), reverse=True)
    return {"enabled": s["enabled"], "has_webhook": bool(s["webhook_enc"]),
            "recordings_dir": s["recordings_dir"], "effective_dir": str(d) if d else "",
            "dir_exists": bool(d and d.is_dir()), "min_players": s["min_players"], "min_minutes": s["min_minutes"],
            "sessions": sessions[:15], "files": files}


def update(ch):
    with _lock:
        s = _state()
        if "webhook" in ch:
            url = str(ch["webhook"] or "").strip()
            if url and not WEBHOOK_RX.match(url):
                raise ValueError("ลิงก์ webhook ไม่ถูกรูปแบบ (ต้องเป็น https://discord.com/api/webhooks/...)")
            s["webhook_enc"] = protect_secret(url) if url else ""
        if "enabled" in ch:
            s["enabled"] = bool(ch["enabled"])
        if "recordings_dir" in ch:
            s["recordings_dir"] = str(ch["recordings_dir"] or "").strip()
        for k in ("min_players", "min_minutes"):
            if k in ch:
                s[k] = max(0, int(ch[k] or 0))
        _save(s)
    return public()


def post_manual(key):
    """Send one scoreboard now (button in the web UI). key = log:<file>@<offset> or ocap:<file>."""
    if key.startswith("ocap:"):
        name = key[5:]
        d = rec_dir()
        p = (d / name) if d else None
        if not p or p.parent != d or not name.endswith(".json.gz") or not p.is_file():
            raise FileNotFoundError("ไม่พบไฟล์ recording นี้")
        status = post_ocap(p, force=True, backup=False)
    elif key.startswith("log:"):
        m = re.fullmatch(r"log:(server_console_\d+\.log)@(\d+)", key)
        hit = m and next(((srv, f) for srv, f in console_logs() if f.name == m.group(1)), None)
        if not hit:
            raise FileNotFoundError("ไม่พบไฟล์ log นี้")
        status = post_log_session(hit[0], hit[1], int(m.group(2)), force=True)
    else:
        raise FileNotFoundError("ไม่รู้จักรายการนี้")
    _set_status(key, status)
    return status


# ================================================================ watcher
def _tick(mem):
    s = _state()
    logs = console_logs()
    recs = recordings()

    # first run: remember what already exists so old missions aren't posted
    if not s["log_baseline_done"] or not s["baseline_done"]:
        with _lock:
            s = _state()
            for _, f in logs:
                s["log_offsets"][str(f)] = f.stat().st_size
            for f in recs:
                s["posted"].setdefault("ocap:" + f.name, "skipped: มีอยู่ก่อนเปิดใช้บอท")
            s["log_baseline_done"] = s["baseline_done"] = True
            _save(s)
        return
    active = s["enabled"] and s["webhook_enc"]
    now = time.time()

    # 1) primary: scoreboards in the console logs
    for server, f in logs:
        key_f = str(f)
        off = s["log_offsets"].get(key_f, 0)
        size = f.stat().st_size
        if size < off:            # file was replaced
            off = 0
        if size == off:
            continue
        found, resume = find_sessions(f.read_bytes(), off)
        for boff, sess, fin in found:
            key = f"log:{f.name}@{boff}"
            if key in s["posted"]:
                continue
            first = mem.setdefault(key, now)
            if not active:
                continue
            if now - first < LOG_GRACE:          # give OCAP time to write its file for the extras
                resume = min(resume, boff)
                continue
            try:
                status = post_log_session(server, f, boff, when=first)
            except Exception as e:
                tries = mem.get("_err_" + key, 0) + 1
                mem["_err_" + key] = tries
                log(f"Scoreboard (log) {key} failed (try {tries}): {e}", "ERROR")
                if tries < 3:
                    resume = min(resume, boff)
                    continue
                status = f"error: {e}"
            with _lock:
                s2 = _state()
                s2["posted"][key] = status
                s2["log_seen"].append({"t": first, "mission": str(sess.get("mission", ""))})
                _save(s2)
            s = _state()
        if active or not found:
            with _lock:
                s2 = _state()
                s2["log_offsets"][key_f] = resume
                _save(s2)
            s = _state()
        # while disabled, log scoreboards are still remembered for OCAP matching
        for boff, sess, fin in found:
            if not active:
                with _lock:
                    s2 = _state()
                    s2["log_seen"].append({"t": mem.get(f"log:{f.name}@{boff}", now), "mission": str(sess.get("mission", ""))})
                    s2["posted"].setdefault(f"log:{f.name}@{boff}", "skipped: บอทปิดอยู่ตอนจบภารกิจ")
                    s2["log_offsets"][key_f] = resume
                    _save(s2)
                s = _state()

    # 2) backup: OCAP recordings with no log scoreboard around the same time
    for f in recs:
        key = "ocap:" + f.name
        if key in s["posted"]:
            continue
        st = f.stat()
        if mem.get("_size_" + key) != st.st_size:      # still being written
            mem["_size_" + key] = st.st_size
            continue
        if now - st.st_mtime < OCAP_GRACE:              # wait for a log scoreboard to show up first
            continue
        mission = re.sub(r"_\d{8}_\d{6}\.json\.gz$", "", f.name)
        if any(abs(x["t"] - st.st_mtime) <= MATCH_WINDOW and same_mission(x["mission"], mission) for x in s["log_seen"]):
            _set_status(key, "covered: ใช้สกอร์จาก server log แล้ว")
            s = _state()
            continue
        if not active:
            _set_status(key, "skipped: บอทปิดอยู่ตอนจบภารกิจ")
            s = _state()
            continue
        try:
            status = post_ocap(f, backup=True)
        except Exception as e:
            tries = mem.get("_err_" + key, 0) + 1
            mem["_err_" + key] = tries
            log(f"Scoreboard (OCAP) {f.name} failed (try {tries}): {e}", "ERROR")
            if tries < 3:
                continue
            status = f"error: {e}"
        _set_status(key, status)
        s = _state()


def _loop():
    mem = {}
    while True:
        try:
            _tick(mem)
        except Exception as e:
            log(f"Scoreboard watcher error: {e}", "ERROR")
        time.sleep(POLL_SECONDS)


def start():
    threading.Thread(target=_loop, name="scoreboard", daemon=True).start()
