"""Global app settings (Steam Updater / paths), stored in data/settings.json."""
from pathlib import Path

from . import osdep
from .util import DATA, ROOT, load_json, save_json, protect_secret

SETTINGS_FILE = DATA / "settings.json"

# Known Arma 3 dedicated server (app 233780) branches. "custom" lets the user type any beta name.
BRANCHES = {
    "stable": {"beta": "", "password": ""},
    "creatordlc": {"beta": "creatordlc", "password": ""},
    "contact": {"beta": "contact", "password": ""},
    "profiling": {"beta": "profiling", "password": "CautionSpecialProfilingAndTestingBranchArma3"},
    "custom": {"beta": None, "password": None},
}

DEFAULTS = {
    "steamcmd_dir": str(ROOT / "steamcmd"),
    "arma_dir": "",
    "mod_staging_dir": "",
    "steam_user": "",
    "steam_pass_enc": "",
    "branch": "stable",
    "custom_beta": "",
    "custom_beta_password": "",
    "validate": True,
    "check_mod_updates_on_start": False,
    "local_mod_folders": [],
}


def get():
    s = dict(DEFAULTS)
    s.update(load_json(SETTINGS_FILE, {}))
    if not str(s["steamcmd_dir"] or "").strip():
        s["steamcmd_dir"] = DEFAULTS["steamcmd_dir"]  # "" would mean Arma Forge's own folder
    return s


def _clean(key, value):
    """The right type for each setting; paths may be pasted with quotes around them."""
    want = DEFAULTS[key]
    if isinstance(want, bool):
        return bool(value)
    if isinstance(want, list):
        if not isinstance(value, list):
            raise ValueError(f"{key} must be a list")
        return [x for x in (str(v or "").strip().strip('"').strip() for v in value) if x]
    if isinstance(value, (dict, list)):
        raise ValueError(f"{key} must be text")
    text = str(value if value is not None else "").strip()
    if key.endswith("_dir"):
        text = text.strip('"').strip()
        if text and not Path(text).is_absolute():
            raise ValueError(f"ต้องใส่ path เต็ม เช่น C:\\arma3 (ค่าที่ใส่: {text})")
    return text


def public():
    """Settings safe to send to the browser (never the password)."""
    s = get()
    s["has_steam_pass"] = bool(s.pop("steam_pass_enc"))
    s["branches"] = list(BRANCHES)
    s["platform"] = "windows" if osdep.IS_WIN else "linux"
    return s


def update(changes: dict):
    s = get()
    for key in DEFAULTS:
        if key == "steam_pass_enc":
            continue
        if key in changes:
            s[key] = _clean(key, changes[key])
    if "steam_pass" in changes:
        # empty string clears the stored password (use SteamCMD's cached login instead)
        s["steam_pass_enc"] = protect_secret(changes["steam_pass"] or "")
    if s.get("branch") not in BRANCHES:
        s["branch"] = "stable"
    save_json(SETTINGS_FILE, s)
    return public()
