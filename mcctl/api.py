"""`mc api <verb>`: the one door other programs on this Mac (mc serv) use.

One JSON object on stdout and nothing else, exit 0 or 1:
    {"ok": true, "data": {...}}     or     {"ok": false, "error": "<code>", "message": "<a plain sentence>"}
Arguments are one JSON object on stdin, never on the command line. Only the verbs in VERBS exist; each checks every value and
calls the same service functions as the command line and the dashboard. There is no way to run a command of your choosing.

Passwords and keys are never returned (LEFT_OUT), and all text goes through redact.py. The one exception is a join address or
invite that mc wrote on purpose for friends (Shown), which follows the share mode like every other screen. A world's seed is
private too: world.new takes one, but no answer or event holds it.

Changes and long jobs finish even if the caller goes away. A world mc serv runs can be read but not changed.

Error codes: bad_request, unknown_verb, no_world, unknown_setting, bad_value, owned_by_mcserve, no_mods, not_added, no_backup,
ai_off, running, not_running, busy, failed, bad_config, interrupted, internal.
"""
import contextlib
import json
import os
import re
import signal
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from . import (advice, backups, config, core, countdown, errlog, events, health, llm, moddoctor, modnotes, mods, network,
               relay, servers, settings_schema, share, tune, vpn, worlds)
from .core import NAME_RE, Busy, Fail, Server, all_servers
from .redact import redact

API_VERSION = 1
MAX_INPUT = 64 * 1024
LEFT_OUT = ("rcon.password", "management-server-secret", "management-server-tls-keystore-password", "webhook address",
            "CurseForge key", "VPN keys and passwords", "sign-in proxy password")
# what redact.py leaves behind: a value holding one of these came from a screen that hid something, and must not be saved back
PLACEHOLDERS = ("<ip>", "<key>", "<hidden>", "<discord webhook>", "<curseforge-key>")
SEED_SAID = re.compile(r"(?<=world prepared) with seed .*", re.S)      # mc used to write the seed into this event


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Shown(str):
    """Text sent as it is: a join address or invite mc wrote on purpose for people, and the names of mods and their files (a
    four-part version looks like an IP address to redact.py, and a changed name could not be given back to switch the mod off)."""


class Notes(core.Reporter):
    """Collects what the service functions would have printed."""

    def __init__(self):
        self.lines = []

    def ok(self, msg):
        self.lines.append(("ok", str(msg)))

    def warn(self, msg):
        self.lines.append(("warn", str(msg)))

    def info(self, msg):
        self.lines.append(("info", str(msg)))

    def heading(self, msg):
        self.info(msg)

    def progress(self, msg):
        pass

    def warnings(self):
        return [m for level, m in self.lines if level == "warn"]

    def said(self):
        return [m.strip() for _, m in self.lines if m.strip()][:40]


@dataclass(frozen=True)
class Verb:
    run: object
    args: dict               # name -> (checker, required)
    changes: bool
    long: bool


VERBS = {}


def verb(verb_id, /, *, changes=False, long=False, **args):
    def add(fn):
        VERBS[verb_id] = Verb(fn, args, changes, long)
        return fn
    return add


# ---------- checking values ----------
def bad(message):
    return ApiError("bad_request", message)


def a_world(v):
    if not isinstance(v, str) or not NAME_RE.fullmatch(v) or not Server(v).cfg_path.exists():
        raise ApiError("no_world", "There is no world with that name.")
    return Server(v)


def a_world_name(v):
    if not isinstance(v, str) or not NAME_RE.fullmatch(v):
        raise ApiError("no_world", "There is no world with that name.")
    return v


def _plain(v, limit, what, lines=False):
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise bad(f"{what} must be text of at most {limit} characters.")
    ok_control = "\n\r\t" if lines else ""
    if any((ord(c) < 32 and c not in ok_control) or ord(c) == 127 or c in "\x85\u2028\u2029" or "\ud800" <= c <= "\udfff"
           for c in v):
        raise bad(f"{what} holds characters that aren't allowed.")
    return v


def a_key(v):
    if not isinstance(v, str) or v not in settings_schema.BY_KEY:
        raise ApiError("unknown_setting", "mc has no setting with that name.")
    return v


def a_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if v == "":
        return ""
    v = _plain(v, 500, "The value")
    if any(mark in v for mark in PLACEHOLDERS):
        raise bad("That value still has a hidden part in it, so saving it would lose the real one.")
    return v


