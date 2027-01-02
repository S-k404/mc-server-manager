"""Server lifecycle: start/stop/kill, crash detection, and create/clone/delete."""
import os
import re
import shutil
import time
from datetime import datetime

from . import backups, config, events, game, loaders, moderation, mods, platform, provision, relay, share, voice
from . import container as dk
from .core import (BACKUPS, MCSERVE_KEY, MCSERVE_MARKER, NAME_RE, SERVERS, Busy, Refused, Server, all_servers, die, dir_size, forget_java,
                   free_port, get_server, info, need_gb, ok, port_open, progress, require_disk, save_setting, setting, tmux,
                   used_ports, warn)
from .platform import total_ram_gb

# Runs the server, then records its exit code so we can tell a crash from a clean stop.
RUNNER = 'mkdir -p .mc; rm -f .mc/exit; "$@"; echo $? > .mc/exit'


# ---------- lifecycle ----------
def _preflight_mods(s):
    """Refuse to launch a modded server that already has blocking mod errors, before Java touches the world."""
    if not s.loader_info.content or not s.mods_dir.is_dir():
        return
    from . import moddoctor
    probs = moddoctor.problems(moddoctor.check(s))
    if not probs:
        return
    first = probs[0]
    hints = [f"Fix automatically: mc -s {s.name} mods doctor --fix"]
    if mods.has_good(s):
        hints.append(f"Restore working mods: mc -s {s.name} mods rollback --good")
    elif mods.snapshots(s):
        hints.append(f"Undo last change: mc -s {s.name} mods rollback")
    hints.append(f"Start anyway: mc -s {s.name} start --force-mods")
    die(f"Blocked starting '{s.name}': {len(probs)} mod problem(s) found ({first.message}).  " + " | ".join(hints))


def _eula_missing(s):
    """True when Java left because the EULA is not accepted: that is waiting for a person, not a failure."""
    try:
        return "eula=true" not in (s.dir / "eula.txt").read_text(encoding="utf-8", errors="replace").replace(" ", "").lower()
    except OSError:
        return False


def _start_failed(s, error, run):
    """Write down why a world did not start. Busy, a world somebody else runs and the EULA are not failures."""
    if isinstance(error, (Busy, Refused)) or s.mcserve_run() is not None or _eula_missing(s):
        return
    events.note(s.name, "crash" if run else "alert", str(error), "start_failed", id=run and f"{run}-failed")
    error.recorded = True                   # whoever catches it does not write it a second time


def record_crash(s, headline):
    """A world that went down on its own. A run that never came up is a failed start, under the id `start` itself uses, so one
    failure is written once whoever sees it first."""
    started = s.started_at()
    run = events.run_id(s.name, started)
    never_up = run and not events.has(f"{run}-up") and time.time() - started < 600
    events.note(s.name, "crash", headline, "start_failed" if never_up else "crash", id=run and f"{run}-failed")


def note_up(s, run):
    """The good news that ends a failed start."""
    events.note(s.name, "start", "is up", "started", id=run and f"{run}-up")


def start(s, wait=True, force_mods=False):
    """Start a server. A start that fails is written down, whoever asked for it (command, dashboard, icon or agent)."""
    launched = {}
    try:
        _start(s, wait, force_mods, launched)
    except Exception as e:                              # noqa: BLE001 - written down and passed on
        _start_failed(s, e, launched.get("run"))
        raise


