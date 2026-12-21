"""Per-mod progress for a running Workshop download job.

SteamCMD prints no progress for workshop_download_item, so we combine:
  * logs/console_log.txt  - "Downloading item X ..." / "Success. Downloaded item X" / "ERROR! Download item X failed"
  * logs/content_log.txt  - "update started : download 0/N, ..., stage 0/M"  (M = bytes to write for the item)
  * steamcmd.exe write-byte counters (GetProcessIoCounters) since the item started  -> percent of M
The percent is an estimate and is capped at 99 until SteamCMD reports success.
"""
import re
import threading
import time
from pathlib import Path

from . import jobs, osdep

_TS = r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s*"
RX_START = re.compile(_TS + r"Downloading item (\d+)")
RX_OK = re.compile(_TS + r"Success\. Downloaded item (\d+)")
RX_FAIL = re.compile(_TS + r"ERROR! Download item (\d+) failed(.*)")
RX_STAGE = re.compile(_TS + r"AppID 107410 update started : download \d+/(\d+).*stage \d+/(\d+)")


def _steamcmd_written():
    """Total bytes written by running SteamCMD processes (only one Steam job runs at a time)."""
    return osdep.steamcmd_bytes_written()


def _tail(path, since_ts, max_bytes=512 * 1024):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - max_bytes))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [ln for ln in lines if ln[1:20] >= since_ts]


def track(job, ids, logs_dir):
    """Attach job.progress = {id: {...}} and keep it updated until the job ends."""
    job.mod_ids = list(ids)
    job.progress = {i: {"state": "queued", "percent": 0, "total": 0} for i in ids}
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(job.started - 2))
    console, content = Path(logs_dir) / "console_log.txt", Path(logs_dir) / "content_log.txt"

    def loop():
        current, base = None, None
        while True:
            running = job.status in ("starting", "running")
            for ln in _tail(console, since):
                m = RX_START.match(ln)
                if m and m.group(2) in job.progress:
                    p = job.progress[m.group(2)]
                    if p["state"] == "queued":
                        p.update(state="downloading", started=m.group(1))
                    continue
                m = RX_OK.match(ln) or RX_FAIL.match(ln)
                if m and m.group(2) in job.progress:
                    ok = ln.find("Success") >= 0
                    job.progress[m.group(2)].update(state="downloaded" if ok else "failed", percent=100 if ok else 0,
                                                    error="" if ok else m.group(3).strip(" ().") or "failed")
            active = [i for i, p in job.progress.items() if p["state"] == "downloading"]
            if active:
                i = active[-1]
                p = job.progress[i]
                if not p["total"]:
                    stages = [m for m in map(RX_STAGE.match, _tail(content, p["started"])) if m]
                    if stages:
                        p["total"] = int(stages[-1].group(3)) or int(stages[-1].group(2))
                written = _steamcmd_written()
                if i != current:
                    current, base = i, written
                elif written is not None and base is not None and p["total"]:
                    if written < base:  # steamcmd process restarted
                        base = written
                    p["percent"] = min(99, int((written - base) * 100 / p["total"]))
            if not running:
                for p in job.progress.values():
                    if p["state"] in ("queued", "downloading"):
                        p["state"] = "failed" if p["state"] == "downloading" or job.status == "failed" else "skipped"
                return
            time.sleep(1)

    threading.Thread(target=loop, daemon=True).start()


def current():
    """Progress of the newest Workshop download job (running, or finished in the last 2 minutes)."""
    cand = [j for j in list(jobs._jobs.values()) if getattr(j, "progress", None) is not None]
    if not cand:
        return None
    j = max(cand, key=lambda x: x.started)
    if j.status not in ("starting", "running") and (j.ended or 0) < time.time() - 120:
        return None
    return {"job": j.id, "title": j.title, "status": j.status, "items": j.progress}
