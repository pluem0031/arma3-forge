"""Mod library: Steam Workshop + local mods, stored in data/mods.json."""
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from . import osdep, settings, steam
from .util import DATA, dir_size, load_json, log, safe_name, save_json

MODS_FILE = DATA / "mods.json"
_lock = threading.RLock()


def _load():
    return load_json(MODS_FILE, list)


def _save(mods):
    save_json(MODS_FILE, mods)


def all_mods():
    with _lock:
        mods = _load()
        for m in mods:
            m["installed"] = bool(m.get("path")) and Path(m["path"]).is_dir()
            if m.get("staged_ok") and not staged([m["id"]]):
                m.pop("staged_ok")  # the downloaded copy is gone
        return mods


def get(mod_id):
    for m in all_mods():
        if m["id"] == str(mod_id):
            return m
    return None


def _unique_folder(mods, name, own_id=None):
    base = "@" + safe_name(name)
    folder, n = base, 2
    taken = {str(m.get("folder")).lower() for m in mods if m["id"] != own_id}
    while folder.lower() in taken:  # Windows: @ACE and @ace are the same folder
        folder = f"{base}_{n}"
        n += 1
    return folder


def parse_ids(text):
    """Accept workshop IDs or URLs (…?id=123), separated by anything."""
    ids = []
    for word in re.split(r"[\s,;]+", str(text or "")):  # in a link only id= counts, not other numbers in it
        ids += re.findall(r"[?&]id=(\d{6,})", word) or ([] if "://" in word else re.findall(r"\d{6,}", word))
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


# ---------------------------------------------------------------- add / remove
def add_steam(ids):
    details = steam.workshop_details(ids)
    added = []
    with _lock:
        mods = _load()
        existing = {m["id"] for m in mods}
        for i in ids:
            if i in existing:
                continue
            d = details.get(i, {})
            if d and str(d.get("consumer_app_id")) not in ("", steam.ARMA_GAME_APPID, "None"):
                log(f"Workshop item {i} is not an Arma 3 item, skipped", "WARN")
                continue
            name = d.get("title") or f"Workshop {i}"
            m = {
                "id": i, "type": "steam", "name": name,
                "folder": _unique_folder(mods, name),
                "path": "", "steam_updated": d.get("time_updated", 0),
                "installed_updated": 0, "size": int(d.get("file_size") or 0),
                "added": int(time.time()),
            }
            mods.append(m)
            added.append(m)
        _save(mods)
    return added


def add_local(path, name=""):
    path = str(path or "").strip().strip('"').strip()
    p = Path(path)
    if not path or not p.is_absolute():  # "" would be Arma Forge's own folder
        raise RuntimeError("ใส่ path เต็มของโฟลเดอร์ม็อด เช่น D:\\mods\\@MyMod")
    if not p.is_dir():
        raise RuntimeError(f"Folder not found: {path}")
    with _lock:
        mods = _load()
        for m in mods:
            if m["type"] == "local" and Path(m["path"]) == p:
                return {**m, "existing": True}
        name = name or p.name.lstrip("@")
        m = {
            "id": "local_" + uuid.uuid4().hex[:8], "type": "local", "name": name,
            "folder": _unique_folder(mods, name), "path": str(p),
            "steam_updated": 0, "installed_updated": int(time.time()),
            "size": dir_size(p), "added": int(time.time()),
        }
        mods.append(m)
        _save(mods)
        return m


def scan_local_folders():
    """Add every @folder found in the configured local mod folders."""
    s = settings.get()
    roots = list(s.get("local_mod_folders") or [])
    found = []
    staging_ws = None
    try:
        staging_ws = steam.workshop_content_dir()
    except RuntimeError:
        pass
    for root in roots:
        rp = Path(root)
        if not rp.is_dir():
            continue
        for child in rp.iterdir():
            if child.is_dir() and child.name.startswith("@") and not osdep.is_dir_link(child):
                if staging_ws and staging_ws in child.parents:
                    continue
                m = add_local(str(child))
                if not m.get("existing"):
                    found.append(m)
    return found


def delete(mod_id, remove_files=True):
    with _lock:
        mods = _load()
        m = next((x for x in mods if x["id"] == str(mod_id)), None)
        if not m:
            return False
        unlink(m)
        if remove_files and m["type"] == "steam" and m.get("path") and Path(m["path"]).is_dir():
            shutil.rmtree(m["path"], ignore_errors=True)
        if remove_files and m["type"] == "steam" and staged([m["id"]]):  # downloaded, not installed yet
            shutil.rmtree(steam.workshop_content_dir() / m["id"], ignore_errors=True)
        mods = [x for x in mods if x["id"] != m["id"]]
        _save(mods)
    log(f"Deleted mod {m['name']} ({m['id']})")
    return True


def rename(mod_id, name):
    with _lock:
        mods = _load()
        for m in mods:
            if m["id"] == str(mod_id):
                unlink(m)
                m["name"] = name
                m["folder"] = _unique_folder(mods, name, own_id=m["id"])
        _save(mods)


