"""Everything that differs between Windows and Linux, in one place.

Windows behaviour is unchanged from the original Windows-only code; Linux gets the equivalent.
"""
import os
import signal
import subprocess
import time
from pathlib import Path

IS_WIN = os.name == "nt"

CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

# SteamCMD
STEAMCMD_NAME = "steamcmd.exe" if IS_WIN else "steamcmd.sh"
STEAMCMD_URL = ("https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip" if IS_WIN else
                "https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz")

# Arma 3 dedicated server binary names (profiles saved on Windows store the .exe name)
DEFAULT_SERVER_EXE = "arma3server_x64.exe" if IS_WIN else "arma3server_x64"
LINUX_SERVER_FALLBACKS = ("arma3server_x64", "arma3server")

SETUP_PASSWORD_HINT = "setup-password.bat" if IS_WIN else "./setup-password.sh"
START_HINT = "start.bat" if IS_WIN else "./start.sh"


def popen_kwargs():
    """Hide the console window on Windows; own process group on Linux so kill_tree() gets children."""
    return {"creationflags": CREATE_NO_WINDOW} if IS_WIN else {"start_new_session": True}


def server_exe(arma_dir, name):
    """Path of the server binary. On Linux a Windows name (…_x64.exe) maps to the Linux binary."""
    arma = Path(arma_dir)
    name = name or DEFAULT_SERVER_EXE
    if IS_WIN:
        return arma / name
    cands = [name[:-4] if name.lower().endswith(".exe") else name]
    cands += [c for c in LINUX_SERVER_FALLBACKS if c not in cands]
    for c in cands:
        if (arma / c).is_file():
            return arma / c
    return arma / cands[0]


def kill_tree(pid, timeout=10):
    """Force-stop a process and its children."""
    if not pid:
        return
    if IS_WIN:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)
        return
    pid = int(pid)
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        return
    # only signal the whole group if we started it as its own session (pgid == pid)
    send = (lambda sig: os.killpg(pgid, sig)) if pgid == pid else (lambda sig: os.kill(pid, sig))
    try:
        send(signal.SIGTERM)
    except ProcessLookupError:
        return
    end = time.time() + timeout
    while time.time() < end:
        if not pid_alive(pid):
            return
        time.sleep(0.25)
    try:
        send(signal.SIGKILL)
    except ProcessLookupError:
        pass
    pid_alive(pid)  # reap


def pid_alive(pid):
    if not pid:
        return False
    if not IS_WIN:
        pid = int(pid)
        try:  # reap our own exited child, otherwise it lingers as a zombie and looks alive
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return False
        except ChildProcessError:
            pass
        except OSError:
            pass
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        try:  # a zombie that isn't ours
            with open(f"/proc/{pid}/stat", "rb") as f:
                return f.read().rsplit(b")", 1)[1].split()[0] != b"Z"
        except (OSError, IndexError):
            return True
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        if not k.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def process_info(pid):
    """(program file name in lower case, start time or None) of a process, or None when it is gone."""
    if not pid_alive(pid):
        return None
    if not IS_WIN:
        try:
            with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
                return os.path.basename(f.read().split(b"\0")[0].decode("utf-8", "replace")).lower(), None
        except OSError:
            return None
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return None
    try:
        buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return None
        t = [wintypes.FILETIME() for _ in range(4)]
        started = None
        if k.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
            started = ((t[0].dwHighDateTime << 32) + t[0].dwLowDateTime) / 1e7 - 11644473600
        return os.path.basename(buf.value).lower(), started
    finally:
        k.CloseHandle(h)


def is_arma_server(pid, started=None):
    """True only if this PID is an Arma server from that launch. Windows hands out old PIDs again, so
    after a reboot a saved PID may belong to any other program, which must never be shown or stopped."""
    info = process_info(pid)
    if not info or not info[0].startswith("arma3server"):
        return False
    return not started or info[1] is None or started - 900 <= info[1] <= started + 60


# ---------------------------------------------------------------- mod folder links
def is_dir_link(p):
    return os.path.isjunction(p) or Path(p).is_symlink()


def make_dir_link(link, target):
    """Windows: directory junction (no admin needed). Linux: directory symlink."""
    if IS_WIN:
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                           capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if r.returncode != 0:
            raise OSError(r.stdout or r.stderr)
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


def remove_dir_link(link):
    """Remove only the link, never the files it points to."""
    if IS_WIN:
        os.rmdir(link)  # junctions and directory symlinks
    else:
        os.unlink(link)


def same_path(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


# ---------------------------------------------------------------- per-process write counters
def _win_written(image):
    import ctypes
    from ctypes import wintypes

    class _IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, creationflags=CREATE_NO_WINDOW).stdout
    except OSError:
        return None
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    total = 0
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) < 2 or not parts[1].isdigit():
            continue
        h = k32.OpenProcess(0x1000, False, int(parts[1]))
        if not h:
            continue
        io = _IO()
        if k32.GetProcessIoCounters(h, ctypes.byref(io)):
            total += io.wb
        k32.CloseHandle(h)
    return total


def _linux_written(comm):
    total, found = 0, False
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            if (d / "comm").read_text().strip() != comm:
                continue
            for line in (d / "io").read_text().splitlines():
                if line.startswith("write_bytes:"):
                    total += int(line.split()[1])
                    found = True
        except (OSError, ValueError):
            continue
    return total if found else (0 if Path("/proc").is_dir() else None)


def steamcmd_bytes_written():
    """Total bytes written by running SteamCMD processes (for the download progress estimate)."""
    return _win_written("steamcmd.exe") if IS_WIN else _linux_written("steamcmd")
