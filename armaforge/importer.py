"""Import settings, mods and server profiles from the FASTER desktop app (user.config XML).

Nothing is downloaded or moved: mods keep their existing folders in the Mod Staging Directory and
their existing @links in the server folder; profiles keep their Servers\\_<id> folders, RPT logs and
Arma3Profile. FASTER's generated server_config.cfg / server_basic.cfg / Arma3Profile text is kept as a
"manual edit" so each server starts exactly as it did in FASTER."""
import copy
import math
import os
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from . import mods as mods_mod
from . import profiles, settings
from .util import log, save_json


def find_config():
    if not os.environ.get("LOCALAPPDATA"):
        return None  # FASTER is a Windows app; on Linux, copy its user.config over and give the path
    base = Path(os.environ["LOCALAPPDATA"]) / "FoxliCorp"
    found = sorted(base.glob("FASTER_*/*/user.config"), key=lambda f: f.stat().st_mtime)
    return found[-1] if found else None


def _settings_map(path):
    root = ET.parse(path).getroot()
    out = {}
    for s in root.iter("setting"):
        v = s.find("value")
        if v is None:
            continue
        out[s.get("name")] = v if s.get("serializeAs") == "Xml" else (v.text or "")
    return out


def _t(el, tag, default=""):
    x = el.find(tag) if el is not None else None
    return (x.text or "") if x is not None and x.text is not None else default


def _bool(el, tag, default=False):
    v = _t(el, tag, None)
    return default if v is None else v.strip().lower() == "true"


def _num(el, tag, default=0):
    v = _t(el, tag, None)
    try:
        f = float(v)
        if not math.isfinite(f):
            return default
        return int(f) if f.is_integer() else f
    except (TypeError, ValueError):
        return default


LEVEL = {"never": 0, "disabled": 0, "off": 0, "limited distance": 1, "fade out": 1, "enabled": 1,
         "on": 1, "always": 2, "vehicles only": 2, "3d only": 1, "map only": 2, "both": 3,
         "low": 0, "normal": 1, "high": 2, "custom": 3}


DLC_TAGS = (("ContactDLCChecked", "contact"), ("GMDLCChecked", "gm"), ("PFDLCChecked", "vn"),
            ("CSLADLCChecked", "csla"), ("WSDLCChecked", "ws"), ("SPEDLCChecked", "spe"),
            ("RFDLCChecked", "rf"), ("EFDLCChecked", "ef"))


def _lvl(el, tag, default=0):
    v = _t(el, tag, "").strip().lower()
    return LEVEL.get(v, default)


# ---------------------------------------------------------------------- mods
def _existing_links(arma_dir):
    """{normalized target path: '@folder'} for links FASTER created in the server folder."""
    out = {}
    if not arma_dir or not Path(arma_dir).is_dir():
        return out
    for child in Path(arma_dir).iterdir():
        if child.name.startswith("@") and (child.is_symlink() or os.path.isjunction(child)):
            out[os.path.normcase(os.path.realpath(child))] = child.name
    return out


def import_mods(cfg, arma_dir):
    links = _existing_links(arma_dir)
    with mods_mod._lock:
        mods = mods_mod._load()
        have = {m["id"] for m in mods}
        added, id_map = 0, {}
        coll = cfg.get("armaMods")
        items = coll.iter("ArmaMod") if coll is not None else []
        for am in items:
            is_local = _bool(am, "IsLocal")
            fid = _t(am, "WorkshopId")
            mid = ("local_" + re.sub(r"[^A-Za-z0-9]", "", fid)) if is_local else fid
            id_map[fid] = mid
            if not mid or mid in have:
                continue
            path = _t(am, "Path")
            name = _t(am, "Name") or mid
            folder = links.get(os.path.normcase(os.path.realpath(path))) if path else None
            if not folder or folder in {m.get("folder") for m in mods}:
                folder = mods_mod._unique_folder(mods, name)
            mods.append({
                "id": mid, "type": "local" if is_local else "steam", "name": name, "folder": folder,
                "path": path, "steam_updated": _num(am, "SteamLastUpdated"),
                "installed_updated": _num(am, "LocalLastUpdated"), "size": _num(am, "Size"),
                "author": _t(am, "Author"), "added": _num(am, "LocalLastUpdated"),
            })
            have.add(mid)
            added += 1
        # mods a profile uses but FASTER's library no longer lists (files deleted): add as "not installed"
        staging = settings.get().get("mod_staging_dir") or ""
        by_target = {}
        for target, folder in links.items():
            by_target[os.path.basename(target)] = folder
        pr = cfg.get("Profiles")
        for pm in (pr.iter("ProfileMod") if pr is not None else []):
            fid = _t(pm, "Id")
            if not fid or fid in have or _bool(pm, "IsLocal"):
                continue
            name = _t(pm, "Name") or f"Workshop {fid}"
            folder = by_target.get(fid)
            if not folder or folder in {m.get("folder") for m in mods}:
                folder = mods_mod._unique_folder(mods, name)
            path = str(Path(staging) / fid) if staging and (Path(staging) / fid).is_dir() else ""
            mods.append({"id": fid, "type": "steam", "name": name, "folder": folder, "path": path,
                         "steam_updated": 0, "installed_updated": 0, "size": 0, "added": 0})
            have.add(fid)
            id_map[fid] = fid
            added += 1
        mods_mod._save(mods)
    return added, id_map


