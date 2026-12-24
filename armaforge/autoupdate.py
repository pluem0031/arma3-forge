"""Daily Workshop mod auto-update.

Once a day (at check_time, local time) the Steam Web API is asked which installed Workshop mods changed.
Updated mods are downloaded with SteamCMD in the background. A mod that no running server uses is
installed right away. A mod a running server uses waits until every such server has had no players for
`empty_minutes`, then those servers are stopped, the new files are moved in, keys copied and the
servers started again. Each step is posted to Discord (own webhook, or the scoreboard's if empty).
State lives in data/autoupdate.json, so a web restart picks up where it left off.
"""
import json
import re
import threading
import time
from datetime import datetime, timezone

from . import a2s, jobs, mods, profiles, scoreboard, steam
from .util import DATA, load_json, log, protect_secret, save_json, unprotect_secret

STATE_FILE = DATA / "autoupdate.json"
DEFAULTS = {
    "enabled": False,
    "check_time": "05:00",       # local time, HH:MM
    "empty_minutes": 5,          # how long a server must stay empty before it is restarted
    "webhook_enc": "",           # empty = use the scoreboard webhook
    "last_run_day": "",          # YYYY-MM-DD of the last daily check
    "last_check": 0,
    "last_result": "",
    "pending": None,             # see _start_download()
}
POLL_SECONDS = 30
TIME_RX = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_lock = threading.RLock()
_wake = threading.Event()
_run_now = threading.Event()
_mem = {}  # in-memory only: empty_since, retry_at


# ================================================================ state
def _state():
    s = json.loads(json.dumps(DEFAULTS))
    s.update(load_json(STATE_FILE, {}))
    return s


def _save(s):
    save_json(STATE_FILE, s)


def _set(**kw):
    with _lock:
        s = _state()
        s.update(kw)
        _save(s)
        return s


def _webhook(s):
    if s.get("webhook_enc"):
        return unprotect_secret(s["webhook_enc"])
    return scoreboard._webhook(scoreboard._state())


def _names(ids):
    by_id = {m["id"]: m for m in mods.all_mods()}
    return {i: (by_id.get(i) or {}).get("name") or f"Workshop {i}" for i in ids}


def _users(ids, running_only=True):
    """Profiles (id, name) that load any of these mods; by default only the running ones."""
    ids, out = set(ids), []
    for p in profiles.list_profiles():
        if running_only and not p["running"]:
            continue
        prof = profiles.get(p["id"])
        if p["running"] and ids & set(profiles._runtime().get(p["id"], {}).get("mods") or []):
            out.append((p["id"], p["name"]))
        elif any(e["id"] in ids and (e.get("client") or e.get("server") or e.get("hc")) for e in prof["mods"]):
            out.append((p["id"], p["name"]))
    return out


def _copy_keys(ids):
    used = set()
    for p in profiles._all():
        for e in p["mods"]:
            if e["id"] in ids and (e.get("client") or e.get("opt") or e.get("server")):
                used.add(e["id"])
    try:
        return mods.copy_keys(sorted(used)) if used else []
    except (OSError, RuntimeError) as e:
        log(f"Auto-update: could not copy keys: {e}", "WARN")
        return []


# ================================================================ Discord
def _notify(title, lines, color, fields=()):
    s = _state()
    url = _webhook(s)
    if not url:
        log("Auto-update: no Discord webhook set (Arma Mods page or Scoreboard page), message not sent", "WARN")
        return False
    desc = "\n".join(lines)
    if len(desc) > 3900:
        desc = desc[:3900] + "\n…"
    embed = {"title": title, "description": desc, "color": color,
             "fields": [{"name": n, "value": v[:1024], "inline": False} for n, v in fields],
             "footer": {"text": "Arma Forge · อัปเดตม็อดอัตโนมัติ"},
             "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")}
    try:
        scoreboard.send({"username": "Arma Forge", "embeds": [embed]}, url)
        return True
    except Exception as e:  # noqa: BLE001
        log(f"Auto-update: Discord message failed: {e}", "ERROR")
        return False


def _mod_lines(names):
    return [f"• [{n}](https://steamcommunity.com/sharedfiles/filedetails/?id={i})" for i, n in names.items()]