def _start(s, wait, force_mods, launched):
    s.refuse_if_mcserve()                     # mcserve started it, so mcserve owns it (and a stale marker never blocks a start)
    with s.op_lock("starting"):               # held while launching, not while waiting for it to come up
        s.refuse_if_mcserve()                 # again inside the lock: mcserve takes the same lock to start a world
        if s.up():
            where = s.elsewhere()
            if where:
                raise Refused(f"{where} It wasn't started again.")
            from . import menubar                            # a server that was already up (started before the icon existed) gets its icon too
            menubar.ensure_running()
            return ok(f"'{s.name}' is already running.")
        if not force_mods:
            _preflight_mods(s)
        others = used_ports(exclude=s.name)
        if s.port in others:
            die(f"Port {s.port} belongs to another server. Change it: mc -s {s.name} set server-port <n>")
        if port_open("127.0.0.1", s.port, 0.5):
            die(f"port {s.port} is in use by another program (mcserve?)")
        rcon_port = s.rcon_port_for(others)                         # the one ensure_rcon will set, which may be a new one
        if port_open("127.0.0.1", rcon_port, 0.5):                  # checked before ensure_rcon touches server.properties
            die(f"port {rcon_port} is in use by another program (mcserve?)")
        s.ensure_rcon(others)
        try:
            moderation.sweep(s)                              # a temporary ban whose time ran out while the server was off
        except Exception as e:                               # noqa: BLE001 - never let this keep a server from starting
            warn(f"Couldn't lift the ended bans: {e}")
        inst = s.inst
        running = [x for x in all_servers() if x.up()]
        need = sum(x.inst.ram_gb for x in running) + inst.ram_gb
        if need > total_ram_gb() - 4:
            warn(f"Running servers could use up to {need} GB of {total_ram_gb()} GB RAM.")
        s.state_dir.mkdir(exist_ok=True)
        share.apply_bind(s)                                  # hidden / local mode: where the server listens (native servers)
        try:
            moved = voice.ensure_port(s)                     # Simple Voice Chat: a UDP port no other server (or program) holds
            if moved:
                info(f"  {moved}")
            voice.sync(s)                                    # ... and tell players where audio goes, before the mod reads it
        except Exception as e:                               # noqa: BLE001 - never let this keep a server from starting
            warn(f"Couldn't update the voice chat address: {e}")
        if s.docker:
            launch_container(s)
        elif platform.IS_WIN:
            from . import winrunner
            java = provision.ensure_java(inst.java_major)
            (s.state_dir / "started").write_text(str(time.time()), encoding="utf-8")
            (s.state_dir / "exit").unlink(missing_ok=True)
            winrunner.spawn_server(s, s.launch_argv(java))
        else:
            java = provision.ensure_java(inst.java_major)
            (s.state_dir / "started").write_text(str(time.time()), encoding="utf-8")
            (s.state_dir / "exit").unlink(missing_ok=True)
            tmux("new-session", "-d", "-s", s.session, "-c", str(s.dir), "-x", "220", "-y", "50",
                 "/bin/sh", "-c", RUNNER, "mc-run", *s.launch_argv(java))
        s.update(desired="running")
        events.add(s.name, "start", "started")
        launched["run"] = events.run_id(s.name, s.started_at())
        from . import menubar                                # the menu bar icon (macOS) shows up with the first server
        menubar.ensure_running()
    if not wait:
        return ok(f"'{s.name}' is starting.")
    progress(f"Starting '{s.name}'")
    for _ in range(240):
        if not s.up():
            progress("\n")
            summary = crash_summary(s)
            extra = []
            if summary.get("suspect_jars"):
                jar = summary["suspect_jars"][0]
                extra.append(f"disable {jar}: mc -s {s.name} mods disable {jar}")
            if mods.has_good(s):
                extra.append(f"restore working mods: mc -s {s.name} mods rollback --good")
            elif mods.snapshots(s):
                extra.append(f"undo last mod change: mc -s {s.name} mods rollback")
            hint = ("  Try: " + " | ".join(extra)) if extra else ""
            die(f"'{s.name}' crashed while starting. {summary['headline']}  (details: mc -s {s.name} crash){hint}")
        if s.listening(0.5):
            progress("\n")
            mods.mark_good(s)
            note_up(s, launched.get("run"))
            relay.ensure_quietly(s)                          # Friends on my Wi-Fi, when it is switched on for this world
            return ok(f"'{s.name}' is up on port {s.port}" + (" (Docker)." if s.docker else "."))
        progress(".")
        time.sleep(1)
    progress("\n")
    warn(f"Still starting after 4 minutes. Check: mc -s {s.name} console")


STOP_GRACE = 120      # seconds a server gets to save its world and exit after "stop"
STOP_RESEND = 30      # a "stop" typed while the server was still loading, or eaten by a busy console, is said again this often
KILL_GRACE = 5        # seconds the processes of a force-stopped server get to leave on their own before they are killed