# ---------------------------------------------------------------------- profiles
def _profile(sp, id_map):
    fid = _t(sp, "Id")
    pid = re.sub(r"[^a-f0-9]", "", fid.lower()) or uuid.uuid4().hex
    p = copy.deepcopy(profiles.DEFAULT_PROFILE)
    p["name"] = _t(sp, "Name") or fid
    p["dir_name"] = fid if re.fullmatch(r"[\w-]+", fid) else "_" + pid
    p["executable"] = Path(_t(sp, "Executable") or "arma3server_x64.exe").name
    p["port"] = _num(sp, "Port", 2302)

    entries = []
    for pm in sp.iter("ProfileMod"):
        mid = id_map.get(_t(pm, "Id"), _t(pm, "Id"))
        e = {"id": mid, "client": _bool(pm, "ClientSideChecked"), "server": _bool(pm, "ServerSideChecked"),
             "hc": _bool(pm, "HeadlessChecked"), "opt": _bool(pm, "OptChecked"),
             "_prio": _num(pm, "LoadPriority", 9999)}
        if e["client"] or e["server"] or e["hc"] or e["opt"]:
            entries.append(e)
    entries.sort(key=lambda e: e["_prio"])
    for e in entries:
        e.pop("_prio")
    p["mods"] = entries

    c = sp.find("ServerCfg")
    s = p["server"]
    s.update({
        "hostname": _t(c, "Hostname", s["hostname"]), "password": _t(c, "Password"),
        "password_admin": _t(c, "PasswordAdmin"), "max_players": _num(c, "MaxPlayers", 32),
        "motd": _t(c, "Motd"), "motd_interval": _num(c, "MotdInterval", 5),
        "admins": _t(c, "Admins").replace("\n", ","), "voting_enabled": _bool(c, "VotingEnabled", True),
        "netlog": _bool(c, "NetLogEnabled"), "vote_threshold": _num(c, "VoteThreshold", 0.33),
        "vote_min_players": _num(c, "VoteMissionPlayers", 1), "kick_duplicate": _bool(c, "KickDuplicates", True),
        "loopback": _bool(c, "Loopback"), "upnp": _bool(c, "Upnp"),
        "allowed_file_patching": {"no clients": 0, "headless clients only": 1, "headless only": 1,
                                  "all clients": 2}.get(_t(c, "AllowedFilePatching").lower(), 0),
        "disconnect_timeout": _num(c, "DisconnectTimeout", 90), "max_desync": _num(c, "MaxDesync", 150),
        "max_ping": _num(c, "MaxPing", 200), "max_packet_loss": _num(c, "MaxPacketLoss", 50),
        "kick_slow_network": _bool(c, "KickClientOnSlowNetwork"),
        "lobby_idle_timeout": _num(c, "LobbyIdleTimeout", 300), "briefing_timeout": _num(c, "BriefingTimeOut", 60),
        "role_timeout": _num(c, "RoleTimeOut", 90), "voting_timeout": _num(c, "VotingTimeOut", 60),
        "debriefing_timeout": _num(c, "DebriefingTimeOut", 45),
        "log_objects_not_found": _bool(c, "logObjectNotFound", True),
        "skip_description_parsing": _bool(c, "skipDescriptionParsing"),
        "ignore_mission_load_errors": _bool(c, "IgnoreMissionLoadErrors"),
        "queue_size_log_g": _num(c, "QueueSizeLogG"),
        "antiflood_enabled": _bool(c, "AntiFloodEnabled"), "cycle_time": _num(c, "AntiFloodCycleTime", 0.5),
        "cycle_limit": _num(c, "AntiFloodCycleLimit", 400), "cycle_hard_limit": _num(c, "AntiFloodCycleHardLimit", 4000),
        "antiflood_kick": _bool(c, "AntiFloodEnableKick"),
        "verify_signatures": 0 if _t(c, "VerifySignatures").lower() in ("disabled", "0") else 2,
        "drawing_in_map": _bool(c, "DrawingInMap", True), "von_enabled": _bool(c, "VonActivated", True),
        "von_codec_quality": _num(c, "VonCodecQuality", 30),
        "von_codec": 0 if _t(c, "VonCodec").upper() == "SPEEX" else 1,
        "skip_lobby": _bool(c, "SkipLobby"), "log_file": _t(c, "LogFile", "server_console.log"),
        "battleye": _bool(c, "BattlEye", True), "timestamp_format": _t(c, "TimeStampFormat", "short"),
        "required_build": _num(c, "RequiredBuild") if _bool(c, "RequiredBuildChecked") else 0,
        "steam_protocol_max_data_size": _num(c, "SteamProtocolMaxDataSize", 1024),
        "ranking": _bool(sp, "RankingChecked"),
        "server_command_password": _t(c, "ServerCommandPassword"),
        "arma_units_timeout": _num(c, "ArmaUnitsTimeout", 30),
        "mission_http_url": _t(c, "MissionHTTPDownloadBaseURL"),
        "on_user_connected": _t(c, "OnUserConnected"), "on_user_disconnected": _t(c, "OnUserDisconnected"),
        "double_id_detected": _t(c, "DoubleIdDetected"), "on_user_kicked": _t(c, "OnUserKicked"),
        "on_unsigned_data": _t(c, "OnUnsignedData"), "on_hacked_data": _t(c, "OnHackedData"),
        "on_different_data": _t(c, "OnDifferentData"),
    })
    hc_ips = _t(c, "HeadlessClients").replace("\n", ",")
    p["headless"] = {"enabled": _bool(c, "HeadlessClientEnabled"), "count": max(1, _num(sp, "HeadlessNumber", 1)),
                     "headless_ips": hc_ips or "127.0.0.1",
                     "local_ips": _t(c, "LocalClient").replace("\n", ",") or "127.0.0.1"}
    m = p["missions"]
    m.update({"override": _bool(sp, "MissionSelectorOverride"), "difficulty_preset": _t(c, "ForcedDifficulty", "Custom"),
              "persistent": _bool(c, "Persistent"), "auto_init": _bool(c, "AutoInit"),
              "auto_select": _bool(c, "AutoSelectMission"), "random_order": _bool(c, "RandomMissionOrder")})
    m["list"] = [{"template": _t(x, "Name"), "difficulty": "", "enabled": True}
                 for x in c.iter("ProfileMission") if _bool(x, "MissionChecked")] if c is not None else []

    L = p["launch"]
    L.update({"enable_ht": _bool(sp, "EnableHyperThreading"), "huge_pages": _bool(sp, "HugePages"),
              "be_path": _t(sp, "BePath"), "keys_folder": _t(sp, "KeysFolder"), "ex_threads": _num(sp, "ExThreads"),
              "load_mission_to_memory": _bool(sp, "LoadMissionToMemory"),
              "enable_steam_logs": _bool(sp, "EnableSteamLogs"), "limit_fps": _num(sp, "LimitFPS"),
              "extra_args": _t(c, "CommandLineParameters").strip(),
              "dlc": [d for tag, d in DLC_TAGS if _bool(sp, tag)],
              "max_mem": _num(c, "MaxMem") if _bool(c, "MaxMemOverride") else 0,
              "cpu_count": _num(c, "CpuCount") if _bool(c, "CpuCountOverride") else 0})

    bc = sp.find("BasicCfg")
    p["basic"].update({
        "language": _t(bc, "Language", "English"), "view_distance": _num(bc, "ViewDistance", 2000),
        "terrain_grid": _num(bc, "TerrainGrid", 25), "max_size_guaranteed": _num(bc, "MaxSizeGuaranteed", 512),
        "max_size_nonguaranteed": _num(bc, "MaxSizeNonGuaranteed", 256), "max_msg_send": _num(bc, "MaxMsgSend", 128),
        "min_bandwidth": _num(bc, "MinBandwidth", 131072), "max_bandwidth": _num(bc, "MaxBandwidth", 10000000000),
        "min_error_to_send": _num(bc, "MinErrorToSend", 0.001), "min_error_to_send_near": _num(bc, "MinErrorToSendNear", 0.01),
        "max_custom_file_size": _num(bc, "MaxCustomFileSize", 0) * 1000,  # FASTER keeps KB, basic.cfg wants bytes
        "max_packet_size": _num(bc, "MaxPacketSize", 1400),
    })

    ap = sp.find("ArmaProfile")
    d = p["difficulty"]
    for key, tag in [("reducedDamage", "ReducedDamage"), ("groupIndicators", "GroupIndicators"),
                     ("friendlyTags", "FriendlyTags"), ("enemyTags", "EnemyTags"), ("detectedMines", "DetectedMines"),
                     ("commands", "Commands"), ("waypoints", "Waypoints"), ("tacticalPing", "TacticalPing"),
                     ("weaponInfo", "WeaponInfo"), ("stanceIndicator", "StanceIndicator"), ("staminaBar", "StaminaBar"),
                     ("weaponCrosshair", "WeaponCrosshair"), ("visionAid", "VisionAid"),
                     ("thirdPersonView", "ThirdPersonView"), ("cameraShake", "CameraShake"),
                     ("scoreTable", "ScoreTable"), ("deathMessages", "DeathMessages"), ("vonID", "VonID"),
                     ("mapContentFriendly", "MapContentFriendly"), ("mapContentEnemy", "MapContentEnemy"),
                     ("mapContentMines", "MapContentMines"), ("autoReport", "AutoReport"),
                     ("multipleSaves", "MultipleSaves"), ("ai_level_preset", "AiLevelPreset")]:
        d[key] = _lvl(ap, tag, d[key])
    d["skill_ai"] = _num(ap, "SkillAi", 0.5)
    d["precision_ai"] = _num(ap, "PrecisionAi", 0.5)

    # keep FASTER's exact generated files so the server behaves exactly as before
    p["manual"] = {
        "server_cfg": _t(c, "ServerCfgContent") or None,
        "basic_cfg": _t(bc, "BasicContent") or None,
        "arma3profile": _t(ap, "ArmaProfileContent") or None,
    }
    return pid, p