# ================================================================ steps
def _start_download(manual=False):
    """Check Steam for updates; start a background download when something changed."""
    today = datetime.now().strftime("%Y-%m-%d")
    s = _state()
    if s.get("pending"):
        return "มีงานอัปเดตค้างอยู่แล้ว"
    try:
        outdated = mods.check_updates()
    except RuntimeError as e:  # Steam unreachable: today's check has not been done, try again soon
        _mem["retry_at"] = time.time() + 600
        msg = "เช็กไม่สำเร็จ: ติดต่อ Steam ไม่ได้" + (" จะลองใหม่ใน 10 นาที" if s["enabled"] and _due(s) else "")
        _set(last_check=time.time(), last_result=msg)
        log(f"Auto-update: check failed: {e}", "WARN")
        return msg
    by_id = {m["id"]: m for m in mods.all_mods()}
    ids = [i for i in outdated if by_id.get(i, {}).get("installed") and i not in mods.staged([i])]
    already = [i for i in outdated if by_id.get(i, {}).get("installed") and i in mods.staged([i])]
    ids += already  # downloaded earlier but never installed: no need to download again, just install
    if not ids:
        _set(last_run_day=today, last_check=time.time(), last_result="ทุกม็อดเป็นเวอร์ชันล่าสุด")
        log("Auto-update: all Workshop mods are up to date")
        return "ทุกม็อดเป็นเวอร์ชันล่าสุด"
    to_get = [i for i in ids if i not in already]
    job_id = None
    if to_get:
        try:
            job = mods.download(to_get, on_exit=lambda j: j.emit(
                f"Auto-update: {len(mods.staged(to_get))}/{len(to_get)} mod(s) downloaded, waiting to install"))
        except RuntimeError as e:  # e.g. SteamCMD busy with another job
            _mem["retry_at"] = time.time() + 600
            _set(last_check=time.time(), last_result=f"เริ่มโหลดไม่ได้ ({e}) จะลองใหม่ใน 10 นาที")
            log(f"Auto-update: download not started: {e}", "WARN")
            return f"เริ่มโหลดไม่ได้: {e}"
        job_id = job.id
    names = _names(ids)
    _set(last_run_day=today, last_check=time.time(),
         last_result=f"พบอัปเดต {len(ids)} ม็อด กำลังโหลด",
         pending={"stage": "downloading", "job": job_id, "mods": ids, "names": names,
                  "since": time.time(), "profiles": [], "manual": manual})
    log(f"Auto-update: {len(ids)} mod(s) changed on Steam, downloading: " + ", ".join(names.values()))
    return f"พบอัปเดต {len(ids)} ม็อด กำลังโหลด"


def _after_download(p):
    job = jobs.get(p["job"]) if p.get("job") else None
    if job and job.status in ("starting", "running"):
        return
    ok = mods.staged(p["mods"])
    failed = [i for i in p["mods"] if i not in ok]
    names = p["names"]
    if failed:
        log("Auto-update: download failed for " + ", ".join(names.get(i, i) for i in failed), "WARN")
    if not ok:
        denied = bool(job) and steam.access_denied(job)
        _set(pending=None, last_result="โหลดม็อดไม่สำเร็จ " + (
            "บัญชี Steam ที่ตั้งไว้ไม่มีสิทธิ์โหลด (ต้องเป็นบัญชีที่ซื้อ Arma 3)" if denied else "(ดู Logs / Steam login)"))
        _notify("⚠️ อัปเดตม็อดไม่สำเร็จ", ["โหลดจาก Steam Workshop ไม่สำเร็จ จะลองใหม่ในรอบถัดไป",
                                           "บัญชี Steam ที่ตั้งไว้ไม่มีสิทธิ์โหลด ต้องเปลี่ยนเป็นบัญชีที่ซื้อ Arma 3" if denied else
                                           "ถ้าเกิดซ้ำ ลองกด Test login ที่หน้า Steam Updater"] + _mod_lines(
            {i: names.get(i, i) for i in failed}), 0xE67E22)
        return
    busy = _users(ok)
    busy_ids = {i for i in ok if _users([i])}
    free = [i for i in ok if i not in busy_ids]
    installed = mods.install_staged(free) if free else []
    _copy_keys(installed)
    lines = _mod_lines({i: names.get(i, i) for i in ok})
    fields = []
    if failed:
        fields.append(("โหลดไม่สำเร็จ (จะลองใหม่รอบหน้า)", "\n".join("• " + names.get(i, i) for i in failed)))
    if busy:
        srv = ", ".join(n for _, n in busy)
        fields.append(("สถานะ", f"โหลดเสร็จแล้ว · จะรีสตาร์ท **{srv}** อัตโนมัติเมื่อไม่มีผู้เล่นออนไลน์"))
        _set(pending={**p, "stage": "waiting", "mods": sorted(busy_ids), "profiles": [pid for pid, _ in busy]},
             last_result=f"โหลดเสร็จ รอรีสตาร์ท {srv} เมื่อไม่มีคนออนไลน์")
        log(f"Auto-update: downloaded, waiting for {srv} to be empty before restarting")
    else:
        fields.append(("สถานะ", "ติดตั้งเรียบร้อย ไม่มีเซิร์ฟที่ใช้ม็อดเหล่านี้เปิดอยู่ จึงไม่ต้องรีสตาร์ท"))
        _set(pending=None, last_result=f"ติดตั้งอัปเดต {len(installed)} ม็อดแล้ว")
    _notify(f"🧩 ม็อดอัปเดต {len(ok)} ตัว", lines, 0x3498DB, fields)


