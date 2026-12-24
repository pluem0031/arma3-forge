"""Server profiles: settings, config file generation, launch/stop, RPT logs."""
import codecs
import copy
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import a2s, cfgsync, configgen, jobs, mods, osdep, settings
from . import missions as missionfiles
from .util import DATA, load_json, log, save_json

PROFILES_DIR = DATA / "profiles"

# Only these server binaries may be started. A profile can name nothing else, so nobody can make
# Launch run another program (e.g. C:\\Windows\\System32\\cmd.exe) through the "executable" field.
ALLOWED_EXES = ("arma3server_x64.exe", "arma3server.exe", "arma3serverprofiling_x64.exe")
ALLOWED_EXES_LINUX = ("arma3server_x64", "arma3server")
# Profile fields that decide what runs on this PC: only the owner may change them.
OWNER_ONLY_FIELDS = (("executable",), ("launch", "extra_args"), ("launch", "be_path"))  # be_path: a DLL is loaded from it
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
        "arma_units_timeout": 30, "mission_http_url": "",
        "on_user_connected": "", "on_user_disconnected": "", "double_id_detected": "", "on_user_kicked": "",
        "on_unsigned_data": "", "on_hacked_data": "", "on_different_data": "",
    },
    "headless": {"enabled": False, "count": 1, "headless_ips": "127.0.0.1", "local_ips": "127.0.0.1"},
    "basic": {
        "language": "English", "max_msg_send": 128, "max_size_guaranteed": 512,
        "max_size_nonguaranteed": 256, "min_bandwidth": 131072, "max_bandwidth": 10000000000,
        "min_error_to_send": 0.001, "min_error_to_send_near": 0.01, "max_custom_file_size": 0,
        "terrain_grid": 25, "view_distance": 2000, "max_packet_size": 1400,
    },
    "launch": {
        "max_mem": 0, "cpu_count": 0, "ex_threads": 0, "enable_ht": False, "huge_pages": False,
        "load_mission_to_memory": False, "enable_steam_logs": False, "no_logs": False,
        "be_path": "", "keys_folder": "", "extra_args": "",
        "limit_fps": 0, "dlc": [],  # dlc: Creator DLC folders, see configgen.DLCS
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
    if not re.fullmatch(r"[A-Za-z0-9]+", str(pid)):
        raise RuntimeError("bad profile id")
    return PROFILES_DIR / f"{pid}.json"


_bad_files = set()


def _all(strict=False):
    """Every profile. A file that can't be read is logged and left out, so it doesn't take the others
    down with it; strict=True raises instead (for code that deletes what no profile uses)."""
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for f in sorted(PROFILES_DIR.glob("*.json")):
        try:
            out.append(get(f.stem))
        except KeyError:  # deleted just now
            continue
        except Exception as e:  # noqa: BLE001 - not JSON, wrong structure, odd file name
            if strict:
                raise RuntimeError(f"อ่านไฟล์โปรไฟล์ data/profiles/{f.name} ไม่ได้ จึงหยุดไว้ก่อน: {e}")
            if f.name not in _bad_files:
                _bad_files.add(f.name)
                log(f"Profile file data/profiles/{f.name} can't be read and is skipped: {e}", "ERROR")
    return out


def list_profiles():
    out = []
    for p in _all():
        out.append({"id": p["id"], "name": p["name"], "port": p["port"], "running": is_running(p["id"])})
    return out


def get(pid):
    raw = load_json(_file(pid), None)
    if raw is None:
        raise KeyError(pid)
    if not isinstance(raw, dict):
        raise ValueError("not a profile")
    for k, v in DEFAULT_PROFILE.items():  # a broken section falls back to its defaults
        if isinstance(v, (dict, list)) and k in raw and not isinstance(raw[k], type(v)):
            raw.pop(k)
    p = _merge(DEFAULT_PROFILE, raw)
    p["id"] = pid
    _fix_imported_size(p)
    return p


def _fix_imported_size(p):
    """Profiles imported before this was fixed hold FASTER's KB number where bytes are meant, while the
    text the server uses is right. Show the real value, so nobody applies 1024 bytes by mistake."""
    text, kb = p["manual"].get("basic_cfg"), p["basic"].get("max_custom_file_size")
    if text and kb and re.search(rf"(?im)^\s*MaxCustomFileSize\s*=\s*{kb}000\s*;", text):
        p["basic"]["max_custom_file_size"] = kb * 1000


def create(name, copy_from=None):
    pid = uuid.uuid4().hex
    base = get(copy_from) if copy_from else copy.deepcopy(DEFAULT_PROFILE)
    base["id"] = pid
    base["dir_name"] = "_" + pid
    base["name"] = name or "New profile"
    save_json(_file(pid), base)
    log(f"Created profile {base['name']} ({pid})")
    return get(pid)


GENERATORS = {"server_cfg": configgen.server_cfg, "basic_cfg": configgen.basic_cfg,
              "arma3profile": configgen.arma3profile}


def check_port(value):
    try:
        port = int(value)
    except (TypeError, ValueError, OverflowError):
        port = 0
    if not 1 <= port <= 65530 or port != float(value):
        raise ValueError("พอร์ตต้องเป็นตัวเลข 1-65530 (ปกติคือ 2302)")
    return port


def _check_data(data):
    """Refuse values of the wrong kind: once saved, they would break the profile."""
    if not isinstance(data, dict):
        raise ValueError("ข้อมูลโปรไฟล์ไม่ถูกต้อง")
    # dir_name is a folder on disk and is set once, when the profile is made
    data = {k: v for k, v in data.items() if k in DEFAULT_PROFILE and k != "dir_name"}
    for k, v in data.items():
        want = DEFAULT_PROFILE[k]
        if isinstance(want, (dict, list)) and not isinstance(v, type(want)):
            raise ValueError(f"ข้อมูลโปรไฟล์ไม่ถูกต้อง: {k}")
        if isinstance(want, dict):
            for k2, v2 in v.items():
                want2 = want.get(k2)
                if isinstance(want2, list) != isinstance(v2, list) or isinstance(v2, dict):
                    raise ValueError(f"ข้อมูลโปรไฟล์ไม่ถูกต้อง: {k}.{k2}")
    if "name" in data:
        data["name"] = str(data["name"] or "").strip()[:200] or "New profile"
    if "mods" in data:
        if not all(isinstance(e, dict) and isinstance(e.get("id"), str) for e in data["mods"]):
            raise ValueError("ข้อมูลโปรไฟล์ไม่ถูกต้อง: mods")
    if not all(isinstance(x, dict) and isinstance(x.get("template"), str)
               for x in data.get("missions", {}).get("list", [])):
        raise ValueError("ข้อมูลโปรไฟล์ไม่ถูกต้อง: missions.list")
    if not all(v is None or isinstance(v, str) for v in data.get("manual", {}).values()):
        raise ValueError("ข้อมูลโปรไฟล์ไม่ถูกต้อง: manual")
    known = configgen.DLCS + ("ef",)
    if not all(x in known for x in data.get("launch", {}).get("dlc", [])):
        raise ValueError("ไม่รู้จัก Creator DLC นี้")
    if "count" in data.get("headless", {}):
        hc_count(data["headless"]["count"], strict=True)
    return data


MAX_HC = 20


def hc_count(value, strict=False):
    n = configgen.num(value, -1)
    if strict and (n != int(n) or not 0 <= n <= MAX_HC):
        raise ValueError(f"จำนวน Headless Client ต้องเป็นตัวเลข 0-{MAX_HC}")
    return max(1, min(MAX_HC, int(n)))


def update(pid, data):
    with _lock:
        old = p = get(pid)
        data = _check_data(data)
        if "executable" in data:
            data["executable"] = check_executable(data["executable"])
        if "port" in data:
            data["port"] = check_port(data["port"])
        p = _merge(p, data)
        if "mods" in data:
            p["mods"] = data["mods"]
        if "missions" in data and "list" in data["missions"]:
            p["missions"]["list"] = data["missions"]["list"]
        for key, gen in GENERATORS.items():  # manual text: carry over what was changed in the form
            if p["manual"].get(key) is not None:
                p["manual"][key] = cfgsync.carry(p["manual"][key], gen(old), gen(p))
        save_json(_file(pid), p)
        return p


def differences(p):
    """Settings where a manual text (what the server uses) says something else than the form."""
    return [{**d, "panel": key} for key, gen in GENERATORS.items() if p["manual"].get(key) is not None
            for d in cfgsync.differences(p["manual"][key], gen(p))]


def take_form(pid, panel, key):
    """Put the form's value for one setting into the manual text."""
    with _lock:
        p = get(pid)
        if panel not in GENERATORS or p["manual"].get(panel) is None:
            raise ValueError("ส่วนนี้ไม่ได้ใช้ manual edit")
        p["manual"][panel] = cfgsync.take_form(p["manual"][panel], GENERATORS[panel](p), str(key))
        save_json(_file(pid), p)
    write_files(pid)
    return p


def delete(pid):
    if is_running(pid):
        raise RuntimeError("Stop the server before deleting its profile.")
    _file(pid).unlink(missing_ok=True)
    log(f"Deleted profile {pid}")


def used_mod_ids(strict=False):
    return {e["id"] for p in _all(strict) for e in p["mods"]}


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
    out["differences"] = differences(p)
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


def _alive(r, pid=None):
    """Is this PID (default: the server's) still the Arma process that launch started?"""
    return bool(r) and osdep.is_arma_server(pid or r.get("server_pid"), r.get("started"))


def is_running(pid):
    return _alive(_runtime().get(pid))


def running():
    """[(id, profile, runtime entry)] of every running server."""
    out = []
    for pid, r in _runtime().items():
        if _alive(r):
            try:
                out.append((pid, get(pid), r))
            except KeyError:
                pass
    return out


def mods_in_use(ids):
    """{mod id: [server names]} for mods that a running server has loaded (its files are locked)."""
    out = {}
    for _, p, r in running():
        ticked = {e["id"] for e in p["mods"] if e.get("client") or e.get("server") or e.get("hc")}
        for i in set(map(str, ids)) & (ticked | set(r.get("mods") or [])):
            out.setdefault(i, []).append(p["name"])
    return out


def require_mods_free(ids, what):
    busy = mods_in_use(ids)
    if busy:
        names = ", ".join((mods.get(i) or {}).get("name", i) for i in busy)
        servers = ", ".join(sorted({n for v in busy.values() for n in v}))
        raise RuntimeError(f"{what}ไม่ได้: เซิร์ฟ {servers} กำลังใช้ {names} อยู่ กด Stop เซิร์ฟก่อน")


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
        if jobs.server_update_running():
            raise RuntimeError("กำลังอัปเดตไฟล์เซิร์ฟ Arma 3 อยู่ รอให้เสร็จก่อนแล้วค่อยเปิดเซิร์ฟ")
        p = get(pid)
        port = check_port(p["port"])
        for _, other, r in running():
            used = int(r.get("port") or other["port"])
            if abs(used - port) < 5:  # one server uses its port up to +4
                raise RuntimeError(f"พอร์ต {port} ชนกับเซิร์ฟ {other['name']} ที่เปิดอยู่ (ใช้ {used}-{used + 4}) "
                                   "เปลี่ยนพอร์ตให้ห่างกันอย่างน้อย 5 หรือ Stop เซิร์ฟนั้นก่อน")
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
        gone = [e["id"] for e in p["mods"] if e["id"] not in mods_by_id
                and (e.get("client") or e.get("server") or e.get("hc"))]
        if gone:
            raise RuntimeError(f"โปรไฟล์นี้ติ๊กม็อดที่ถูกลบออกจากคลังแล้ว {len(gone)} ตัว: " + ", ".join(gone)
                               + " - เพิ่มม็อดกลับที่หน้า Arma Mods หรือเอาออกในแท็บ Mods ของโปรไฟล์ แล้วกด Save")
        no_dlc = [x for x in p["launch"].get("dlc") or [] if not (arma / x).is_dir()]
        if no_dlc:
            raise RuntimeError("ไม่พบไฟล์ Creator DLC ในโฟลเดอร์เซิร์ฟ: " + ", ".join(no_dlc)
                               + " - เลือก Branch เป็น Creator DLC ที่หน้า Steam Updater แล้วกด Install / Update Server")
        ready = [m["id"] for m in enabled if m.get("staged_ok")]
        if ready:  # updates downloaded while a server was using the mod
            busy = mods_in_use(ready)
            mods.install_staged([i for i in ready if i not in busy])
            mods_by_id = {m["id"]: m for m in mods.all_mods()}
            enabled = [mods_by_id[m["id"]] for m in enabled]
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
        run = {"server_pid": proc.pid, "hc_pids": [], "started": time.time(),
               "port": port, "mods": [m["id"] for m in enabled]}
        _save_run(pid, run)  # right away: whatever happens next, the panel can show and stop this server
        if p["headless"].get("enabled"):
            time.sleep(2)
            for i in range(1, hc_count(p["headless"].get("count")) + 1):
                try:
                    a = configgen.hc_args(p, d, mods_by_id, i)
                    a[0] = str(exe)
                    (d / f"hc{i}").mkdir(exist_ok=True)
                    run["hc_pids"].append(_spawn(a, arma, d / f"hc{i}").pid)
                except (OSError, ValueError) as e:  # the server itself is up: keep it
                    log(f"Headless client {i} of {p['name']} could not start: {e}", "ERROR")
            _save_run(pid, run)
        return run


def _save_run(pid, run):
    rt = _runtime()
    if run is None:
        rt.pop(pid, None)
    else:
        rt[pid] = run
    save_json(RUNTIME_FILE, rt)


STOP_WAIT = 15


def stop(pid):
    with _lock:
        r = _runtime().get(pid)
        if not r:
            return False
        pids = [x for x in [r.get("server_pid")] + list(r.get("hc_pids") or []) if x and _alive(r, x)]
        for x in pids:
            osdep.kill_tree(x)
        end = time.time() + STOP_WAIT  # until they are gone, their port and mod files are still in use
        while pids and time.time() < end:
            pids = [x for x in pids if _alive(r, x)]
            if pids:
                time.sleep(0.2)
        if pids:  # stays listed as running, so it can be stopped again
            raise RuntimeError("หยุดเซิร์ฟไม่สำเร็จ โปรเซสยังทำงานอยู่ (PID " + ", ".join(map(str, pids)) + ") ลองกด Stop อีกครั้ง")
        _save_run(pid, None)
    log(f"Stopped server for profile {pid}")
    return True


def status():
    out = []
    rt = _runtime()
    for p in _all():
        r = rt.get(p["id"]) or {}
        running = _alive(r)
        item = {
            "id": p["id"], "name": p["name"], "port": p["port"], "running": running,
            "started": r.get("started") if running else None,
            "server_pid": r.get("server_pid") if running else None,
            "hc_running": sum(1 for h in r.get("hc_pids", []) if _alive(r, h)) if running else 0,
            "query": None,
        }
        if running:
            item["query"] = a2s.query("127.0.0.1", int(r.get("port") or p["port"]) + 1)
        out.append(item)
    return out


# ---------------------------------------------------------------- logs & missions
def rpt(pid, offset=-1, name=None):
    """name = the log file the viewer was reading; a newer file (server restarted) starts from its top."""
    d = profile_dir(pid)
    files = sorted(d.glob("*.rpt"), key=lambda f: f.stat().st_mtime) if d.is_dir() else []
    if not files:
        return {"file": None, "offset": 0, "text": ""}
    f = files[-1]
    size = f.stat().st_size
    if name and name != f.name:
        offset = 0
    if offset < 0 or offset > size:
        offset = max(0, size - 64 * 1024)
    with open(f, "rb") as fh:
        fh.seek(offset)
        data = fh.read(256 * 1024)
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    text = dec.decode(data)
    half = len(dec.getstate()[0])  # a character cut in two at the end is read again next time
    return {"file": f.name, "offset": offset + len(data) - half, "text": text}


def missions():
    arma = (settings.get().get("arma_dir") or "").strip()
    if not arma or not Path(arma).is_dir():
        return []
    d = missionfiles.folder(arma)
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.iterdir()):
        if f.suffix.lower() == ".pbo":
            out.append(f.stem)
        elif f.is_dir() and "." in f.name:
            out.append(f.name)
    return out