def run(path=None, overwrite=False):
    path = Path(path) if path else find_config()
    if not path or not path.exists():
        raise RuntimeError("FASTER user.config not found (looked in %LOCALAPPDATA%\\FoxliCorp).")
    cfg = _settings_map(path)

    # global settings (Steam password is NOT imported: FASTER encrypts it with its own key)
    s = settings.get()
    changes = {}
    if cfg.get("serverPath"):
        changes["arma_dir"] = cfg["serverPath"]
    if cfg.get("modStagingDirectory"):
        changes["mod_staging_dir"] = cfg["modStagingDirectory"]
    if cfg.get("steamUserName"):
        changes["steam_user"] = cfg["steamUserName"]
    if cfg.get("checkForModUpdates"):
        changes["check_mod_updates_on_start"] = cfg["checkForModUpdates"].lower() == "true"
    branch = (cfg.get("serverBranch") or "").lower()
    if branch in settings.BRANCHES:
        changes["branch"] = branch
    if cfg.get("usingPerfBinaries", "").lower() == "true":
        changes["branch"] = "profiling"
    steamcmd = cfg.get("steamCMDPath") or ""
    if not steamcmd and changes.get("arma_dir"):
        guess = Path(changes["arma_dir"]).parent / "steamcmd"
        if (guess / "steamcmd.exe").exists():
            steamcmd = str(guess)
    if steamcmd:
        changes["steamcmd_dir"] = steamcmd
    settings.update(changes)

    added_mods, id_map = import_mods(cfg, changes.get("arma_dir") or s.get("arma_dir"))

    imported, skipped = [], []
    pr = cfg.get("Profiles")
    for sp in (pr.iter("ServerProfile") if pr is not None else []):
        pid, p = _profile(sp, id_map)
        f = profiles._file(pid)
        if f.exists() and not overwrite:
            skipped.append(p["name"])
            continue
        p["id"] = pid
        save_json(f, p)
        imported.append(p["name"])
    log(f"Imported from FASTER ({path}): {added_mods} mods, profiles {imported}, skipped {skipped}")
    return {"config": str(path), "settings": {k: v for k, v in changes.items()},
            "mods_added": added_mods, "profiles_imported": imported, "profiles_skipped": skipped}