def stop(s, backup=None, wait=True, force=False):
    """Stop and save. A backup first is a courtesy: if it can't be made (no disk space, another backup running, a slow flush) the
    server is stopped anyway, because the world is saved on stop. `force=True` kills a server that has not stopped after STOP_GRACE."""
    s.refuse_if_mcserve()
    with s.op_lock("stopping"):
        s.refuse_if_mcserve()
        if not s.up():
            s.refuse_if_docker_is_silent()              # "not running" would be a guess; asked before anything is written
        s.update(desired="stopped")
        _drop_pending_restart(s)
        if not s.up():
            return ok(f"'{s.name}' is not running.")
        inst = s.inst
        if (inst.autobackup if backup is None else backup) and s.accepting():
            try:
                backups.make_backup(s)
                backups.prune(s, inst.backup_keep, quiet=True)
            except Exception as e:           # noqa: BLE001 - nothing about a backup may keep a server from stopping
                warn(f"No backup before stopping '{s.name}': {e} Stopping it anyway; the world is saved when it stops.")
        try:
            s.run("stop", wait=0.5)
        except Exception:
            s.send("stop")
        if not wait:
            return ok(f"'{s.name}' is stopping.")
        progress(f"Stopping '{s.name}' (saving world)")
        for waited in range(STOP_GRACE):
            if not s.up() and not _docker_silent(s):    # Docker saying nothing is not the server being gone
                progress("\n")
                relay.close(s)                               # shut the Wi-Fi door at once, not at the relay's next look
                events.add(s.name, "stop", "stopped")
                return ok(f"'{s.name}' stopped.")
            if waited and waited % STOP_RESEND == 0:
                try:
                    s.send("stop")           # still up: say it again (harmless to a server that is already saving)
                except Exception:            # noqa: BLE001
                    pass
            progress(".")
            time.sleep(1)
        progress("\n")
        if _docker_silent(s):
            die(f"'{s.name}' was told to stop, but Docker isn't answering, so mc can't tell whether it did. "
                "Check again when Docker Desktop responds.")
        span = f"{STOP_GRACE // 60} minutes" if STOP_GRACE % 60 == 0 else f"{STOP_GRACE} seconds"
        if not force:
            die(f"'{s.name}' did not stop within {span}. Force it with: mc -s {s.name} stop --force   (or: mc -s {s.name} kill)")
        warn(f"'{s.name}' did not stop within {span}; forcing it.")
        kill(s)


def _docker_silent(s):
    """True when the server runs in Docker and Docker didn't say how it is: "not up" is then only a guess."""
    return bool(s.docker) and dk.unanswered(s.container)


def _drop_pending_restart(s):
    """A `restart --in ...` counting down must not bring a server back after somebody stopped it."""
    from . import countdown                          # imports this module
    countdown.drop(s, "restart")


def restart(s):
    stop(s)
    start(s)


def kill(s):
    """Force-stop a hung server (unsaved progress since the last autosave is lost)."""
    s.refuse_if_mcserve()
    forget_java()
    if not s.up():
        s.refuse_if_docker_is_silent()
    where = s.elsewhere()
    if where:
        die(f"{where} mc can't force-stop it from here (a normal stop still works: mc -s {s.name} stop).")
    s.update(desired="stopped")
    _drop_pending_restart(s)
    if not s.up():
        return ok(f"'{s.name}' is not running.")
    if s.docker:
        dk.remove(s.container)  # rm -f: stops it for good, so the restart policy can't bring it back
    elif platform.IS_WIN:
        from . import winrunner
        winrunner.kill_process(s)
    else:
        procs = s.pane_processes()                      # asked before the session goes: afterwards nobody can say which were its own
        tmux("kill-session", "-t", f"={s.session}")
        stuck = end_processes(procs)                    # a hung JVM ignores the hang-up tmux sends, and would keep the port and the world
        if stuck:
            die(f"'{s.name}' is still running (process {', '.join(str(p.pid) for p in stuck)} would not end). Try: kill -9 {stuck[0].pid}")
    relay.close(s)
    events.add(s.name, "kill", "force-stopped")
    ok(f"'{s.name}' force-stopped.")