def _players(pid):
    p = profiles.get(pid)
    q = a2s.query("127.0.0.1", int(p["port"]) + 1)
    return None if q is None else int(q.get("players") or 0)


def _wait_and_restart(p, s):
    names, pnames = p["names"], {x["id"]: x["name"] for x in profiles.list_profiles()}
    p = {**p, "profiles": [pid for pid in p["profiles"] if pid in pnames]}  # a deleted profile can't be waited for
    stopped = [pid for pid in p.get("stopped") or [] if pid in pnames]  # stopped by an earlier, interrupted try
    running = [pid for pid in p["profiles"] if _is_running(pid)]
    if running:
        counts = {pid: _players(pid) for pid in running}
        if any(c is None or c > 0 for c in counts.values()):  # someone online, or server still loading
            _mem.pop("empty_since", None)
            _mem["players"] = counts
            return
        _mem["players"] = counts
        first = _mem.setdefault("empty_since", time.time())
        if time.time() - first < max(0, float(s.get("empty_minutes") or 0)) * 60:
            return
    _mem.pop("empty_since", None)
    for pid in running:
        _set(pending={**p, "stopped": stopped + [pid]})  # saved first: a panel restart now still starts it again
        try:
            profiles.stop(pid)  # returns when the process is gone
        except RuntimeError as e:
            log(f"Auto-update: could not stop {pnames[pid]}, will try again: {e}", "WARN")
            _set(pending={**p, "stopped": stopped})
            continue
        stopped.append(pid)
    if stopped:
        time.sleep(3)  # let Windows release the file handles
    # a mod may still be used by a server that is not part of this update (started later): leave it
    still = {i for i in p["mods"] if _users([i])}
    installed = mods.install_staged([i for i in p["mods"] if i not in still])
    _copy_keys(installed)
    started, errors = [], []
    for pid in stopped:
        try:
            if _is_running(pid):  # someone already started it by hand
                continue
            profiles.launch(pid)
            started.append(pnames[pid])
        except Exception as e:  # noqa: BLE001
            errors.append(f"{pnames[pid]}: {e}")
            log(f"Auto-update: could not start {pnames[pid]} again: {e}", "ERROR")
    if still:
        _set(pending={**p, "stopped": [], "mods": sorted(still), "profiles": [pid for pid, _ in _users(still)]})
    else:
        _set(pending=None)
    msg = f"ติดตั้งอัปเดต {len(installed)} ม็อดแล้ว"
    if started:
        msg += " · รีสตาร์ท " + ", ".join(started)
    _set(last_result=msg + (" · เปิดเซิร์ฟไม่สำเร็จ: " + "; ".join(errors) if errors else ""))
    fields = []
    if started:
        fields.append(("รีสตาร์ทแล้ว", "\n".join("• " + n for n in started)))
    if not stopped:
        fields.append(("สถานะ", "เซิร์ฟถูกปิดไปก่อนแล้ว จึงติดตั้งโดยไม่ต้องรีสตาร์ท"))
    if errors:
        fields.append(("⚠️ เปิดเซิร์ฟกลับไม่สำเร็จ", "\n".join(errors)))
    _notify("✅ ติดตั้งอัปเดตม็อดแล้ว" if not errors else "⚠️ ติดตั้งม็อดแล้ว แต่เปิดเซิร์ฟกลับไม่สำเร็จ",
            _mod_lines({i: names.get(i, i) for i in installed}) or ["(ไม่มีม็อดที่ต้องติดตั้ง)"],
            0x2ECC71 if not errors else 0xE74C3C, fields)
    log("Auto-update: " + msg)