def a_mod(v):
    """A mod's short name on Modrinth (or cf:name for CurseForge), for adding one."""
    if not isinstance(v, str) or not re.fullmatch(r"(?:cf:)?[A-Za-z0-9][A-Za-z0-9_.+!\-]{0,63}", v):
        raise bad("Use the mod's short name, for example lithium.")
    return v


def an_installed_mod(v):
    """The name or file of a mod that is already in the world (the service functions match it against what is there)."""
    v = _plain(v, 200, "The mod's name")
    if "/" in v or "\\" in v or v.startswith((".", "-")):
        raise bad("That isn't a mod's name.")
    return v


def a_flag(v):
    if not isinstance(v, bool):
        raise bad("This value must be true or false.")
    return v


def a_count(v):
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 200:
        raise bad("The number of events must be between 1 and 200.")
    return v


def a_copy(v):
    if v == "good" or (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= mods.SNAPSHOT_KEEP):
        return str(v)
    raise bad(f"A copy is a number from 1 to {mods.SNAPSHOT_KEEP}, or \"good\".")


def a_kind(v):
    if v not in ("mod", "crash", "setting", "problem"):
        raise bad("Explain one of: mod, crash, setting, problem.")
    return v


def a_backup(v):
    return _plain(v, 200, "The backup's name")


def a_problem(v):
    return _plain(v, 2000, "The description of the problem", lines=True)


def a_delay(v):
    if isinstance(v, bool) or not isinstance(v, int) or not countdown.MIN_SECONDS <= v <= 3600:
        raise bad(f"The delay is a whole number of seconds from {countdown.MIN_SECONDS} to 3600.")
    return v


def a_seed(v):
    if not isinstance(v, str) or not worlds.SEED_RE.fullmatch(v.strip()):
        raise bad("A seed is up to 64 letters, digits, spaces and - _ . , (no other characters).")
    return v.strip()


def a_world_type(v):
    if v != "same" and v not in worlds.WORLD_TYPES:
        raise bad(f"The world type is one of: same, {', '.join(worlds.WORLD_TYPES)}.")
    return v


def own(s):
    """The tool that started a world owns it."""
    if s.mcserve_run() is not None:
        raise ApiError("owned_by_mcserve", f"'{s.name}' is running under mc serv, so mc leaves it alone. Stop it there first.")


def modded(s):
    if not s.loader_info.content:
        raise ApiError("no_mods", f"'{s.name}' is a plain (vanilla) world and can't load mods.")


def ai_ready():
    if not llm.allowed():
        raise ApiError("ai_off", "The local model is switched off for mc. Turn it on with: mc llm start")
    if not llm.ready():
        raise ApiError("ai_off", "The local model isn't answering. Open the Ollama app on this Mac.")


# ---------- reading ----------
@verb("version")
def version():
    return {"api": API_VERSION, "mc": health.mc_version(), "left_out": list(LEFT_OUT),
            "verbs": {name: {"changes": v.changes, "long": v.long, "args": sorted(v.args)} for name, v in sorted(VERBS.items())}}


def _settings(s=None):
    """The settings that exist (for this world when given one), each once."""
    out = {}
    for setting in [*settings_schema.PROPS, *settings_schema.GAMERULES, *settings_schema.INSTANCE]:
        found = settings_schema.find(setting.key, s)
        if found is not None:
            out.setdefault(setting.key, found)
    return out


def _schema_row(key, st):
    where = "game rule" if st in settings_schema.GAMERULES else "mc" if st in settings_schema.INSTANCE else "server.properties"
    if where == "game rule":
        applies = "now"
    elif where == "mc":
        applies = "restart" if key in ("ram_gb", "gc", "compact_headers", "runtime") else "now"
    else:
        applies = "now" if st.live else "restart"
    return {"key": key, "label": st.label, "section": st.section, "kind": st.kind, "help": st.help, "choices": list(st.choices),
            "min": st.min, "max": st.max, "where": where, "applies": applies, "needs_running": where == "game rule"}


@verb("settings.schema", world=(a_world, False))
def settings_schema_verb(world=None):
    return {"settings": [_schema_row(k, st) for k, st in _settings(world).items()], "left_out": list(LEFT_OUT)}


