"""Write a file so a crash, a full disk or a reader at the wrong moment never sees half of it. Depends on nothing in mc but
platform.py: config.py and core.py both use it (core re-exports it as core.write_atomic / core.write_json_atomic)."""
import contextlib
import json
import os
import stat
import tempfile
import time
from pathlib import Path

from . import platform


def _replace(tmp, path):
    """os.replace. Windows refuses it (PermissionError) while a reader or the virus scanner has the target open, which passes in a moment."""
    for attempt in range(40):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if not platform.IS_WIN or attempt == 39:
                raise
            time.sleep(0.05)


def write_atomic(path, data, mode=None):
    """Write `data` (str or bytes): a temp file in the same folder, flushed to disk, then renamed over the target. An existing
    file keeps its permissions; a new one gets `mode` (default 0o644)."""
    path = Path(path)
    if mode is None:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            mode = 0o644
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            if platform.IS_WIN and not mode & 0o077:
                platform.make_private(tmp)        # Windows ignores the mode: restrict the access list before the secret goes in
            f.write(data if isinstance(data, bytes) else data.encode())
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        _replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_json_atomic(path, data, indent=2, mode=None):
    write_atomic(path, json.dumps(data, indent=indent) + "\n", mode)


def rotate(path, max_bytes=1_000_000, keep=3):
    """When `path` is over `max_bytes`, move it to path.1 (older ones to .2 ... .keep, the oldest is dropped). Never raises."""
    try:
        if os.stat(path).st_size <= max_bytes:
            return
    except OSError:
        return
    for n in range(keep, 1, -1):
        with contextlib.suppress(OSError):
            os.replace(f"{path}.{n - 1}", f"{path}.{n}")
    with contextlib.suppress(OSError):
        os.replace(path, f"{path}.1")


def append_log(path, text, max_bytes=1_000_000, keep=3):
    """Append `text` to a log file (making its folder), rotating it first when it is too big. A log must never be the reason
    something fails: this never raises, and returns whether the text was written."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        rotate(path, max_bytes, keep)
        with open(path, "a", encoding="utf-8", errors="replace") as f:
            f.write(text)
        return True
    except (OSError, ValueError):
        return False

