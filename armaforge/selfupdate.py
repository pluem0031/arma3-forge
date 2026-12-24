"""Update Arma Forge itself from its GitHub repository.

Safety rules:
- The source is fixed in code (REPO below). Nothing in the web UI or in data/ can point it elsewhere.
- Only the owner can check now or apply (enforced in server.py); admins only see the cached result.
- The update is pinned to the exact commit the owner saw: if main moved in between, it stops.
- Git install (a .git folder): only a fast-forward of origin = this repo, and only with no local
  edits to tracked files. Zip install: GitHub's archive of that commit, unpacked with every path
  checked, data/ and steamcmd/ never touched, every replaced file backed up first.
- Updates that change the launcher scripts (.bat/.ps1/.sh) are not applied from the web page,
  because Windows reads a running .bat file while it runs; those are done by hand.
- Nothing runs while a SteamCMD job or a mod auto-update is busy. Arma servers keep running:
  only Arma Forge restarts (exit code 3; run-service.bat / start.bat / systemd start it again).
"""
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from . import jobs, osdep
from .util import DATA, ROOT, load_json, log, save_json

REPO = "pluem0031/arma3-forge"
BRANCH = "main"
API = f"https://api.github.com/repos/{REPO}"
ZIP_URL = f"https://codeload.github.com/{REPO}/zip/{{sha}}"
ORIGIN_RX = re.compile(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                       + re.escape(REPO) + r"(?:\.git)?/?$", re.I)
SHA_RX = re.compile(r"^[0-9a-f]{40}$")
VERSION_FILE = DATA / "installed_version.json"
BACKUPS = DATA / "update-backups"
SKIP_TOP = {"data", "steamcmd", ".git", ".venv", "venv"}
LAUNCHER_EXT = (".bat", ".cmd", ".ps1", ".sh")
MAX_ZIP = 30 * 1024 * 1024
CHECK_EVERY = 12 * 3600
RESTART_CODE = 3

_lock = threading.Lock()
_state = {"checked": None, "error": None, "result": None, "applying": False}


# ---------------------------------------------------------------- helpers
def _get_json(url):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "ArmaForge-updater"})
    with urllib.request.urlopen(req, timeout=20) as r:  # https, certificate checked by default
        return json.load(r)


def _git(*args, check=True):
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=120,
                       creationflags=osdep.CREATE_NO_WINDOW)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]} ล้มเหลว: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def install_kind():
    return "git" if (ROOT / ".git").exists() else "zip"


def local_sha():
    if install_kind() == "git":
        try:
            sha = _git("rev-parse", "HEAD")
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return None
    else:
        sha = (load_json(VERSION_FILE, {}) or {}).get("sha", "")
    return sha if SHA_RX.match(sha or "") else None


def _first_line(msg):
    return (msg or "").strip().splitlines()[0][:200] if (msg or "").strip() else ""


# ---------------------------------------------------------------- check
def check():
    """Ask GitHub for the newest commit on main and what changed since ours. Network call."""
    try:
        head = _get_json(f"{API}/commits/{BRANCH}")
        remote = head.get("sha", "")
        if not SHA_RX.match(remote):
            raise RuntimeError("GitHub ตอบกลับมาแปลก (ไม่มีรหัสคอมมิต)")
        mine = local_sha()
        res = {"repo": REPO, "kind": install_kind(), "local": mine, "remote": remote,
               "remote_date": head.get("commit", {}).get("committer", {}).get("date"),
               "remote_message": _first_line(head.get("commit", {}).get("message")),
               "status": "unknown", "behind": None, "changes": [], "files": [], "launcher_changed": []}
        if mine == remote:
            res["status"] = "up_to_date"
        elif mine:
            cmp = _get_json(f"{API}/compare/{mine}...{remote}")
            # base...head = ours...theirs: "ahead" means GitHub has commits we don't
            res["status"] = {"ahead": "update", "identical": "up_to_date",
                             "behind": "local_newer", "diverged": "diverged"}.get(cmp.get("status"), "unknown")
            res["behind"] = cmp.get("ahead_by")
            res["changes"] = [_first_line(c.get("commit", {}).get("message")) for c in cmp.get("commits", [])][-20:]
            res["files"] = [f.get("filename", "") for f in cmp.get("files", [])]
        else:
            res["status"] = "update"  # version unknown (first update of a zip install)
        res["launcher_changed"] = [f for f in res["files"] if f.lower().endswith(LAUNCHER_EXT)]
        with _lock:
            _state.update(checked=time.time(), error=None, result=res)
        if res["status"] == "update":
            log(f"Arma Forge update available: {remote[:7]} ({res['remote_message']})")
        return status()
    except Exception as e:  # noqa: BLE001 - anything here must not end the background check
        with _lock:
            _state.update(checked=time.time(), error=f"เช็กอัปเดตไม่สำเร็จ: {e}")
        return status()


def status():
    with _lock:
        out = dict(_state)
    out["local"] = local_sha()
    out["kind"] = install_kind()
    out["repo"] = REPO
    return out


def start():
    """Background check twice a day (cached; the page only reads the cache)."""
    def loop():
        time.sleep(60)
        while True:
            check()
            time.sleep(CHECK_EVERY)
    threading.Thread(target=loop, daemon=True, name="selfupdate").start()


# ---------------------------------------------------------------- apply
def _busy():
    if jobs.steam_lock.locked() or any(j["status"] in ("starting", "running") for j in jobs.all_jobs()):
        return "มีงาน SteamCMD/งานเบื้องหลังรันอยู่ รอให้เสร็จก่อน"
    try:
        from . import autoupdate
        if autoupdate.public().get("pending"):
            return "มีงานอัปเดตม็อดอัตโนมัติค้างอยู่ รอให้เสร็จก่อน"
    except Exception:  # noqa: BLE001
        pass
    return None


