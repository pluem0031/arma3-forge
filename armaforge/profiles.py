"""Server profiles: settings, config file generation, launch/stop, RPT logs."""
import copy
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import a2s, configgen, mods, osdep, settings
from .util import DATA, load_json, log, pid_alive, save_json

PROFILES_DIR = DATA / "profiles"

# Only these server binaries may be started. A profile can name nothing else, so nobody can make
# Launch run another program (e.g. C:\\Windows\\System32\\cmd.exe) through the "executable" field.
ALLOWED_EXES = ("arma3server_x64.exe", "arma3server.exe", "arma3serverprofiling_x64.exe")
ALLOWED_EXES_LINUX = ("arma3server_x64", "arma3server")
# Profile fields that decide what runs on this PC: only the owner may change them.
OWNER_ONLY_FIELDS = (("executable",), ("launch", "extra_args"))
RUNTIME_FILE = DATA / "runtime.json"
_lock = threading.RLock()

DEFAULT_PROFILE = {
    "name": "New profile",
    "dir_name": "",  # folder under <arma>\Servers and the -name= value (FASTER style: "_<id>")
    "executable": osdep.DEFAULT_SERVER_EXE,  # a Windows .exe name also works on Linux (mapped)
    "port": 2302,
    "mods": [],  # [{"id", "client", "server", "hc", "opt"}] in load order
    "missions": {
        "override": False, "list": [], "difficulty_preset": "Custom",
        "persistent": False, "auto_init": False, "auto_select": False, "random_order": False,
    },
    "server": {
        "hostname": "Arma Forge Arma 3 Server", "password": "", "password_admin": "",
        "server_command_password": "", "admins": "", "battleye": True, "ranking": False,
        "max_players": 32, "loopback": False, "upnp": False,
        "disconnect_timeout": 90, "max_desync": 150, "max_ping": 200, "max_packet_loss": 50,
        "antiflood_enabled": False, "cycle_time": 0.5, "cycle_limit": 400,
        "cycle_hard_limit": 4000, "antiflood_kick": False,
        "allowed_file_patching": 0, "verify_signatures": 2, "kick_duplicate": True,
        "kick_slow_network": False, "log_objects_not_found": True,
        "skip_description_parsing": False, "ignore_mission_load_errors": False,
        "lobby_idle_timeout": 300, "role_timeout": 90, "briefing_timeout": 60,
        "debriefing_timeout": 45, "voting_timeout": 60, "queue_size_log_g": 0,
        "steam_protocol_max_data_size": 1024,
        "von_enabled": True, "von_codec": 1, "von_codec_quality": 30,
        "voting_enabled": True, "vote_min_players": 1, "vote_threshold": 0.33,
        "drawing_in_map": True, "skip_lobby": False, "required_build": 0,
        "netlog": False, "log_file": "server_console.log", "timestamp_format": "short",
        "motd": "", "motd_interval": 5, "extra_config": "",
    },
    "headless": {"enabled": False, "count": 1, "headless_ips": "127.0.0.1", "local_ips": "127.0.0.1"},
    "basic": {
        "language": "English", "max_msg_send": 128, "max_size_guaranteed": 512,
        "max_size_nonguaranteed": 256, "min_bandwidth": 131072, "max_bandwidth": 10000000000,
        "min_error_to_send": 0.001, "min_error_to_send_near": 0.01, "max_custom_file_size": 0,
        "terrain_grid": 25, "view_distance": 2000,
    },
    "launch": {
        "max_mem": 0, "cpu_count": 0, "ex_threads": 0, "enable_ht": False, "huge_pages": False,
        "load_mission_to_memory": False, "enable_steam_logs": False, "no_logs": False,
        "be_path": "", "keys_folder": "", "extra_args": "",
    },
    "difficulty": {
        "reducedDamage": 0, "groupIndicators": 0, "friendlyTags": 0, "enemyTags": 0,
        "detectedMines": 0, "commands": 1, "waypoints": 1, "tacticalPing": 1, "weaponInfo": 2,
        "stanceIndicator": 2, "staminaBar": 0, "weaponCrosshair": 0, "visionAid": 0,
        "thirdPersonView": 0, "cameraShake": 1, "scoreTable": 1, "deathMessages": 1, "vonID": 1,
        "mapContentFriendly": 0, "mapContentEnemy": 0, "mapContentMines": 0, "autoReport": 0,
        "multipleSaves": 0, "ai_level_preset": 3, "skill_ai": 0.5, "precision_ai": 0.5,
    },
    # Hand-edited output panels (None = generate from the fields)
    "manual": {"server_cfg": None, "basic_cfg": None, "arma3profile": None},
}