def end_processes(procs, grace=None):
    """Wait `grace` seconds for these psutil processes to exit, kill the ones that haven't, return those that are still alive."""
    if not procs:
        return []
    import psutil
    _, alive = psutil.wait_procs(procs, timeout=KILL_GRACE if grace is None else grace)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(alive, timeout=5)
    return alive


def launch_container(s):
    """Run the server in a container: the same servers/<name>/ folder, bind-mounted at /data.

    Java comes from the eclipse-temurin image for the server's Java version, so nothing about the folder changes
    and `mc` can move a server between native and Docker with `mc runtime`.
    """
    dk.require()
    inst = s.inst
    need = inst.ram_gb + 1.5
    have = dk.vm_memory_gb()
    if have < need:
        die(f"Docker only has {have:.1f} GB of memory but '{s.name}' needs about {need:g} GB (heap + overhead). "
            "Raise it in Docker Desktop -> Settings -> Resources -> Memory, or lower: mc set ram_gb <n>")
    image = f"eclipse-temurin:{inst.java_major}-jre"
    dk.ensure_network()
    dk.pull(image, say=ok)
    dk.remove(s.container)  # a leftover exited container from the last run
    port, rcon = s.port, inst.rcon_port
    args = ["--name", s.container, "--network", dk.NETWORK, "--label", f"mc.server={s.name}",
            "-i", "-w", "/data", "-v", f"{s.dir}:/data",
            "-p", f"{share.publish_host(s)}{port}:{port}",              # hidden mode / Wi-Fi switch: this machine only
            "-p", f"127.0.0.1:{rcon}:{rcon}",                           # RCON only on this machine
            "--memory", f"{int((inst.ram_gb + 1.5) * 1024)}m", "--stop-timeout", "120",
            *dk.HARDENING, "--pids-limit", "4096",
            # keep_alive: Docker retries crashes (non-zero exits) itself; a clean /stop stays stopped
            "--restart", "on-failure:3" if inst.keep_alive else "no",
            # Docker publishes the port before the server is ready, so readiness comes from this check
            "--health-cmd", f"bash -c '</dev/tcp/127.0.0.1/{port}'", "--health-interval", "10s",
            "--health-timeout", "5s", "--health-retries", "3", "--health-start-period", "300s"]
    if voice.installed(s):      # Docker publishes TCP only unless told otherwise, and the mod's audio is UDP
        vp = voice.udp_port(s)
        args += ["-p", f"{share.publish_host(s)}{vp}:{vp}/udp"]
    if platform.IS_LINUX:  # on a Mac, Docker Desktop maps file ownership itself
        args += ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp"]
    dk.run(*args, image, "java", *s.java_flags())


# ---------- crashes ----------
SUSPECT_PATTERNS = [
    re.compile(r"([a-z0-9_\-]+)\.mixins?\.json"),
    re.compile(r"Mod ID: '([^']+)'"),
    re.compile(r"[Mm]od '([a-z0-9_\-]+)'"),
    re.compile(r"Suspected Mods?: ([^\n]+)"),
    re.compile(r"provided by '([a-z0-9_\-]+)'"),
]
NOT_SUSPECTS = {"minecraft", "java", "fabricloader", "fabric-loader", "mixinextras", "none", "unknown", "fabric"}


EXIT_MEANINGS = {
    137: "Killed (exit 137): usually the Mac ran out of memory, or it was force-stopped.",
    143: "Terminated (exit 143): something asked it to quit.",
    130: "Interrupted (exit 130).",
    1: "Java exited with an error (exit 1).",
}


_crash_cache = {}        # server name -> (what the answer was worked out from, the answer)


