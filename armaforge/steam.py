"""SteamCMD install, Arma 3 server install/update, Workshop downloads, Steam Web API."""
import http.client
import io
import json
import os
import subprocess
import tarfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from . import jobs, osdep, settings
from .util import log, unprotect_secret

ARMA_SERVER_APPID = "233780"
ARMA_GAME_APPID = "107410"  # Workshop content belongs to the game app
STEAMCMD_URL = osdep.STEAMCMD_URL
DETAILS_URL = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"


def steamcmd_exe():
    return Path(settings.get()["steamcmd_dir"]) / osdep.STEAMCMD_NAME


def _login_args(s, guard_code=""):
    user = (s.get("steam_user") or "").strip()
    if not user:
        raise RuntimeError("Set your Steam username in Settings first (Arma 3 server and Workshop need an account that owns Arma 3).")
    pw = unprotect_secret(s.get("steam_pass_enc", ""))
    args = ["+login", user]
    if pw:
        args.append(pw)
        if guard_code:
            args.append(guard_code.strip())
    return args, pw


def _require_steamcmd():
    if not steamcmd_exe().exists():
        raise RuntimeError("SteamCMD is not installed. Click 'Install SteamCMD' on the Steam Updater page.")


# ---------------------------------------------------------------- SteamCMD install
def install_steamcmd():
    target = Path(settings.get()["steamcmd_dir"])

    def work(job):
        target.mkdir(parents=True, exist_ok=True)
        job.emit(f"Downloading SteamCMD from {STEAMCMD_URL}")
        with urllib.request.urlopen(STEAMCMD_URL, timeout=60) as r:
            data = r.read()
        job.emit(f"Downloaded {len(data)//1024} KB, extracting to {target}")
        if osdep.IS_WIN:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                z.extractall(target)
        else:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
                t.extractall(target, filter="data")  # official Valve tarball; 'data' filter blocks path tricks
            for f in (target / "steamcmd.sh", target / "linux32" / "steamcmd"):
                if f.exists():
                    f.chmod(0o755)  # 'data' filter drops exec bits
        exe = target / osdep.STEAMCMD_NAME
        job.emit("Running SteamCMD once so it can update itself (this can take a few minutes)...")
        p = subprocess.Popen([str(exe), "+quit"], cwd=target,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             **osdep.popen_kwargs())
        for raw in p.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                job.emit(line)
        code = p.wait()
        # steamcmd returns 7 after a self-update; treat as success
        if code not in (0, 7):
            raise RuntimeError(f"steamcmd exited with code {code}")
        job.emit("SteamCMD is ready.")

    return jobs.run_python("Install SteamCMD", work)


# ---------------------------------------------------------------- Arma 3 server
def update_server(guard_code=""):
    s = settings.get()
    _require_steamcmd()
    arma = (s.get("arma_dir") or "").strip()
    if not arma:
        raise RuntimeError("Set the Arma 3 server install directory in Settings first.")
    Path(arma).mkdir(parents=True, exist_ok=True)
    login, pw = _login_args(s, guard_code)
    args = [str(steamcmd_exe()), "+force_install_dir", arma] + login + ["+app_update", ARMA_SERVER_APPID]
    branch = s.get("branch", "stable")
    if branch == "custom":
        beta, beta_pw = s.get("custom_beta", ""), s.get("custom_beta_password", "")
    else:
        beta, beta_pw = settings.BRANCHES[branch]["beta"], settings.BRANCHES[branch]["password"]
    if beta:
        args += ["-beta", beta]
        if beta_pw:
            args += ["-betapassword", beta_pw]
    if s.get("validate", True):
        args.append("validate")
    args.append("+quit")
    return jobs.run(f"Install/update Arma 3 server ({branch})", args,
                    cwd=str(steamcmd_exe().parent), mask=[pw], steam=True)


def steam_login_only(guard_code=""):
    """Log in once so SteamCMD caches credentials (handles Steam Guard)."""
    s = settings.get()
    _require_steamcmd()
    login, pw = _login_args(s, guard_code)
    return jobs.run("SteamCMD login test", [str(steamcmd_exe())] + login + ["+quit"],
                    cwd=str(steamcmd_exe().parent), mask=[pw], steam=True)


# ---------------------------------------------------------------- Workshop
def workshop_content_dir():
    staging = (settings.get().get("mod_staging_dir") or "").strip()
    if not staging:
        raise RuntimeError("Set the Mod Staging Directory in Settings first.")
    return Path(staging) / "steamapps" / "workshop" / "content" / ARMA_GAME_APPID


def download_workshop(ids, on_exit, guard_code=""):
    s = settings.get()
    _require_steamcmd()
    staging = (s.get("mod_staging_dir") or "").strip()
    if not staging:
        raise RuntimeError("Set the Mod Staging Directory in Settings first.")
    Path(staging).mkdir(parents=True, exist_ok=True)
    login, pw = _login_args(s, guard_code)
    args = [str(steamcmd_exe()), "+force_install_dir", staging] + login
    for i in ids:
        args += ["+workshop_download_item", ARMA_GAME_APPID, str(i), "validate"]
    args.append("+quit")
    job = jobs.run(f"Download {len(ids)} Workshop mod(s)", args,
                   cwd=str(steamcmd_exe().parent), mask=[pw], on_exit=on_exit, steam=True)
    from . import progress
    progress.track(job, [str(i) for i in ids], steamcmd_exe().parent / "logs")
    return job


def workshop_details(ids, strict=False):
    """Return {id: details} from the public Steam Web API (no key needed).
    Each request is tried 3 times. If Steam still can't be reached, strict=True raises RuntimeError
    (so "no answer" is never mistaken for "no updates"); otherwise those ids are left out."""
    ids = [str(i) for i in ids]
    out = {}
    for start in range(0, len(ids), 100):
        batch = ids[start:start + 100]
        form = {"itemcount": str(len(batch))}
        for n, i in enumerate(batch):
            form[f"publishedfileids[{n}]"] = i
        body = urllib.parse.urlencode(form).encode()
        data = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(DETAILS_URL, data=body), timeout=20) as r:
                    data = json.load(r)
                break
            except (OSError, ValueError, http.client.HTTPException) as e:
                log(f"Steam Web API error (try {attempt + 1}/3): {e}", "WARN")
                if attempt < 2:
                    time.sleep(2)
        if data is None:
            if strict:
                raise RuntimeError("ติดต่อ Steam ไม่ได้ จึงยังไม่รู้ว่ามีม็อดอัปเดตหรือไม่ ลองใหม่อีกครั้งภายหลัง")
            continue
        for d in data.get("response", {}).get("publishedfiledetails", []):
            out[str(d.get("publishedfileid"))] = d
    return out