def check_executable(name):
    """Return the allowed server file name, or raise ValueError. A bare file name only, no folders."""
    name = str(name or "").strip()
    allowed = ALLOWED_EXES + (() if osdep.IS_WIN else ALLOWED_EXES_LINUX)
    for a in allowed:
        if name.lower() == a.lower():
            return a
    raise ValueError("Server File ต้องเป็น " + " หรือ ".join(allowed) + " เท่านั้น")


def owner_field_changes(pid, data):
    """Names of owner-only fields that this update would change (empty list = none)."""
    cur = get(pid)
    changed = []
    for path in OWNER_ONLY_FIELDS:
        new, old = data, cur
        for k in path:
            new = new.get(k) if isinstance(new, dict) else None
            old = old.get(k) if isinstance(old, dict) else None
        if new is not None and str(new).strip() != str(old or "").strip():
            changed.append(".".join(path))
    return changed


def _merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _file(pid):
    if not pid.isalnum():
        raise RuntimeError("bad profile id")
    return PROFILES_DIR / f"{pid}.json"


def list_profiles():
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for f in sorted(PROFILES_DIR.glob("*.json")):
        p = get(f.stem)
        out.append({"id": p["id"], "name": p["name"], "port": p["port"], "running": is_running(p["id"])})
    return out


def get(pid):
    raw = load_json(_file(pid), None)
    if raw is None:
        raise KeyError(pid)
    p = _merge(DEFAULT_PROFILE, raw)
    p["id"] = pid
    return p


def create(name, copy_from=None):
    pid = uuid.uuid4().hex
    base = get(copy_from) if copy_from else copy.deepcopy(DEFAULT_PROFILE)
    base["id"] = pid
    base["dir_name"] = "_" + pid
    base["name"] = name or "New profile"
    save_json(_file(pid), base)
    log(f"Created profile {base['name']} ({pid})")
    return get(pid)


def update(pid, data):
    with _lock:
        p = get(pid)
        data = {k: v for k, v in data.items() if k in DEFAULT_PROFILE}
        if "executable" in data:
            data["executable"] = check_executable(data["executable"])
        p = _merge(p, data)
        if "mods" in data:
            p["mods"] = data["mods"]
        if "missions" in data and "list" in data["missions"]:
            p["missions"]["list"] = data["missions"]["list"]
        save_json(_file(pid), p)
        return p


def delete(pid):
    if is_running(pid):
        raise RuntimeError("Stop the server before deleting its profile.")
    _file(pid).unlink(missing_ok=True)
    log(f"Deleted profile {pid}")


def used_mod_ids():
    ids = set()
    for f in PROFILES_DIR.glob("*.json"):
        for e in get(f.stem)["mods"]:
            ids.add(e["id"])
    return ids


# ---------------------------------------------------------------- files
def dir_name(p):
    return p.get("dir_name") or ("_" + p["id"])


def profile_dir(pid_or_profile):
    p = pid_or_profile if isinstance(pid_or_profile, dict) else get(pid_or_profile)
    arma = (settings.get().get("arma_dir") or "").strip()
    if not arma:
        raise RuntimeError("Set the Arma 3 server install directory in Settings first.")
    return Path(arma) / "Servers" / dir_name(p)


def generated(p):
    man = p.get("manual") or {}
    return {
        "server_cfg": (configgen.sync_missions(man["server_cfg"], p) if man.get("server_cfg") is not None
                       else configgen.server_cfg(p)),
        "basic_cfg": man.get("basic_cfg") if man.get("basic_cfg") is not None else configgen.basic_cfg(p),
        "arma3profile": man.get("arma3profile") if man.get("arma3profile") is not None else configgen.arma3profile(p),
    }