def _is_running(pid):
    try:
        return profiles.is_running(pid)
    except Exception:  # noqa: BLE001
        return False


def _due(s, now=None):
    now = now or datetime.now()
    m = TIME_RX.match(s.get("check_time") or "")
    if not m:
        return False
    at = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    return now >= at and s.get("last_run_day") != now.strftime("%Y-%m-%d")


def tick():
    s = _state()
    p = s.get("pending")
    if p:
        if p.get("stage") == "downloading":
            _after_download(p)
        elif p.get("stage") == "waiting":
            _wait_and_restart(p, s)
        return
    if _run_now.is_set():
        _run_now.clear()
        _start_download(manual=True)
    elif s["enabled"] and _due(s) and time.time() >= _mem.get("retry_at", 0):
        _start_download()


def _loop():
    while True:
        try:
            tick()
        except Exception as e:  # noqa: BLE001
            log(f"Auto-update error: {e}", "ERROR")
            _mem["retry_at"] = time.time() + 600
        _wake.wait(POLL_SECONDS)
        _wake.clear()


def start():
    threading.Thread(target=_loop, name="autoupdate", daemon=True).start()


# ================================================================ web API helpers
def public():
    s = _state()
    sb_hook = bool(scoreboard._state().get("webhook_enc"))
    p = s.get("pending")
    pend = None
    if p:
        pend = {"stage": p.get("stage"), "mods": list(p.get("names", {}).values()) if p.get("stage") == "downloading"
                else [p["names"].get(i, i) for i in p.get("mods", [])],
                "servers": [], "since": p.get("since")}
        for pid in p.get("profiles", []):
            try:
                name = profiles.get(pid)["name"]
            except KeyError:
                continue
            pend["servers"].append({"name": name, "running": _is_running(pid),
                                    "players": (_mem.get("players") or {}).get(pid)})
        pend["empty_since"] = _mem.get("empty_since")
    return {"enabled": s["enabled"], "check_time": s["check_time"], "empty_minutes": s["empty_minutes"],
            "has_webhook": bool(s["webhook_enc"]), "scoreboard_webhook": sb_hook,
            "last_check": s["last_check"], "last_result": s["last_result"], "pending": pend}


def update(ch):
    with _lock:
        s = _state()
        if "webhook" in ch:
            url = str(ch["webhook"] or "").strip()
            if url and not scoreboard.WEBHOOK_RX.match(url):
                raise ValueError("ลิงก์ webhook ไม่ถูกรูปแบบ (ต้องเป็น https://discord.com/api/webhooks/...)")
            s["webhook_enc"] = protect_secret(url) if url else ""
        if "check_time" in ch:
            t = str(ch["check_time"] or "").strip()
            if not TIME_RX.match(t):
                raise ValueError("เวลาเช็กต้องเป็นรูปแบบ HH:MM เช่น 05:00")
            h, m = t.split(":")
            s["check_time"] = f"{int(h):02d}:{m}"
        if "empty_minutes" in ch:
            s["empty_minutes"] = max(0, min(240, int(ch["empty_minutes"] or 0)))
        if "enabled" in ch:
            on = bool(ch["enabled"])
            if on and not s["enabled"] and _due(s):
                # switched on after today's check time: start tomorrow (use "check now" for today)
                s["last_run_day"] = datetime.now().strftime("%Y-%m-%d")
            s["enabled"] = on
        _save(s)
    _wake.set()
    return public()


def run_now():
    _run_now.set()
    _wake.set()


def cancel():
    """Forget a pending update. Downloaded files stay; the next manual Update installs them."""
    _set(pending=None, last_result="ยกเลิกงานอัปเดตที่ค้างแล้ว")
    _mem.pop("empty_since", None)
    return public()


def test_webhook():
    if not _webhook(_state()):
        raise RuntimeError("ยังไม่ได้ใส่ Discord webhook (ใส่ในการ์ดนี้ หรือที่หน้า Scoreboard)")
    if not _notify("🔔 ทดสอบแจ้งเตือนอัปเดตม็อด", ["ถ้าเห็นข้อความนี้ แปลว่า Arma Forge ส่งแจ้งเตือนเข้าห้องนี้ได้แล้ว"], 0x95A5A6):
        raise RuntimeError("ส่งไม่สำเร็จ ดูรายละเอียดในหน้า Logs")
    return True
