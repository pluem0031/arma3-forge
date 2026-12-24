"""Shared helpers: paths, JSON storage, logging, Windows DPAPI secret storage."""
import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATIC = ROOT / "static"
DATA.mkdir(exist_ok=True)

_io_lock = threading.RLock()


def load_json(path, default):
    path = Path(path)
    with _io_lock:
        if not path.exists():
            return default() if callable(default) else default
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)


def save_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _io_lock:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
        if os.name != "nt":
            os.chmod(tmp, 0o600)  # data/ holds sessions, hashes and encrypted secrets
        os.replace(tmp, path)


def safe_name(text, fallback="mod"):
    s = re.sub(r"[^A-Za-z0-9_\-]+", "_", text or "").strip("_")
    return s[:60] or fallback


# ---------------------------------------------------------------- app log
_log = deque(maxlen=2000)
_log_seq = 0
_log_lock = threading.Lock()
_file_lock = threading.Lock()
LOG_MAX = 10 * 1024 * 1024


def log(msg, level="INFO"):
    global _log_seq
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {level}: {msg}"
    with _log_lock:
        _log_seq += 1
        _log.append((_log_seq, line))
    print(line, flush=True)
    path = DATA / "arma-forge.log"
    with _file_lock:
        try:
            if path.exists() and path.stat().st_size > LOG_MAX:
                os.replace(path, path.with_name("arma-forge.log.1"))  # keep one older file
        except OSError:
            pass
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def log_since(seq):
    with _log_lock:
        return [{"seq": s, "text": t} for s, t in _log if s > seq]


# ---------------------------------------------------------------- DPAPI
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("DPAPI is Windows-only")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


# ---------------------------------------------------------------- Linux: local key file
# No DPAPI on Linux. Secrets are encrypted with a random key in data/secret.key (mode 600):
# HMAC-SHA256 keystream (CTR style) + HMAC-SHA256 tag (encrypt-then-MAC), stdlib only.
# Protects copies of settings/scoreboard JSON that leak without the key file; anyone who can read
# data/secret.key as this user can still decrypt.
KEY_FILE = DATA / "secret.key"


def _local_key():
    with _io_lock:
        if not KEY_FILE.exists():
            fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(os.urandom(32))
        return KEY_FILE.read_bytes()


def _keystream(key, nonce, n):
    out = bytearray()
    i = 0
    while len(out) < n:
        out += hmac.new(key, b"enc" + nonce + i.to_bytes(8, "big"), hashlib.sha256).digest()
        i += 1
    return bytes(out[:n])


def _local_encrypt(data: bytes) -> bytes:
    key, nonce = _local_key(), os.urandom(16)
    ct = bytes(a ^ b for a, b in zip(data, _keystream(key, nonce, len(data))))
    tag = hmac.new(key, b"mac" + nonce + ct, hashlib.sha256).digest()
    return nonce + tag + ct


def _local_decrypt(raw: bytes) -> bytes:
    key = _local_key()
    nonce, tag, ct = raw[:16], raw[16:48], raw[48:]
    if not hmac.compare_digest(tag, hmac.new(key, b"mac" + nonce + ct, hashlib.sha256).digest()):
        raise OSError("secret could not be decrypted (data/secret.key changed?)")
    return bytes(a ^ b for a, b in zip(ct, _keystream(key, nonce, len(ct))))


def protect_secret(text: str) -> str:
    """Windows: DPAPI (only this Windows user on this PC can decrypt). Linux: data/secret.key."""
    if not text:
        return ""
    if os.name != "nt":
        return "key:" + base64.b64encode(_local_encrypt(text.encode("utf-8"))).decode()
    return "dpapi:" + base64.b64encode(_dpapi(text.encode("utf-8"), True)).decode()


def unprotect_secret(stored: str) -> str:
    if not stored:
        return ""
    kind, _, payload = stored.partition(":")
    raw = base64.b64decode(payload)
    if kind == "dpapi":
        if os.name != "nt":
            raise OSError("this secret was saved with Windows DPAPI; enter it again on this machine")
        return _dpapi(raw, False).decode("utf-8")
    if kind == "key":
        return _local_decrypt(raw).decode("utf-8")
    return raw.decode("utf-8")  # legacy "b64:"


# ---------------------------------------------------------------- process helpers
def pid_alive(pid):
    from .osdep import pid_alive as _alive
    return _alive(pid)


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total