# ---------------------------------------------------------------- download / update
def _after_download(ids):
    """Runs when a download job ends. FASTER layout: <staging>\\<workshop id>; SteamCMD's download is
    moved there. A mod that a running server uses is never touched: Windows locks its .pbo files, so
    replacing it would leave a broken mod. It is installed at the next Launch instead."""
    def done(job):
        from . import profiles
        try:
            waiting = staged(ids)
        except RuntimeError:
            return
        details = steam.workshop_details(ids)
        ready = [i for i in waiting if _complete(i, job, details)]
        with profiles._lock:  # no server can start halfway through
            busy = profiles.mods_in_use(ready)
            installed = install_staged([i for i in ready if i not in busy], job.emit)
            with _lock:
                mods = _load()
                staging = Path(settings.get()["mod_staging_dir"])
                for m in mods:
                    p = staging / m["id"]
                    if m["id"] in busy:
                        m["staged_ok"] = True
                        job.emit(f"OK  {m['name']}: โหลดเสร็จแล้ว แต่เซิร์ฟ {', '.join(busy[m['id']])} กำลังใช้อยู่ "
                                 "จะติดตั้งให้ตอนกด Launch ครั้งหน้า (กด Stop แล้ว Launch)")
                    elif m["id"] in installed:
                        job.emit(f"OK  {m['name']} -> {p}")
                    elif m["id"] in ids and m["id"] not in ready:
                        if job.exit_code == 0 and m["id"] not in waiting and p.is_dir() and any(p.iterdir()):
                            m["path"] = str(p)  # the files were already in place
                            m["steam_updated"] = (details.get(m["id"]) or {}).get("time_updated", m.get("steam_updated", 0))
                            m["installed_updated"] = m["steam_updated"] or int(time.time())
                            m["size"] = dir_size(p)
                            job.emit(f"OK  {m['name']} -> {p}")
                        else:
                            job.failed = True
                            why = _steam_error(m["id"], job)
                            job.emit(f"!!  {m['name']} ({m['id']}) was not downloaded{why}. Large mods sometimes time out; try Update again.")
                _save(mods)
        if job.failed and steam.access_denied(job):
            job.emit("❌ Steam ไม่ให้บัญชีนี้โหลดไฟล์ (Access Denied): บัญชีที่ตั้งไว้น่าจะไม่ได้เป็นเจ้าของ Arma 3 "
                     "(เกมที่ยืมผ่าน Steam Family ใช้ไม่ได้) เปลี่ยนเป็นบัญชีที่ซื้อ Arma 3 ที่หน้า Steam Updater")
    return done


def staged(ids):
    """Workshop ids whose fresh SteamCMD download is still waiting in the workshop content folder."""
    try:
        base = steam.workshop_content_dir()
    except RuntimeError:
        return []
    return [str(i) for i in ids if (base / str(i)).is_dir() and any((base / str(i)).iterdir())]


def _complete(i, job, details):
    """Did SteamCMD finish this download? (A killed job can leave a half-written folder.)"""
    if any(f"Success. Downloaded item {i} " in text + " " for _, text in list(job.lines)):
        return True
    size = int((details.get(i) or {}).get("file_size") or 0)
    return bool(size) and dir_size(steam.workshop_content_dir() / i) == size


def _steam_error(i, job):
    """SteamCMD's own reason, e.g. " (No Connection)"."""
    found = [m.group(1) for _, text in list(job.lines) if (m := re.search(rf"Download item {i} failed( \([^)]*\))", text))]
    return found[-1] if found else ""


def install_staged(ids, emit=None):
    """Move downloaded copies into <staging>/<id>. Only call when no running server uses these mods.
    The old folder is renamed aside first, so a failed move leaves the old version working."""
    emit = emit or log
    ids = staged(ids)
    if not ids:
        return []
    base = steam.workshop_content_dir()
    staging = Path(settings.get()["mod_staging_dir"])
    details = steam.workshop_details(ids)
    now, done = int(time.time()), []
    with _lock:
        mods = _load()
        for m in mods:
            if m["id"] not in ids:
                continue
            src, p = base / m["id"], staging / m["id"]
            old = p.with_name(p.name + ".old")
            unlink(m)
            try:
                if old.exists():
                    shutil.rmtree(old, ignore_errors=True)
                if p.exists():
                    os.replace(p, old)
                os.replace(src, p)
            except OSError as e:
                if old.exists() and not p.exists():
                    os.replace(old, p)
                emit(f"!!  {m['name']} ({m['id']}) could not be installed: {e}")
                continue
            shutil.rmtree(old, ignore_errors=True)
            d = details.get(m["id"], {})
            m["path"] = str(p)
            m["steam_updated"] = d.get("time_updated", m.get("steam_updated", 0))
            m["installed_updated"] = m["steam_updated"] or now
            m["size"] = dir_size(p)
            m.pop("staged_ok", None)
            done.append(m["id"])
            emit(f"Installed update: {m['name']} ({m['id']})")
        _save(mods)
    return done