def command_line(p):
    mods_by_id = {m["id"]: m for m in mods.all_mods()}
    try:
        d = profile_dir(p)
    except RuntimeError:
        d = Path("<arma_dir>") / "Servers" / dir_name(p)
    args = configgen.server_args(p, d, mods_by_id, dir_name(p))
    return subprocess.list2cmdline(args)


def preview(pid):
    p = get(pid)
    out = generated(p)
    out["command_line"] = command_line(p)
    out["manual"] = {k: v is not None for k, v in (p.get("manual") or {}).items()}
    return out


def write_files(pid):
    p = get(pid)
    d = profile_dir(p)
    name = dir_name(p)
    (d / "users" / name).mkdir(parents=True, exist_ok=True)
    g = generated(p)
    (d / configgen.SERVER_CFG).write_text(g["server_cfg"], encoding="utf-8")
    (d / configgen.BASIC_CFG).write_text(g["basic_cfg"], encoding="utf-8")
    (d / "users" / name / f"{name}.Arma3Profile").write_text(g["arma3profile"], encoding="utf-8")
    log(f"Saved config files for profile {p['name']} to {d}")
    return str(d)


# ---------------------------------------------------------------- run state
def _runtime():
    return load_json(RUNTIME_FILE, dict)


def is_running(pid):
    r = _runtime().get(pid)
    return bool(r and pid_alive(r.get("server_pid")))


