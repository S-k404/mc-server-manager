"""World pre-generation (`mc pregen`): make the land around spawn ahead of time with Chunky, so walking into new terrain isn't slow.

Making new terrain (noise, structures, lighting) is the slowest thing a server does, and it is what a player waiting for chunks feels.
Chunky makes it in advance, on the server's own CPU, so it is best run while nobody plays. This module installs Chunky
(`mods.add`, hash-checked) and drives it through the console; it never touches the world files itself.

The command names (`chunky spawn|radius|start|progress|pause|continue|cancel|confirm`) and the words Chunky answers with are written
from memory and not checked against a real Chunky yet: a reply that says "unknown command" stops `start` before anything is recorded,
and the "no task" test is deliberately loose. A task does not carry on after the server restarts (Chunky's default), so the marker
`.mc/pregen.json` only counts for the run of the server that started it, and for a day: it lets `idle.py` leave a working server alone.
"""
import json
import math
import re
import time

from . import events, game, mods, tune
from .atomic import write_json_atomic
from .core import Fail, info, ok, require_disk

DEFAULT_RADIUS = 2000           # blocks from spawn in every direction
MIN_RADIUS, MAX_RADIUS = 100, 30000
BYTES_PER_CHUNK = 15 * 1024     # a saved chunk is about this big on average
MARGIN = 1.5                    # free space wanted beyond the estimate
MAX_AGE = 24 * 3600             # a marker older than this is stale, whatever else it says

UNKNOWN = re.compile(r"unknown (?:or incomplete )?command|incorrect argument", re.I)       # the server has no `chunky` (not restarted since it was installed)
NO_TASK = re.compile(r"\bno\b[^.\n]*\btasks?\b", re.I)                                   # "No tasks running." and the like


def marker_path(s):
    return s.state_dir / "pregen.json"


def marker(s):
    """The saved marker as a dict, or None when there is none (or it is unreadable)."""
    try:
        data = json.loads(marker_path(s).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _remember(s, radius, now=None):
    s.state_dir.mkdir(exist_ok=True)
    write_json_atomic(marker_path(s), {"run": s.started_at(), "radius": radius, "since": now or time.time()})


def _forget(s):
    marker_path(s).unlink(missing_ok=True)


def running(s, now=None):
    """True while a pre-generation that this run of the server started is believed to be going: the marker is there, it was written
    for this very run of the server (a restart ends the task) and it is under a day old."""
    m = marker(s)
    if not m:
        return False
    run, since = m.get("run"), m.get("since")
    if run is None or run != s.started_at() or isinstance(since, bool) or not isinstance(since, (int, float)):
        return False
    return 0 <= (now or time.time()) - since < MAX_AGE


def installed(s):
    return "chunky" in tune.have(s)


def estimate(radius):
    """(chunks, bytes) a pre-generation of `radius` blocks around spawn comes to: a square of side 2*radius blocks."""
    chunks = math.ceil((2 * radius / 16) ** 2)
    return chunks, chunks * BYTES_PER_CHUNK


def _size(nbytes):
    gb = nbytes / 2**30
    return f"{gb:.1f} GB" if gb >= 1 else f"{max(1, round(nbytes / 2**20))} MB"


def ensure(s):
    """Make sure Chunky is installed. True when it already was (a running server has it loaded); False when it was installed just
    now, so the server has to be started or restarted before it can be used."""
    if not s.loader_info.content:
        raise Fail("Vanilla can't load mods, so it can't run Chunky. Create a Fabric server to pre-generate: mc create <name> --loader fabric")
    if installed(s):
        return True
    mods.add(s, ["chunky"])
    if not installed(s):
        raise Fail("Chunky did not install (see above). Look for it yourself: mc mods search chunky")
    return False


def _say(reply):
    """A console reply as plain lines; (no reply) when it is empty."""
    return (reply or "").strip() or "(no reply)"


def _command(s, command):
    """Send one Chunky command. Not repeated if it times out (`Server.run` refuses): it may already have been obeyed."""
    reply = s.run(command)
    if UNKNOWN.search(reply or ""):
        raise Fail(f"'{s.name}' does not know the command '{command}'. If Chunky was installed after the server started, "
                   f"restart it first: mc -s {s.name} restart")
    return reply


def start(s, radius=DEFAULT_RADIUS):
    """Pre-generate `radius` blocks around the world spawn. Returns Chunky's reply to `chunky start`."""
    s.require_up()
    radius = game.number(radius, "Radius", MIN_RADIUS, MAX_RADIUS, integer=True)
    if running(s) and not NO_TASK.search(s.run("chunky progress") or ""):
        raise Fail(f"A pre-generation is already running on '{s.name}'. See it: mc -s {s.name} pregen status "
                   f"(stop it: mc -s {s.name} pregen cancel)")
    chunks, nbytes = estimate(radius)
    info(f"A radius of {radius} blocks is about {chunks:,} chunks, roughly {_size(nbytes)} of new world files.")
    require_disk(s.dir, nbytes * MARGIN / 2**30, "pre-generate the world")
    _command(s, "chunky spawn")                            # centre on the world spawn
    _command(s, f"chunky radius {radius}")
    reply = _command(s, "chunky start")
    _remember(s, radius)
    events.add(s.name, "info", f"pre-generation started: {radius} blocks around spawn")
    ok(f"'{s.name}': pre-generating {radius} blocks around spawn.")
    return _say(reply)


def status(s):
    """Chunky's own progress line(s). A reply that says no task is running also clears the marker."""
    s.require_up()
    reply = s.run("chunky progress")
    if UNKNOWN.search(reply or ""):
        raise Fail(f"'{s.name}' does not know Chunky yet. If it was installed after the server started, restart it: mc -s {s.name} restart")
    if NO_TASK.search(reply or ""):
        _forget(s)
    return _say(reply)


def pause(s):
    """Stop the task where it is. A paused task isn't working, so it no longer keeps an empty server from idle-stopping."""
    s.require_up()
    reply = _command(s, "chunky pause")
    _forget(s)
    events.add(s.name, "info", "pre-generation paused")
    return _say(reply)


def resume(s):
    """Carry on with a paused task (also one a restart interrupted: Chunky keeps its progress on disk)."""
    s.require_up()
    reply = _command(s, "chunky continue")
    if NO_TASK.search(reply or ""):
        _forget(s)
    else:
        old = marker(s) or {}
        _remember(s, old.get("radius"))
        events.add(s.name, "info", "pre-generation resumed")
    return _say(reply)


def cancel(s):
    """Stop the task for good. Chunky asks to be told twice (`cancel`, then `confirm`)."""
    s.require_up()
    reply = _command(s, "chunky cancel")
    if not NO_TASK.search(reply or ""):
        reply = _command(s, "chunky confirm") or reply
        events.add(s.name, "info", "pre-generation cancelled")
    _forget(s)
    return _say(reply)