def download(ids, purge=False, guard_code="", on_exit=None):
    ids = [str(i) for i in ids]
    with _lock:
        mods = {m["id"]: m for m in _load()}
    ids = [i for i in ids if i.isdigit() and mods.get(i, {}).get("type") == "steam"]
    if not ids:
        raise RuntimeError("No Workshop mods selected.")
    steam.check_ready(guard_code)
    if purge:
        for i in ids:
            m = mods[i]
            unlink(m)
            if m.get("path") and Path(m["path"]).is_dir():
                shutil.rmtree(m["path"], ignore_errors=True)
    return steam.download_workshop(ids, on_exit or _after_download(ids), guard_code)


def check_updates():
    """Ids of mods that changed on Steam. Raises RuntimeError when Steam can't be reached."""
    with _lock:
        steam_ids = [m["id"] for m in _load() if m["type"] == "steam"]
    details = steam.workshop_details(steam_ids, strict=True)  # network: don't hold the lock
    with _lock:
        mods = _load()
        outdated = []
        for m in mods:
            d = details.get(m["id"])
            if not d:
                continue
            m["steam_updated"] = d.get("time_updated", m.get("steam_updated", 0))
            if m.get("name", "").startswith("Workshop ") and d.get("title"):
                m["name"] = d["title"]
            if m["steam_updated"] and m["steam_updated"] > m.get("installed_updated", 0):
                outdated.append(m["id"])
        _save(mods)
    return outdated


def import_launcher_preset(html):
    """Arma 3 Launcher preset (.html): collect workshop links and the preset's mod names."""
    ids = parse_ids(" ".join(re.findall(r"filedetails/\?id=(\d+)", html or "")))
    if not ids:
        raise RuntimeError("No Steam Workshop links found in that preset file.")
    return ids, add_steam(ids)


# ---------------------------------------------------------------- links & keys
def _link_path(m):
    arma = (settings.get().get("arma_dir") or "").strip()
    if not arma:
        raise RuntimeError("Set the Arma 3 server install directory in Settings first.")
    return Path(arma) / m["folder"]


def unlink(m):
    try:
        lp = _link_path(m)
    except RuntimeError:
        return
    if osdep.is_dir_link(lp):
        osdep.remove_dir_link(lp)  # removes only the link (junction or symlink), never the mod files


def link(m):
    """Link  <arma>/@Name  ->  mod source folder (Windows junction, no admin needed / Linux symlink)."""
    if not m.get("path") or not Path(m["path"]).is_dir():
        raise RuntimeError(f"Mod '{m['name']}' is not downloaded/installed.")
    lp = _link_path(m)
    if Path(m["path"]).resolve() == lp.resolve() and lp.is_dir() and not osdep.is_dir_link(lp):
        return lp  # local mod that already lives in the Arma folder
    if osdep.is_dir_link(lp):
        if osdep.same_path(lp, m["path"]):
            return lp
        unlink(m)
    elif lp.exists():
        raise RuntimeError(f"{lp} already exists and is a real folder, not a link. Rename or remove it.")
    try:
        osdep.make_dir_link(lp, m["path"])
    except OSError as e:
        raise RuntimeError(f"Could not link {m['name']}: {e}")
    return lp


def mod_keys(m):
    if not m.get("path") or not Path(m["path"]).is_dir():
        return []
    return [p for p in Path(m["path"]).rglob("*.bikey")]


def _keys_dir():
    arma = (settings.get().get("arma_dir") or "").strip()
    if not arma:  # "" would be Arma Forge's own folder
        raise RuntimeError("Set the Arma 3 server install directory in Settings first.")
    return Path(arma) / "keys"


def copy_keys(mod_ids):
    keys_dir = _keys_dir()
    keys_dir.mkdir(parents=True, exist_ok=True)
    copied = []
    for mid in mod_ids:
        m = get(mid)
        if not m:
            continue
        for k in mod_keys(m):
            shutil.copy2(k, keys_dir / k.name)
            copied.append(k.name)
    return copied


def ensure_keys(mod_list):
    """Before launch: put the keys of these mods in <arma>/keys, or the server kicks players for them
    ("not signed by a key accepted by this server"). Only adds or refreshes files, never removes any.
    Keys under a mod's "optionals" folder are left out: those parts are not loaded, and accepting them
    is a choice (the Copy Mods keys button still copies them). Returns (copied, mods without a key)."""
    keys_dir = _keys_dir()
    keys_dir.mkdir(parents=True, exist_ok=True)
    copied, no_key = [], []
    for m in mod_list:
        root = Path(m["path"])
        found = [k for k in mod_keys(m)
                 if "optionals" not in (x.lower() for x in k.relative_to(root).parts)]
        if not found:
            no_key.append(m["name"])
        for k in found:
            dst = keys_dir / k.name
            if not dst.is_file() or dst.read_bytes() != k.read_bytes():
                shutil.copy2(k, dst)
                copied.append(k.name)
    return copied, no_key


def clear_keys():
    keys_dir = _keys_dir()
    removed = []
    if keys_dir.is_dir():
        for k in keys_dir.glob("*.bikey"):
            if k.name.lower() != "a3.bikey":
                k.unlink()
                removed.append(k.name)
    return removed


def purge_unused(used_ids):
    removed = []
    for m in all_mods():
        if m["id"] not in used_ids:
            delete(m["id"])
            removed.append(m["name"])
    return removed