def _sig(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def crash_summary(s):
    """Best-effort explanation of the last crash. The dashboard asks every second for a server that stays crashed; the answer is
    worked out once per run and kept until the log, the crash reports or the exit code change."""
    key = (s.started_at(), s.last_exit(), _sig(s.log_path), _sig(s.dir / "crash-reports"))
    hit = _crash_cache.get(s.name)
    if hit and hit[0] == key:
        return dict(hit[1])
    summary = _crash_summary(s)
    _crash_cache[s.name] = (key, summary)
    return dict(summary)


def _crash_summary(s):
    started = s.started_at() or 0
    reports = sorted((s.dir / "crash-reports").glob("*.txt"), key=lambda p: p.stat().st_mtime) \
        if (s.dir / "crash-reports").exists() else []
    report = reports[-1] if reports and reports[-1].stat().st_mtime >= started - 5 else None
    code = s.last_exit()
    if code == 0 and report is None and s.state() != "crashed":
        return {"exit": 0, "report": None, "headline": "Last run stopped cleanly (exit code 0).",
                "suspects": [], "suspect_jars": [], "tail": []}
    text = report.read_text(encoding="utf-8", errors="replace") if report else ""
    log_tail = []
    if s.log_path.exists():
        lines = game.tail_text(s.log_path).splitlines()          # the end of the log is all that is used, however big it has grown
        log_tail = [ln for ln in lines[-400:] if re.search(r"ERROR|FATAL|Exception|Caused by", ln)][-15:]
    haystack = text + "\n" + "\n".join(log_tail)
    suspects = []
    for pat in SUSPECT_PATTERNS:
        for m in pat.findall(haystack):
            for name in re.split(r"[,\s]+", m):
                name = name.strip().strip("'\"()").lower()
                if name and name not in NOT_SUSPECTS and name not in suspects:
                    suspects.append(name)
    suspect_jars = []
    if s.loader_info.content and s.mods_dir.is_dir():
        from . import moddoctor
        metas = moddoctor.scan(s)
        by_id = {id_.lower(): m.file for m in metas for id_ in m.ids()}
        for name in suspects:
            jar = by_id.get(name)
            if jar and jar not in suspect_jars:
                suspect_jars.append(jar)
        culprit, _ = moddoctor.crash_culprit(s, text or "\n".join(log_tail))
        if culprit:
            if culprit not in suspect_jars:
                suspect_jars.insert(0, culprit)
            mod_id = next((m.id for m in metas if m.file == culprit and m.id), culprit)
            if mod_id not in suspects:
                suspects.insert(0, mod_id)
    desc = re.search(r"Description: (.+)", text)
    if desc:
        headline = desc.group(1).strip()
    elif log_tail:
        headline = log_tail[-1].split("]: ", 1)[-1]
    else:
        headline = EXIT_MEANINGS.get(code, f"Exited with code {code}; no error in the logs." if code else
                                     "No error found in logs.")
    if suspects:
        headline += f"  Suspected mod(s): {', '.join(suspects[:4])}"
    return {"exit": code, "report": report, "headline": headline, "suspects": suspects, "suspect_jars": suspect_jars,
            "tail": log_tail}


# ---------- create / clone / delete ----------
def check_new_name(name):
    if not NAME_RE.match(name or ""):
        die("Server names: lowercase letters, numbers, - and _ (e.g. survival, creative-2).")
    if (SERVERS / name).exists():
        die(f"A server named '{name}' already exists.")


WORLD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,39}$")
# server.properties a person may set while creating; each goes through the same validation as `mc set`
CREATE_PROPS = ("motd", "difficulty", "gamemode", "max-players", "hardcore", "pvp", "view-distance",
                "simulation-distance", "level-seed", "level-type", "spawn-protection")


def check_world_name(name):
    if not WORLD_RE.match(name or "") or name.endswith((".", " ")):
        die("World names: letters, numbers, spaces, - _ and . (up to 40 characters, e.g. survival-world).")


