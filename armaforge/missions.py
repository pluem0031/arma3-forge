"""Mission files (.pbo) in the server's MPMissions folder: list, upload, download."""
import os
import re
import shutil
import time
from pathlib import Path

from . import settings
from .util import DATA, log

MAX_UPLOAD = 500 * 1024 * 1024          # Cloudflare (free plan) itself stops requests over 100 MB
BACKUPS = DATA / "mission-backups"      # replaced files are kept here, never deleted
_NAME_RX = re.compile(r"[A-Za-z0-9 _\-.+%()\[\]'&,!~@#$=]+")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}


def mission_dir():
    arma = (settings.get().get("arma_dir") or "").strip()
    if not arma or not Path(arma).is_dir():
        raise RuntimeError("Arma 3 server folder is not set (Settings).")
    d = folder(arma)
    d.mkdir(exist_ok=True)
    return d


def folder(arma):
    """The mission folder in whatever upper/lower case it exists (matters on Linux)."""
    for d in Path(arma).iterdir():
        if d.name.lower() == "mpmissions" and d.is_dir():
            return d
    return Path(arma) / "mpmissions"


def check_name(name):
    name = (name or "").strip()
    if (not name.lower().endswith(".pbo") or len(name) > 150 or name.startswith(".")
            or ".." in name or not _NAME_RX.fullmatch(name)):
        raise ValueError("ชื่อไฟล์ไม่ถูกต้อง: ต้องเป็นไฟล์ .pbo เช่น MyMission.Altis.pbo "
                         "(ห้ามมี \\ / : * ? \" < > |)")
    if name.split(".")[0].strip().lower() in _RESERVED:
        raise ValueError("ชื่อไฟล์นี้ใช้ใน Windows ไม่ได้")
    return name


def looks_like_pbo(head):
    """First PBO header entry: a NUL-terminated file name + 20 bytes, or the 'Vers' header (\\0sreV)."""
    if head.startswith(b"\x00sreV"):
        return True
    end = head.find(b"\x00", 0, 512)
    if end <= 0 or len(head) < end + 21:
        return False
    return all(32 <= c < 127 for c in head[:end]) and not head.startswith((b"PK", b"MZ", b"Rar!", b"7z"))


def listing():
    d = mission_dir()
    out = []
    for f in d.iterdir():
        if f.is_file() and f.suffix.lower() == ".pbo":
            st = f.stat()
            out.append({"name": f.name, "size": st.st_size, "modified": int(st.st_mtime)})
    out.sort(key=lambda x: x["name"].lower())
    return {"dir": str(d), "max_upload": MAX_UPLOAD, "missions": out}


def find(name):
    """Path of an existing mission. The name is only compared with the files that are really in the
    folder, never joined into a path, so it can't point anywhere else."""
    for f in mission_dir().iterdir():
        if f.name == name and f.suffix.lower() == ".pbo" and f.is_file() and not f.is_symlink():
            return f
    raise FileNotFoundError("ไม่พบไฟล์มิชชั่นนี้ (อาจถูกลบหรือเปลี่ยนชื่อไปแล้ว)")


def save(name, stream, length, overwrite, who):
    name = check_name(name)
    if length <= 0:
        raise ValueError("ไฟล์ว่าง")
    if length > MAX_UPLOAD:
        raise ValueError(f"ไฟล์ใหญ่เกิน {MAX_UPLOAD // (1024 * 1024)} MB")
    d = mission_dir()
    dest = d / name
    if dest.exists() and not overwrite:
        raise FileExistsError(f"มีไฟล์ {name} อยู่แล้ว")
    tmp = d / f".upload-{os.getpid()}-{time.time_ns()}.part"
    try:
        remaining, first = length, True
        with open(tmp, "wb") as fh:
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("อัปโหลดไม่ครบ (การเชื่อมต่อขาด)")
                if first:
                    if not looks_like_pbo(chunk[:1024]):
                        raise ValueError("ไฟล์นี้ไม่ใช่ PBO ของ Arma (ถ้าเป็นโฟลเดอร์มิชชั่น ให้ export/pack เป็น .pbo ก่อน)")
                    first = False
                fh.write(chunk)
                remaining -= len(chunk)
        replaced = None
        if dest.exists():
            BACKUPS.mkdir(parents=True, exist_ok=True)
            replaced = BACKUPS / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
            shutil.copy2(dest, replaced)
        try:
            os.replace(tmp, dest)
        except PermissionError:
            raise RuntimeError(f"เขียนทับ {name} ไม่ได้ ไฟล์อาจถูกเซิร์ฟที่รันอยู่ใช้งาน ลองหยุดเซิร์ฟก่อน")
    finally:
        if tmp.exists():
            tmp.unlink()
    log(f"{who} uploaded mission {name} ({length / 1048576:.1f} MB)"
        + (f", previous version backed up to {replaced.name}" if replaced else ""))
    return {"name": name, "size": length, "replaced": bool(replaced)}
