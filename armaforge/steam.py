"""SteamCMD install, Arma 3 server install/update, Workshop downloads, Steam Web API."""
import http.client
import io
import json
import re
import subprocess
import tarfile
import threading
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
    guard_code = str(guard_code or "").strip()
    if guard_code and not re.fullmatch(r"[A-Za-z0-9]{4,10}", guard_code):  # "+quit" etc. would be a command
        raise RuntimeError("รหัส Steam Guard ต้องเป็นตัวอักษรอังกฤษและตัวเลขเท่านั้น (ปกติ 5 ตัว)")
    pw = unprotect_secret(s.get("steam_pass_enc", ""))
    args = ["+login", user]
    if pw:
        args.append(pw)
        if guard_code:
            args.append(guard_code)
    return args, [pw, guard_code]  # second value: texts to hide in the console


def _require_steamcmd():
    if not steamcmd_exe().exists():
        raise RuntimeError("SteamCMD is not installed. Click 'Install SteamCMD' on the Steam Updater page.")


# SteamCMD keeps its output in a buffer when it runs without a window, so "Steam Guard code:" never
# reached the web console and the job looked frozen. Its own log file has the text right away.
GUARD_WAIT = 600
HINTS = (
    (re.compile(r"Steam Guard code:|Two-factor code:"), True,
     "⚠️ Steam รอรหัส Steam Guard: เปิดอีเมลหรือแอป Steam ของบัญชีนี้ ใส่รหัสในช่องด้านล่างแล้วกด ส่ง (ภายใน 10 นาที)"),
    (re.compile(r"confirm the login in the Steam Mobile app", re.I), True,
     "⚠️ Steam รอให้กดยืนยันการล็อกอินในแอป Steam บนมือถือ (ภายใน 10 นาที)"),
    (re.compile(r"Invalid Password", re.I), False,
     "❌ ล็อกอินไม่ผ่าน: ชื่อบัญชีหรือรหัสผ่าน Steam ผิด แก้ที่หน้า Steam Updater แล้วกด Test login"),
    (re.compile(r"Invalid Login Auth Code|Two-factor code mismatch|Invalid Steam Guard", re.I), False,
     "❌ รหัส Steam Guard ผิดหรือหมดอายุ ลองใหม่ด้วยรหัสล่าสุด"),
    (re.compile(r"Rate Limit Exceeded", re.I), False,
     "❌ ล็อกอินผิดบ่อยเกินไป Steam พักการล็อกอินไว้ชั่วคราว รอสักพัก (ราว 30 นาที) แล้วลองใหม่"),
)


def _steam_job(title, args, on_exit=None, **kw):
    watch = _Watch(steamcmd_exe().parent / "logs" / "console_log.txt")

    def finish(job):
        watch.read(job)  # the last lines (e.g. "Invalid Password") come just before SteamCMD ends
        job.waiting = ""
        if on_exit:
            on_exit(job)

    job = jobs.run(title, args, cwd=str(steamcmd_exe().parent), steam=True, on_exit=finish, **kw)
    threading.Thread(target=watch.loop, args=(job,), daemon=True).start()
    return job


class _Watch:
    """Follows SteamCMD's log file while a job runs and explains in the web console what it wants."""

    def __init__(self, path):
        self.path = path
        self.pos = path.stat().st_size if path.is_file() else 0
        self.tail, self.since = "", None
        self.lock = threading.Lock()

    def read(self, job):
        with self.lock:
            try:
                if self.path.stat().st_size < self.pos:
                    self.pos = 0  # SteamCMD started a new log file
                with open(self.path, "rb") as f:
                    f.seek(self.pos)
                    data = f.read()
            except OSError:
                return
            if not data:
                return
            self.pos += len(data)
            self.tail = self.tail[-200:] + data.decode("utf-8", "replace")
            last = max(((m.end(), wait, text) for rx, wait, text in HINTS for m in rx.finditer(self.tail)), default=None)
            if last:
                job.emit(last[2])
                job.waiting = last[2] if last[1] else ""
                self.since = time.time()
                self.tail = self.tail[last[0]:]
            elif job.waiting and "OK" in self.tail:
                job.waiting = ""

    def loop(self, job):
        while job.status in ("starting", "running") and job.exit_code is None:
            self.read(job)
            if job.waiting and self.since and time.time() - self.since > GUARD_WAIT:
                job.emit("!! ไม่มีการยืนยัน Steam Guard ภายในเวลาที่กำหนด หยุดงานนี้เพื่อไม่ให้งานอื่นค้าง")
                job.kill()
                return
            time.sleep(1)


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

    return jobs.run_python("Install SteamCMD", work, steam=True)


# ---------------------------------------------------------------- Arma 3 server
def update_server(guard_code=""):
    s = settings.get()
    _require_steamcmd()
    arma = (s.get("arma_dir") or "").strip()
    if not arma:
        raise RuntimeError("Set the Arma 3 server install directory in Settings first.")
    Path(arma).mkdir(parents=True, exist_ok=True)
    login, secret = _login_args(s, guard_code)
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
    job = _steam_job(f"Install/update Arma 3 server ({branch})", args, mask=[*secret, beta_pw])
    job.updates_server = True
    return job


def steam_login_only(guard_code=""):
    """Log in once so SteamCMD caches credentials (handles Steam Guard)."""
    s = settings.get()
    _require_steamcmd()
    login, secret = _login_args(s, guard_code)
    return _steam_job("SteamCMD login test", [str(steamcmd_exe())] + login + ["+quit"], mask=secret)


# ---------------------------------------------------------------- Workshop
def workshop_content_dir():
    staging = (settings.get().get("mod_staging_dir") or "").strip()
    if not staging:
        raise RuntimeError("Set the Mod Staging Directory in Settings first.")
    return Path(staging) / "steamapps" / "workshop" / "content" / ARMA_GAME_APPID


def access_denied(job):
    """Did Steam refuse this job the files? SteamCMD itself only prints "No Connection" then; the real
    reason is in its content log: the account that is logged in does not own Arma 3."""
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(job.started))
    try:
        with open(steamcmd_exe().parent / "logs" / "content_log.txt", "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    return any("Access Denied" in ln and ln[1:20] >= since for ln in lines)


def check_ready(guard_code=""):
    """Raise RuntimeError when a Workshop download could not start now (asked before deleting old files)."""
    _require_steamcmd()
    workshop_content_dir()
    _login_args(settings.get(), guard_code)
    if jobs.steam_lock.locked():
        raise RuntimeError(jobs.BUSY)


def download_workshop(ids, on_exit, guard_code=""):
    s = settings.get()
    _require_steamcmd()
    staging = (s.get("mod_staging_dir") or "").strip()
    if not staging:
        raise RuntimeError("Set the Mod Staging Directory in Settings first.")
    Path(staging).mkdir(parents=True, exist_ok=True)
    login, secret = _login_args(s, guard_code)
    args = [str(steamcmd_exe()), "+force_install_dir", staging] + login
    for i in ids:
        args += ["+workshop_download_item", ARMA_GAME_APPID, str(i), "validate"]
    args.append("+quit")
    job = _steam_job(f"Download {len(ids)} Workshop mod(s)", args, mask=secret, on_exit=on_exit)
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