def create(name, version=None, loader="fabric", port=None, ram=4, offline=False, whitelist=True,
           starter_mods=True, loader_version=None, props=None, world_name=None, gc="g1", runtime="native"):
    """Make a server. `props` are server.properties values to set up front (validated like `mc set`)."""
    check_new_name(name)
    if loader not in config.LOADERS:
        die(f"Loader must be one of: {', '.join(config.LOADERS)}.")
    if gc not in config.GCS:
        die(f"Garbage collector must be one of: {', '.join(config.GCS)}.")
    if world_name:
        check_world_name(world_name)
    props = {k: v for k, v in (props or {}).items() if v not in (None, "")}
    from . import settings_schema
    clean = {}
    for k, v in props.items():
        setting_ = settings_schema.BY_KEY.get(k)
        if k not in CREATE_PROPS or setting_ is None and k not in ("level-seed", "level-type"):
            die(f"'{k}' can't be set while creating. Set it afterwards with: mc set {k} <value>")
        clean[k] = setting_.normalize(v) if setting_ else str(v).strip()
        if "\n" in clean[k]:
            die(f"{k}: must be a single line.")
    if runtime == "docker":
        dk.require()
    version = version or provision.latest_release()
    if loader != "vanilla" and loader not in provision.compatible_loaders(version):
        die(f"{loaders.get(loader).label} has no build for Minecraft {version} yet. "
            f"Compatible: {', '.join(provision.compatible_loaders(version))}")
    port = port or free_port()
    if port in used_ports():
        die(f"Port {port} belongs to another server.")
    existing = all_servers()
    if setting("default") is None and len(existing) == 1:
        save_setting("default", existing[0].name)  # keep the old implicit default

    info(f"Creating '{name}': Minecraft {version} {loaders.get(loader).label}, port {port}")
    s = Server(name)
    s.dir.mkdir(parents=True)
    try:
        java_major, loader_version = provision.install_server_files(s.dir, version, loader, loader_version)
        provision.ensure_java(java_major)
        config.save(s.cfg_path, config.Instance(
            name=name, mc_version=version, loader=loader, loader_version=loader_version,
            java_major=java_major, port=port, ram_gb=ram, gc=gc, runtime=runtime,
            created=datetime.now().isoformat(timespec="seconds")))
        (s.dir / "eula.txt").write_text("eula=true\n", encoding="utf-8")
        wl = "true" if whitelist else "false"
        base = {"server-port": port, "motd": f"\\u00a7a{name}", "white-list": wl, "enforce-whitelist": wl,
                "online-mode": "false" if offline else "true",
                "enforce-secure-profile": "false" if offline else "true"}
        base.update(clean)
        if world_name:
            base["level-name"] = world_name
        for k, v in base.items():
            s.set_prop(k, v)
        s.ensure_rcon(used_ports(exclude=name))
        info_ = loaders.get(loader)
        if info_.content:
            s.mods_dir.mkdir(exist_ok=True)
        if loader == "fabric":
            if starter_mods:
                mods.add(s, ["fabric-api", "lithium"] + (["easyauth", "skinrestorer"] if offline else []))
            elif offline:
                mods.add(s, ["easyauth"])  # offline accounts are never safe without logins
        elif offline:
            warn(f"{info_.label} has no login mod here, so offline accounts are unprotected: anyone can join as an "
                 "op's name. Keep the whitelist on, or use Fabric (mc cracked on adds logins).")
    except BaseException:
        shutil.rmtree(s.dir, ignore_errors=True)
        raise
    ok(f"Created '{name}'. Creating a server means you accept the Minecraft EULA (aka.ms/MinecraftEULA).")
    return s


COPY_SKIP = {"world", "logs", "crash-reports", "usercache.json", "session.lock", ".fabric", "libraries",
             "versions", ".mc", ".mc-lock", ".mc-config.lock", ".DS_Store", MCSERVE_MARKER}