@verb("settings.get", world=(a_world, True))
def settings_get(world):
    running = world.accepting()
    exists = (world.dir / "server.properties").exists()
    values, hidden, rules_answer = {}, [], True
    for key, st in _settings(world).items():
        rule = st in settings_schema.GAMERULES
        now = None
        if rule and running and rules_answer or not rule and (exists or st in settings_schema.INSTANCE):
            try:
                now = settings_schema.current(world, st, accepting=running)
            except Fail:
                now, rules_answer = None, rules_answer and not rule   # the console isn't answering: don't wait for every rule
        if now is not None and redact(now) != now:
            hidden.append(key)                   # it holds an address or a key: say so, and don't offer it for editing
            now = None
        values[key] = now
    return {"world": world.name, "running": running, "values": values, "hidden": hidden}


def _mod_rows(s):
    entries, _ = mods.read_lock(s)
    by_file = {e.filename: e for e in entries.values()}
    off = mods.read_disabled(s)
    rows = []
    files = sorted(p.name for p in s.mods_dir.glob("*.jar")) if s.mods_dir.is_dir() else []
    for name in [*files, *mods.disabled_files(s)]:
        jar = name.removesuffix(".disabled")
        e = by_file.get(name)
        saved = asdict(e) if e else off.get(jar) if name != jar else None
        saved = saved if isinstance(saved, dict) else {}
        rows.append({"name": Shown(saved.get("slug") or jar), "title": Shown(saved.get("title") or jar), "file": Shown(jar),
                     "version": Shown(saved.get("version_number", "")), "enabled": name == jar, "pinned": bool(saved.get("pinned")),
                     "source": saved.get("source", "manual"), "players_need_it": saved.get("client_side") == "required"})
    return rows


@verb("mods.list", world=(a_world, True))
def mods_list(world):
    base = {"world": world.name, "loader": world.loader, "mc_version": world.version}
    if not world.loader_info.content:
        return {**base, "supported": False, "mods": [], "copies": []}
    copies = [{"number": i, "why": why, "files": n} for i, _, why, n in mods.snapshot_rows(world)]
    return {**base, "supported": True, "mods": _mod_rows(world), "copies": copies}


@verb("mods.check", long=True, world=(a_world, True))
def mods_check(world):
    found = moddoctor.collect(world)
    return {"world": world.name, "headline": moddoctor.headline(found),
            "findings": [{"level": f.level, "kind": f.kind, "mod": f.mod and Shown(f.mod), "message": f.message, "steps": list(f.steps),
                          "fixable": bool(f.action)} for f in found]}


@verb("health", long=True, world=(a_world, True), online=(a_flag, False))
def health_verb(world, online=False):
    items = health.report(world, online=online)
    text, level = health.verdict(items)
    return {"world": world.name, "verdict": text, "level": level,
            "items": [{"group": i.group, "level": i.level, "message": i.message, "fix": i.fix} for i in items]}


@verb("tune", world=(a_world, True))
def tune_verb(world):
    r = tune.check(world)
    java = tune.java_line(world, r.java)
    return {"world": world.name, "supported": r.supported, "reason": r.reason, "view_distance": r.view, "running": r.running,
            "items": [{"title": i.booster.title, "state": i.state, "what": i.booster.what, "why": i.why} for i in r.items],
            "power": list(r.power), "java": java[1] if java else None}


def _share_row(s, row=None):
    row = relay.status(s) if row is None else row
    a = network.display_address(s)
    if row["address"]:
        row["address"] = Shown(row["address"])
    row["internet"] = Shown(a["internet"]) if a["internet"] else None
    row["this_mac"] = a["this_mac"]
    row["invite"] = Shown(network.invite(s)) if row["open"] or a["internet"] else None
    return row


@verb("share.status", world=(a_world, False))
def share_status(world=None):
    return {"mode": share.mode(), "worlds": [_share_row(s) for s in ([world] if world else all_servers())]}


@verb("vpn.status", long=True)
def vpn_status():
    set_up = vpn.enabled()
    st = vpn.status()
    out = {"set_up": set_up, "docker": st.get("docker", False), "containers": st.get("containers", {}),
           "health": st.get("vpn_health"), "world": st.get("forward_server"), "port": st.get("port"),
           "exit": st.get("exit"), "proxy_up": st.get("proxy_up"),
           "public": Shown(st["public"]) if st.get("public") else None}
    if set_up:
        out["transport"], out["place"] = vpn.transport(), vpn.describe_place(*vpn.place())
    return out