def _spawn(args, arma, log_dir):
    """Start an arma3server process. Windows writes its own .rpt into -profiles; the Linux server
    prints the RPT to stdout instead, so capture it into an .rpt file there (keeps the RPT tab working)."""
    if osdep.IS_WIN:
        return subprocess.Popen(args, cwd=str(arma), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log_dir.mkdir(parents=True, exist_ok=True)
    rpt_file = log_dir / time.strftime("arma3server_%Y-%m-%d_%H-%M-%S.rpt")
    with open(rpt_file, "ab") as out:  # the child keeps its own copy of the handle
        return subprocess.Popen(args, cwd=str(arma), stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)


def _prepare_keys(p, cfg_text, mods_by_id):
    """Copy the keys of the mods players join with. Not needed when signatures are not checked."""
    checks = re.findall(r"^[ \t]*verifySignatures[ \t]*=[ \t]*(\d+)", cfg_text, re.I | re.M)
    if checks and int(checks[-1]) == 0:
        return
    wanted = [mods_by_id[e["id"]] for e in p["mods"]
              if e["id"] in mods_by_id and (e.get("client") or e.get("opt"))]
    wanted = [m for m in wanted if m.get("path") and Path(m["path"]).is_dir()]
    try:
        copied, no_key = mods.ensure_keys(wanted)
    except OSError as e:  # the server can still start, so do not block the launch
        log(f"Could not copy mod keys: {e}", "WARN")
        return
    if copied:
        log(f"Copied {len(copied)} mod key(s) to keys/: " + ", ".join(copied))
    if no_key:
        log("verifySignatures is on but these mods have no key, players using them will be kicked: "
            + ", ".join(no_key), "WARN")


def launch(pid):
    with _lock:
        if is_running(pid):
            raise RuntimeError("This server is already running.")
        p = get(pid)
        s = settings.get()
        arma = Path(s["arma_dir"] or ".")
        try:  # also catches profiles saved before this check existed, or edited by hand / imported
            exe_name = check_executable(p.get("executable") or osdep.DEFAULT_SERVER_EXE)
        except ValueError as e:
            raise RuntimeError(f"{e} - แก้ช่อง Server File ในโปรไฟล์ก่อน (โปรไฟล์นี้ตั้งไว้เป็น '{p.get('executable')}')")
        exe = osdep.server_exe(arma, exe_name)
        if not exe.exists():
            raise RuntimeError(f"Server executable not found: {exe}. Install the server on the Steam Updater page.")
        d = profile_dir(p)
        if not (d / configgen.SERVER_CFG).exists():
            raise RuntimeError("Config files are not saved yet. Click Save first.")
        cfg_file = d / configgen.SERVER_CFG  # written before the mission was changed? use the current choice
        on_disk = cfg_file.read_text(encoding="utf-8", errors="surrogateescape")
        wanted = configgen.sync_missions(on_disk, p)
        if wanted != on_disk:
            cfg_file.write_text(wanted, encoding="utf-8", errors="surrogateescape")
        mods_by_id = {m["id"]: m for m in mods.all_mods()}
        enabled = [mods_by_id[e["id"]] for e in p["mods"]
                   if e["id"] in mods_by_id and (e.get("client") or e.get("server") or e.get("hc"))]
        missing = [m["name"] for m in enabled if not m.get("path") or not Path(m["path"]).is_dir()]
        if missing:
            raise RuntimeError(f"ม็อดที่เปิดใช้ในโปรไฟล์นี้ยังไม่ได้ดาวน์โหลด {len(missing)} ตัว: "
                               + ", ".join(missing)
                               + " - ไปที่หน้า Arma Mods แล้วกดดาวน์โหลด หรือเอาติ๊กออกในแท็บ Mods ของโปรไฟล์")
        for m in enabled:
            mods.link(m)
        _prepare_keys(p, wanted, mods_by_id)
        args = configgen.server_args(p, d, mods_by_id, dir_name(p))
        args[0] = str(exe)
        if exe.resolve().parent != arma.resolve():
            raise RuntimeError(f"Server executable must be inside the Arma 3 folder: {exe}")
        log("Launching: " + subprocess.list2cmdline(args))
        proc = _spawn(args, arma, d)
        hc_pids = []
        if p["headless"].get("enabled"):
            time.sleep(2)
            for i in range(1, int(p["headless"].get("count") or 1) + 1):
                a = configgen.hc_args(p, d, mods_by_id, i)
                a[0] = str(exe)
                (d / f"hc{i}").mkdir(exist_ok=True)
                hc_pids.append(_spawn(a, arma, d / f"hc{i}").pid)
        rt = _runtime()
        rt[pid] = {"server_pid": proc.pid, "hc_pids": hc_pids, "started": time.time()}
        save_json(RUNTIME_FILE, rt)
        return rt[pid]


def stop(pid):
    rt = _runtime()
    r = rt.pop(pid, None)
    if not r:
        return False
    for p in [r.get("server_pid")] + list(r.get("hc_pids") or []):
        if p and pid_alive(p):
            osdep.kill_tree(p)
    save_json(RUNTIME_FILE, rt)
    log(f"Stopped server for profile {pid}")
    return True


def status():
    out = []
    rt = _runtime()
    for f in sorted(PROFILES_DIR.glob("*.json")):
        p = get(f.stem)
        r = rt.get(p["id"]) or {}
        running = bool(r) and pid_alive(r.get("server_pid"))
        item = {
            "id": p["id"], "name": p["name"], "port": p["port"], "running": running,
            "started": r.get("started") if running else None,
            "server_pid": r.get("server_pid") if running else None,
            "hc_running": sum(1 for h in r.get("hc_pids", []) if pid_alive(h)) if running else 0,
            "query": None,
        }
        if running:
            item["query"] = a2s.query("127.0.0.1", int(p["port"]) + 1)
        out.append(item)
    return out


# ---------------------------------------------------------------- logs & missions
def rpt(pid, offset=-1):
    d = profile_dir(pid)
    files = sorted(d.glob("*.rpt"), key=lambda f: f.stat().st_mtime) if d.is_dir() else []
    if not files:
        return {"file": None, "offset": 0, "text": ""}
    f = files[-1]
    size = f.stat().st_size
    if offset < 0 or offset > size:
        offset = max(0, size - 64 * 1024)
    with open(f, "rb") as fh:
        fh.seek(offset)
        data = fh.read(256 * 1024)
    return {"file": f.name, "offset": offset + len(data), "text": data.decode("utf-8", errors="replace")}


def missions():
    arma = (settings.get().get("arma_dir") or "").strip()
    d = Path(arma) / "mpmissions"
    if not arma or not d.is_dir():
        return []
    out = []
    for f in sorted(d.iterdir()):
        if f.suffix.lower() == ".pbo":
            out.append(f.stem)
        elif f.is_dir() and "." in f.name:
            out.append(f.name)
    return out
