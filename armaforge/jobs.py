"""Background jobs (SteamCMD runs etc.) with captured console output and stdin input."""
import subprocess
import threading
import time
import uuid
from collections import deque

from . import osdep
from .util import log

_jobs = {}
_jobs_lock = threading.Lock()
steam_lock = threading.Lock()  # SteamCMD must not run twice at once

CREATE_NO_WINDOW = osdep.CREATE_NO_WINDOW


class Job:
    def __init__(self, title, args, cwd=None, mask=(), on_exit=None, holds_steam_lock=False):
        self.id = uuid.uuid4().hex[:10]
        self.title = title
        self.args = args
        self.cwd = cwd
        self.mask = [m for m in mask if m]
        self.on_exit = on_exit
        self.holds_steam_lock = holds_steam_lock
        self.lines = deque(maxlen=5000)
        self.seq = 0
        self.lock = threading.Lock()
        self.status = "starting"
        self.exit_code = None
        self.started = time.time()
        self.ended = None
        self.proc = None
        self.waiting = ""  # what SteamCMD is waiting for the user to do, shown in the web console
        self.updates_server = False
        self.failed = False  # set by on_exit: SteamCMD ends with code 0 even when a mod was not downloaded

    # ------------------------------------------------------------------
    def _masked(self, text):
        for m in self.mask:
            text = text.replace(m, "********")
        return text

    def emit(self, text):
        with self.lock:
            self.seq += 1
            self.lines.append((self.seq, self._masked(text)))

    def start(self):
        shown = " ".join(self.args)
        self.emit("> " + shown)
        try:
            self.proc = subprocess.Popen(
                self.args,
                cwd=self.cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                **osdep.popen_kwargs(),
            )
        except (OSError, ValueError) as e:  # ValueError: e.g. a NUL character in an argument
            self.emit(f"!! Could not start: {e}")
            self._finish(-1)
            return self
        self.status = "running"
        threading.Thread(target=self._reader, daemon=True).start()
        return self

    def _reader(self):
        pending = ""
        out = self.proc.stdout
        while True:
            chunk = out.read(4096)
            if not chunk:
                break
            pending += chunk.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
            parts = pending.split("\n")
            pending = parts.pop()
            for p in parts:
                if p.strip():
                    self.emit(p)
            # interactive prompts (e.g. "Steam Guard code:") have no trailing newline
            if pending.rstrip().endswith(":"):
                self.emit(pending)
                pending = ""
        if pending.strip():
            self.emit(pending)
        self._finish(self.proc.wait())

    def _finish(self, code):
        self.exit_code = code
        self.emit(f"== finished with exit code {code}")
        log(f"Job '{self.title}' finished with exit code {code}")
        try:
            if self.on_exit:
                self.on_exit(self)
        except Exception as e:  # noqa: BLE001
            self.emit(f"!! post-processing error: {e}")
            log(f"Job '{self.title}' post-processing error: {e}", "ERROR")
        finally:
            if self.holds_steam_lock and steam_lock.locked():
                steam_lock.release()
            # last: the page stops reading once this says done, and must not miss the lines above
            self.ended = time.time()
            self.status = "done" if code == 0 and not self.failed else "failed"

    def send_input(self, text):
        if self.proc and self.proc.stdin and self.proc.poll() is None:
            text = " ".join(str(text).split("\n")).replace("\r", "").strip()  # one line only
            try:
                self.proc.stdin.write((text + "\n").encode())
                self.proc.stdin.flush()
            except OSError:  # it ended just now
                return False
            self.waiting = ""
            self.emit("> (input sent)")
            return True
        return False

    def kill(self):
        if self.proc and self.proc.poll() is None:
            osdep.kill_tree(self.proc.pid)
            self.emit("!! killed by user")
            return True
        return False

    def info(self, since=0):
        with self.lock:
            lines = [{"seq": s, "text": t} for s, t in self.lines if s > since]
        return {
            "id": self.id, "title": self.title, "status": self.status,
            "waiting": self.waiting if self.status == "running" else "",
            "exit_code": self.exit_code, "started": self.started, "ended": self.ended,
            "lines": lines,
        }


BUSY = "SteamCMD is already running another job. Wait for it to finish."


def run(title, args, cwd=None, mask=(), on_exit=None, steam=False):
    if steam and not steam_lock.acquire(blocking=False):
        raise RuntimeError(BUSY)
    job = Job(title, args, cwd=cwd, mask=mask, on_exit=on_exit, holds_steam_lock=steam)
    with _jobs_lock:
        _jobs[job.id] = job
        # keep only the 30 most recent jobs
        if len(_jobs) > 30:
            for old in sorted(_jobs.values(), key=lambda j: j.started)[:-30]:
                if old.status not in ("starting", "running"):
                    _jobs.pop(old.id, None)
    log(f"Job started: {title}")
    return job.start()


def run_python(title, fn, steam=False):
    """Run a Python callable as a job; fn receives the job and calls job.emit()."""
    if steam and not steam_lock.acquire(blocking=False):
        raise RuntimeError(BUSY)
    job = Job(title, [title], holds_steam_lock=steam)
    with _jobs_lock:
        _jobs[job.id] = job

    def worker():
        job.status = "running"
        code = 0
        try:
            fn(job)
        except Exception as e:  # noqa: BLE001
            job.emit(f"!! {e}")
            code = 1
        job._finish(code)

    threading.Thread(target=worker, daemon=True).start()
    log(f"Job started: {title}")
    return job


def server_update_running():
    """True while SteamCMD is changing the Arma 3 server files."""
    return any(j.updates_server and j.status in ("starting", "running") for j in list(_jobs.values()))


def get(job_id):
    return _jobs.get(job_id)


def all_jobs():
    with _jobs_lock:
        return sorted((j.info(10**12) for j in _jobs.values()), key=lambda j: -j["started"])