@verb("llm.status")
def llm_status():
    return {**llm.status(), "default_model": llm.DEFAULT_MODEL}


@verb("server.countdown", world=(a_world, True))
def server_countdown(world):
    plan = countdown.pending(world)
    return {"world": world.name, "pending": plan and {"action": plan["action"], "at": int(plan["at"])}}


@verb("events", world=(a_world_name, False), limit=(a_count, False))
def events_verb(world=None, limit=50):
    return {"events": [{"time": e.get("ts"), "world": e.get("server"), "kind": e.get("kind"),
                        "text": SEED_SAID.sub("", str(e.get("text", ""))),
                        "id": Shown(e["id"]) if e.get("id") else None, "type": e.get("type")}
                       for e in events.recent(limit, server=world) if isinstance(e, dict)]}


@verb("crash", world=(a_world, True))
def crash(world):
    summary = servers.crash_summary(world)
    state = world.state()
    return {"world": world.name, "state": state, "crashed": state == "crashed", "exit": summary["exit"],
            "headline": summary["headline"], "suspects": [Shown(x) for x in summary["suspects"]],
            "suspect_files": [Shown(x) for x in summary["suspect_jars"]],
            "report": summary["report"].name if summary["report"] else None, "lines": summary["tail"]}


def _backup_row(p):
    return {"name": p.name, "size_mb": round(backups.size_mb(p), 1), "created": p.stat().st_mtime, "status": backups.status(p)}


@verb("backups.list", world=(a_world, True))
def backups_list(world):
    return {"world": world.name, "backups": [_backup_row(p) for p in backups.list_backups(world)]}


# ---------- changing ----------
@verb("settings.set", changes=True, long=True, world=(a_world, True), key=(a_key, True), value=(a_value, True))
def settings_set(world, key, value):
    own(world)
    st = settings_schema.find(key, world)
    if st is None:
        raise ApiError("unknown_setting", f"This version of Minecraft has no '{key}' setting.")
    try:
        value = st.normalize(value)
    except Fail as e:
        raise ApiError("bad_value", str(e)) from None
    try:
        old = settings_schema.current(world, st)
    except Fail:
        old = None
    result = settings_schema.apply(world, key, value)
    shown = "(changed)" if st.kind == "text" else f"{old} -> {value}"
    events.add(world.name, "info", f"mc serv: setting {st.key} {shown}")
    return {"world": world.name, "key": st.key, "old": old, "value": value, "result": result}


@verb("mods.add", changes=True, long=True, world=(a_world, True), name=(a_mod, True))
def mods_add(world, name):
    own(world)
    modded(world)
    notes = core._reporter
    with world.op_lock("adding a mod"):
        own(world)                                      # again inside the lock: mc serv takes the same lock to start a world
        before = {p.name for p in world.mods_dir.glob("*.jar")}
        mods.add(world, [name], notes=False)
        new = {p.name for p in world.mods_dir.glob("*.jar")} - before
    added = [r["title"] for r in _mod_rows(world) if r["file"] in new and r["enabled"]]
    said = notes.said() if isinstance(notes, Notes) else []
    if not added and not any("already installed" in m for m in said):
        why = notes.warnings() if isinstance(notes, Notes) else []
        raise ApiError("not_added", why[-1] if why else "Nothing was added.")
    if added:
        events.add(world.name, "info", "mc serv: added " + ", ".join(added))
    return {"world": world.name, "added": added, "already_there": not added, "needs_restart": bool(added) and world.up()}


@verb("mods.enable", changes=True, long=True, world=(a_world, True), name=(an_installed_mod, True))
def mods_enable(world, name):
    own(world)
    modded(world)
    mods.enable(world, name)
    events.add(world.name, "info", f"mc serv: switched on {name}")
    return {"world": world.name, "mods": _mod_rows(world)}


@verb("mods.disable", changes=True, long=True, world=(a_world, True), name=(an_installed_mod, True))
def mods_disable(world, name):
    own(world)
    modded(world)
    mods.disable(world, name)
    events.add(world.name, "info", f"mc serv: switched off {name}")
    return {"world": world.name, "mods": _mod_rows(world)}