def _safe_member(name):
    """Path inside the repo for a zip entry 'arma3-forge-<sha>/x/y', or None to skip it."""
    parts = name.replace("\\", "/").split("/")[1:]  # drop GitHub's top folder
    if not parts or not parts[-1]:
        return None
    if any(p in ("", ".", "..") or ":" in p for p in parts):
        raise RuntimeError(f"ไฟล์ในแพ็กเกจอัปเดตมีชื่ออันตราย: {name}")
    if parts[0].lower() in SKIP_TOP:
        return None
    return Path(*parts)


def _apply_git(sha):
    origin = _git("remote", "get-url", "origin")
    if not ORIGIN_RX.match(origin):
        raise RuntimeError(f"โฟลเดอร์นี้ไม่ได้ผูกกับ github.com/{REPO} (origin = {origin}) จึงไม่อัปเดตให้")
    if _git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("มีไฟล์ในโฟลเดอร์ Arma Forge ที่ถูกแก้ไว้และยังไม่ได้ commit จึงไม่อัปเดตทับให้")
    _git("fetch", "--quiet", "origin", BRANCH)
    fetched = _git("rev-parse", "FETCH_HEAD")
    if fetched != sha:
        raise RuntimeError("บน GitHub มีคอมมิตใหม่กว่าตอนที่เช็ก กดเช็กอีกครั้งก่อน")
    changed = _git("diff", "--name-only", "HEAD", sha).splitlines()
    launchers = [f for f in changed if f.lower().endswith(LAUNCHER_EXT)]
    if launchers:
        raise RuntimeError("อัปเดตนี้แก้ไฟล์ " + ", ".join(launchers)
                           + " ด้วย ต้องอัปเดตเอง: ปิด Arma Forge แล้วรัน git pull ในโฟลเดอร์นี้")
    _git("merge", "--ff-only", "--quiet", sha)
    return len(changed)


def _apply_zip(sha):
    req = urllib.request.Request(ZIP_URL.format(sha=sha), headers={"User-Agent": "ArmaForge-updater"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(MAX_ZIP + 1)
    if len(data) > MAX_ZIP:
        raise RuntimeError("ไฟล์อัปเดตใหญ่ผิดปกติ จึงหยุดไว้")
    new_files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        tops = {n.split("/")[0] for n in z.namelist()}
        if len(tops) != 1:
            raise RuntimeError("แพ็กเกจอัปเดตมีโครงสร้างไม่ถูกต้อง")
        for info in z.infolist():
            if info.is_dir():
                continue
            rel = _safe_member(info.filename)
            if rel is not None:
                new_files[rel] = z.read(info)
    if not (Path("armaforge") / "server.py") in new_files:
        raise RuntimeError("แพ็กเกจอัปเดตไม่มีไฟล์ของ Arma Forge")
    def same(rel, content):  # a line-ending difference (CRLF vs LF) alone is not a change
        f = ROOT / rel
        return f.is_file() and f.read_bytes().replace(b"\r\n", b"\n") == content.replace(b"\r\n", b"\n")
    changed = [rel for rel, content in new_files.items() if not same(rel, content)]
    launchers = [str(rel) for rel in changed if str(rel).lower().endswith(LAUNCHER_EXT)]
    if launchers:
        raise RuntimeError("อัปเดตนี้แก้ไฟล์ " + ", ".join(launchers)
                           + " ด้วย ต้องอัปเดตเอง: ปิด Arma Forge แล้วโหลดไฟล์ชุดใหม่จาก GitHub มาวางทับ (ยกเว้นโฟลเดอร์ data)")
    backup = BACKUPS / time.strftime("%Y%m%d-%H%M%S")
    for rel in changed:
        dest = (ROOT / rel).resolve()
        if ROOT.resolve() not in dest.parents:
            raise RuntimeError(f"ปลายทางอยู่นอกโฟลเดอร์ Arma Forge: {rel}")
        if dest.exists():
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, backup / rel)
    for rel in changed:
        dest = ROOT / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".update-tmp")
        tmp.write_bytes(new_files[rel])
        os.replace(tmp, dest)
    save_json(VERSION_FILE, {"sha": sha, "installed": int(time.time())})
    if changed:
        log(f"Self-update: {len(changed)} file(s) replaced, old copies in {backup}")
    return len(changed)


def apply(sha, who):
    """Owner only (checked by the caller). Returns {"restarting": True, ...}."""
    sha = str(sha or "").strip().lower()
    if not SHA_RX.match(sha):
        raise ValueError("รหัสเวอร์ชันไม่ถูกต้อง")
    with _lock:
        res = _state.get("result") or {}
        if _state["applying"]:
            raise RuntimeError("กำลังอัปเดตอยู่แล้ว")
        if res.get("remote") != sha or res.get("status") != "update":
            raise RuntimeError("เวอร์ชันนี้ไม่ตรงกับผลเช็กล่าสุด กดเช็กอัปเดตอีกครั้งก่อน")
        _state["applying"] = True
    try:
        why = _busy()
        if why:
            raise RuntimeError(why)
        log(f"Self-update to {sha[:7]} started by {who} ({install_kind()} install)")
        n = _apply_git(sha) if install_kind() == "git" else _apply_zip(sha)
    except Exception:
        with _lock:
            _state["applying"] = False
        raise
    log(f"Self-update to {sha[:7]} done ({n} file(s)). Restarting Arma Forge; Arma servers keep running.")
    threading.Timer(1.5, lambda: os._exit(RESTART_CODE)).start()  # after the HTTP answer went out
    return {"restarting": True, "sha": sha, "files": n}