def clone(src_name, name, port=None, with_world=False):
    src = get_server(src_name)
    check_new_name(name)
    port = port or free_port()
    if not 1 <= port <= 65535:
        die(f"Port {port} is out of range.")
    if port in used_ports():
        die(f"Port {port} belongs to another server.")
    if port_open("127.0.0.1", port, 0.3):
        die(f"Something on this machine is already using port {port}. Pick another: --port <n>")
    dst = Server(name)
    with src.op_lock("being copied"):                 # nothing backs up, starts or upgrades the original while it is read
        if with_world:
            src.require_stopped("copy its world")
        world_dirs = src.world_dirs()
        worlds = {d.name for d in world_dirs} | {src.world_name}
        skip = (COPY_SKIP | worlds) - (worlds if with_world else set())
        if src.loader_info.installer:              # Quilt / Forge / NeoForge: the installer made libraries/, nothing re-downloads it
            skip -= {"libraries", "versions"}
        size = dir_size(src.dir) - (0 if with_world else sum(dir_size(w) for w in world_dirs))
        require_disk(SERVERS, need_gb(size), f"copy '{src.name}'")
        try:
            platform.clone_tree(src.dir, dst.dir, ignore=lambda d, names: [n for n in names if n in skip and d == str(src.dir)])
        except BaseException:
            shutil.rmtree(dst.dir, ignore_errors=True)   # the half copy we just started (the original is untouched)
            raise
    extra = {k: v for k, v in dst.inst.extra.items() if k != MCSERVE_KEY}   # mcserve's key names the original in its database
    dst.update(name=name, port=port, rcon_port=None, desired="stopped", extra=extra,
               created=datetime.now().isoformat(timespec="seconds"))
    dst.set_prop("server-port", port)
    dst.set_prop("motd", f"\\u00a7a{name}")
    dst.set_prop("rcon.password", "")
    dst.ensure_rcon(used_ports(exclude=name))
    ok(f"Cloned '{src.name}' -> '{name}' (port {port}, {'with' if with_world else 'fresh'} world).")
    return dst


def delete(name):
    s = get_server(name)
    with s.op_lock("deleting"):
        s.require_stopped("delete it")                # inside the lock: a start can't slip in between the check and the move
        if s.docker:
            dk.remove(s.container)  # the exited container still points at the folder we're about to move
        BACKUPS.mkdir(exist_ok=True)
        dest = BACKUPS / f"deleted-{s.name}-{datetime.now():%Y%m%d-%H%M%S}"
        shutil.move(str(s.dir), dest)
    if setting("default") == s.name:
        save_setting("default", None)
    ok(f"Moved '{s.name}' to backups/{dest.name} (delete that folder to free space).")


def rename(name, new):
    """Rename a server: its folder, its backups, and every pointer to it (default, VPN address, dashboard)."""
    s = get_server(name)
    check_new_name(new)
    kept = BACKUPS / new
    if kept.exists():
        die(f"backups/{new} already exists. Move or delete it first.")
    old_backups = s.backups_dir
    with s.op_lock("renaming"):                  # stays held while the folder moves (see platform.lock_path)
        s.require_stopped("rename it")
        if s.docker:
            dk.remove(s.container)  # the exited container is named after the old server and mounts the old folder
        shutil.move(str(s.dir), str(SERVERS / new))
        if old_backups.exists():
            shutil.move(str(old_backups), str(kept))
    Server(new).update(name=new)
    for key in ("default", "vpn_forward_server", "dash_server"):
        if setting(key) == name:
            save_setting(key, new)
    events.add(new, "info", f"renamed from '{name}'")
    ok(f"Renamed '{name}' to '{new}' (folder, backups and settings moved with it). "
       f"Use it with: mc -s {new} ...")
    return Server(new)


def rename_world(s, new):
    """Rename the world: the folder (and Paper's Nether / End folders) and `level-name`."""
    check_world_name(new)
    old = s.world_name
    if new == old:
        die(f"The world is already called '{old}'.")
    with s.op_lock("renaming the world"):
        s.require_stopped("rename its world")
        pairs = [(d, s.dir / (new + d.name.removeprefix(old))) for d in s.world_dirs()]
        clash = [t for _, t in pairs if t.exists()] + ([s.dir / new] if (s.dir / new).exists() and not pairs else [])
        if clash:
            die(f"'{clash[0].name}' already exists in the server folder. Pick another name.")
        for src, dst in pairs:
            shutil.move(str(src), str(dst))
        s.set_prop("level-name", new)
    events.add(s.name, "info", f"world renamed '{old}' to '{new}'")
    ok(f"World of '{s.name}' renamed '{old}' -> '{new}'." + ("" if pairs else " (No world folder yet; the server will make it on first start.)"))


def use(name):
    get_server(name)
    save_setting("default", name)
    ok(f"Default server is now '{name}'.")