@verb("mods.undo", changes=True, long=True, world=(a_world, True), copy=(a_copy, False))
def mods_undo(world, copy=None):
    own(world)
    modded(world)
    mods.rollback(world, copy)
    events.add(world.name, "info", "mc serv: put the mods back to an earlier copy")
    return {"world": world.name, "mods": _mod_rows(world)}


@verb("server.stop", changes=True, long=True, world=(a_world, True))
def server_stop(world):
    own(world)
    was_running = world.up()
    servers.stop(world)
    return {"world": world.name, "was_running": was_running, "stopped": True}


@verb("server.restart", changes=True, long=True, world=(a_world, True), seconds=(a_delay, False))
def server_restart(world, seconds=None):
    """At once it is what `mc restart` does; with a delay, what `mc restart --in` does. Only for a world that is running."""
    own(world)
    if not world.up():
        world.refuse_if_docker_is_silent()              # "not running" would be a guess
        raise ApiError("not_running", f"'{world.name}' isn't running.")
    if countdown.pending(world):
        raise ApiError("busy", f"'{world.name}' already has a countdown. Cancel it first.")
    if seconds is None:
        servers.restart(world)
        return {"world": world.name, "scheduled": False, "restarted": True}
    plan = countdown.schedule(world, "restart", seconds)
    return {"world": world.name, "scheduled": True, "action": "restart", "at": int(plan["at"])}


@verb("server.cancel", changes=True, world=(a_world, True))
def server_cancel(world):
    own(world)
    if countdown.pending(world) is None:
        return {"world": world.name, "cancelled": False}
    countdown.cancel(world)
    return {"world": world.name, "cancelled": True}


@verb("world.new", changes=True, long=True, world=(a_world, True), seed=(a_seed, False), same_seed=(a_flag, False),
      type=(a_world_type, False), backup=(a_flag, False), keep_datapacks=(a_flag, False))
def world_new(world, seed=None, same_seed=False, type="same", backup=True, keep_datapacks=True):
    if seed is not None and same_seed:
        raise bad("Ask for the same seed or give one, not both.")
    own(world)
    with world.op_lock("making a new world"):
        own(world)                                      # again inside the lock: mc serv takes the same lock to start a world
        if world.up():
            raise ApiError("running", "Stop the world first.")
        if not worlds.has_world(world):
            raise ApiError("failed", f"'{world.name}' has no world yet: it makes one the next time it starts.")
        done = worlds.new_world(world, seed, type, same_seed=same_seed, backup=backup, keep_datapacks=keep_datapacks)
    return {"world": world.name, **done}


@verb("backups.verify", changes=True, long=True, world=(a_world, True), name=(a_backup, False))
def backups_verify(world, name=None):
    if name is None:
        return {"world": world.name, "checked": backups.verify_all(world)}
    found = next((p for p in backups.list_backups(world) if p.name == name), None)
    if found is None:
        raise ApiError("no_backup", "This world has no backup with that name.")
    result = backups.verify(found)
    return {"world": world.name, "checked": {found.name: "verified" if result["ok"] else "corrupt"}, "problem": result["problem"]}


@verb("share.wifi_on", changes=True, long=True, world=(a_world, True))
def share_wifi_on(world):
    own(world)
    return _share_row(world, relay.turn_on(world))


@verb("share.wifi_off", changes=True, long=True, world=(a_world, True))
def share_wifi_off(world):
    return _share_row(world, relay.turn_off(world))          # closing is always allowed, whoever runs the world


# ---------- the local model ----------
@verb("explain", long=True, kind=(a_kind, True), world=(a_world, False), name=(an_installed_mod, False),
      key=(a_key, False), text=(a_problem, False))
def explain(kind, world=None, name=None, key=None, text=None):
    need = {"mod": (world, name), "crash": (world,), "setting": (key,), "problem": (text,)}[kind]
    if any(v is None for v in need):
        raise bad({"mod": "Say which world and which mod.", "crash": "Say which world.", "setting": "Say which setting.",
                   "problem": "Describe the problem."}[kind])
    ai_ready()
    if kind == "mod":
        modded(world)
        answer = {"text": advice.safe(advice.clean("\n".join(modnotes.explain(world, name)), 3000)), "model": llm.model()}
    elif kind == "crash":
        answer = advice.explain_crash(world)
    elif kind == "setting":
        answer = advice.explain_setting(key, world)
    else:
        answer = advice.explain_problem(text, world)
    return {"kind": kind, **answer, "note": "Written by a small model on this Mac. It can be wrong."}


