"""Append-only event log: what happened to which server, and when (starts, stops, backups, crashes, joins, alerts).

Shown on the dashboard's Overview tab and by `mc events`. One JSON object per line in `.mc-events.jsonl`; the file is
trimmed to the newest KEEP lines once it passes MAX_BYTES. Writing never raises: a full disk must not break a start/stop.

Some events also have a `type` (TYPES) and an `id` that stays the same: what went wrong and what went right again, for other
programs (`mc api events`). Their text holds no password, address or command to type.
"""
import json
import os
import time
import uuid

from . import core
from .atomic import write_atomic
from .redact import redact

MAX_BYTES = 1_000_000
KEEP = 1500
KINDS = ("start", "stop", "restart", "kill", "backup", "crash", "join", "leave", "alert", "vpn", "info", "agent_change")


TYPES = ("started", "start_failed", "crash", "backup_ok", "backup_failed", "backup_check_failed")
REPEAT_QUIET = 600          # a failed start that says the same thing again, with no success in between, is written once in this time
HINTS = ("mc -s ", "mc mods ", "mc set ", "mc stop", "mc backup ")


def path():
    return core.ROOT / ".mc-events.jsonl"


def plain(text):
    """Text for a typed event: nothing secret, and without the sentences that tell somebody what to type."""
    text = redact(str(text))
    found = [i for i in (text.find(h) for h in HINTS) if i >= 0]
    if found:
        head = text[:min(found)]
        end = max(head.rfind(mark) for mark in ".!?)")
        text = head[:end + 1] if end >= 0 else head.rstrip(" (:|")
    return text.strip()[:500]


def add(server, kind, text, when=None, type=None, id=None):
    entry = {"ts": when or time.time(), "server": server, "kind": kind, "text": str(text)}
    if type:
        entry.update(type=type, id=id or uuid.uuid4().hex, text=plain(text))
    line = json.dumps(entry) + "\n"
    try:
        p = path()
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(line)
        if p.stat().st_size > MAX_BYTES:
            _trim(p)
    except OSError:
        pass


def _trim(p):
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-KEEP:]
        write_atomic(p, "\n".join(lines) + "\n")
    except OSError:
        pass


def run_id(server, started):
    """The id shared by what is said about one run of a world (None when nobody knows when it started)."""
    return f"{server}-{int(started * 1000)}" if started else None


def has(id):
    try:
        return f'"id": "{id}"' in path().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _just_said(server, type, text):
    """True when this failed start was written a moment ago and the world has not come up since."""
    for e in reversed(recent(100, server=server)):
        if e.get("type") == "started":
            return False
        if e.get("type") == type and e.get("text") == plain(text):
            return time.time() - e.get("ts", 0) < REPEAT_QUIET
    return False


def note(server, kind, text, type, id=None):
    """A typed event, written once: never twice under one id, also when two programs see the same thing at the same moment, and
    (without an id) not the same failed start over and over. Never raises."""
    try:
        with core.file_lock(core.ROOT / ".mc-events.lock", "writing the event log", wait=5):
            if (has(id) if id else type == "start_failed" and _just_said(server, type, text)):
                return False
            add(server, kind, text, type=type, id=id)
            return True
    except (OSError, core.Fail):
        return False


def recent(n=20, server=None, kinds=None):
    """The newest `n` events (oldest first), optionally for one server and/or some kinds."""
    try:
        raw = path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(raw):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if (server is None or e.get("server") in (server, None)) and (not kinds or e.get("kind") in kinds):
            out.append(e)
            if len(out) >= n:
                break
    return out[::-1]