@verb("suggest", long=True, world=(a_world, True), problem=(a_problem, False))
def suggest(world, problem=""):
    ai_ready()
    return {"world": world.name, **advice.suggest(world, problem),
            "note": "Nothing has been changed. Applying a suggestion is your choice."}


# ---------- running one ----------
def _scrub(v):
    if isinstance(v, Shown):
        return str(v)
    if isinstance(v, str):
        return redact(v)
    if isinstance(v, dict):
        return {k: _scrub(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_scrub(x) for x in v]
    if isinstance(v, Path):
        return redact(str(v))
    return v


def _failure(code, message):
    return {"ok": False, "error": code, "message": redact(str(message))}


def handle(name, args):
    """Run one verb with its arguments (already read from JSON). Returns the answer object. Never raises."""
    entry = VERBS.get(name)
    if entry is None:
        return _failure("unknown_verb", "mc has no such request. Ask for 'version' to see the list.")
    notes, previous = Notes(), core._reporter
    core.set_reporter(notes)
    try:
        if not isinstance(args, dict):
            raise bad("The arguments must be one JSON object.")
        if set(args) - set(entry.args):
            raise bad("Unknown argument: " + ", ".join(sorted(str(k)[:40] for k in set(args) - set(entry.args))))
        values = {}
        for key, (check, required) in entry.args.items():
            given = args.get(key)
            if given is None or (check in (a_problem, a_seed) and isinstance(given, str) and not given.strip()):     # empty box
                if required:
                    raise bad(f"Missing argument: {key}")
                continue
            values[key] = check(args[key])
        data = entry.run(**values)
        if entry.changes:
            data = {**data, "notes": notes.said()}
        return {"ok": True, "data": _scrub(data)}
    except ApiError as e:
        return _failure(e.code, e)
    except Busy as e:
        return _failure("busy", e)
    except Fail as e:
        return _failure("failed", e)
    except config.ConfigError as e:
        return _failure("bad_config", e)
    except (KeyboardInterrupt, SystemExit):
        return _failure("interrupted", "mc was told to stop before it finished.")
    except Exception as e:                       # noqa: BLE001 - a bug: logged (redacted), and the caller still gets JSON
        errlog.record(e, ["api", name])
        return _failure("internal", "Something went wrong inside mc. The details are in logs/mc-errors.log.")
    finally:
        core.set_reporter(previous)


def read_args(raw):
    """(args, None) or (None, failure) from what came on stdin."""
    if len(raw) > MAX_INPUT:
        return None, _failure("bad_request", "The arguments are too long.")
    if not raw.strip():
        return {}, None
    try:
        return json.loads(raw.decode("utf-8")), None
    except (ValueError, RecursionError):
        return None, _failure("bad_request", "The arguments aren't valid JSON.")


def _terminate(signum, frame):
    raise SystemExit(1)                          # `finally` blocks run: a backup turns world saving back on


def main(name, extra=()):
    """The command line's `mc api`: stdin -> one JSON object on the real stdout, everything else thrown away."""
    out = os.dup(1)
    sink = os.open(os.devnull, os.O_WRONLY)
    os.dup2(sink, 1)                             # nothing a library or a child process prints may mix into the answer, and a
    os.dup2(sink, 2)                             # caller that went away must not make a half-done job fail on a print
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    entry = VERBS.get(name)
    if entry and (entry.changes or entry.long):
        for sig, what in ((signal.SIGINT, signal.SIG_IGN), (getattr(signal, "SIGHUP", None), signal.SIG_IGN),
                          (signal.SIGTERM, _terminate)):
            if sig is not None:
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(sig, what)
    args, failure = {}, None
    if extra:
        failure = _failure("bad_request", "Arguments go on standard input as JSON, not on the command line.")
    elif sys.stdin is not None and not sys.stdin.isatty():
        args, failure = read_args(sys.stdin.buffer.read(MAX_INPUT + 1))
    answer = failure or handle(name, args)
    data = (json.dumps(answer, default=str) + "\n").encode("ascii")
    with contextlib.suppress(OSError):           # the caller has gone: the work is done all the same
        while data:
            data = data[os.write(out, data):]
    return 0 if answer["ok"] else 1
