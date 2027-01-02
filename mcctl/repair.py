"""`mc fix`: repair everything mc can, in order, and say what it did. Safe to run at any time.

The order matters, each step needs the one before it:
  1. Docker answers (the VPN and any Docker server need it). Opening Docker Desktop is left to the person: mc never starts or
     changes another app.
  2. Servers: a crashed server, or one that is meant to be running, is started; the server the internet address leads to is started
     too (this is an explicit repair; the background agent never starts a server that was stopped on purpose).
  3. Share mode: a name published again in local mode; a running server that needs a restart for the mode is reported, not restarted.
  4. The internet path: `vpn.fix` (trace, recreate the VPN, trace again).
  5. Voice chat: its address follows the internet address (`voice.maintain`).
  6. Mods: serious problems are counted and pointed at `mc mods doctor` (that can change jars, so plain `mc fix` leaves them to a
     deliberate step). `mc fix all` is that step: it repairs the mods of every stopped server first (`fix_mods=True`), and with
     `mc fix auto on` the background agent does it for stopped servers by itself (`auto`, every AUTO_EVERY seconds).
Nothing here deletes anything or changes another app's settings: jars and configs are only ever moved into backups/.
"""
from . import container as dk
from . import modconfig, moddoctor, network, servers, share, voice, vpn
from .core import Fail, all_servers, default_server_name, info, setting

AUTO_EVERY = 1800            # seconds between two unattended mod repairs by the agent


def auto_enabled():
    return bool(setting("auto_fix", False))


def repair_mods(s):
    """Repair the mods of one STOPPED server: broken configs go aside, then missing libraries are installed, mods built for another
    version updated and useless jars moved aside (all into backups/). Returns the sentences for what was done. Raises Fail if the server
    is running or busy."""
    if s.up():
        raise Fail(f"'{s.name}' is running; stop it first: mc -s {s.name} stop")
    s.refuse_if_port_answers()
    did = []
    with s.op_lock("repairing mods", wait=0):                 # a backup, a start or a person's repair is under way: not now
        items = modconfig.check(s)
        if modconfig.problems(items):
            did += [f"mod config: {line}" for line in modconfig.fix(s, items)]
        if any(f.action for f in moddoctor.check(s)):         # the cheap file scan first: nothing to do means no network
            done, _left = moddoctor.fix(s)
            did += [f"mods: {line}" for line in done]
    return did


def auto(every=None, say=lambda m: None):
    """The agent's unattended repair (setting `auto_fix`, off unless the person turned it on): the mods of every stopped server.
    Returns [(server name, what was done)]; a server that is running, busy or has nothing wrong is skipped without a word."""
    out = []
    for s in every if every is not None else all_servers():
        if s.up():
            continue
        try:
            out += [(s.name, line) for line in repair_mods(s)]
        except Fail:
            continue                                          # busy, vanilla, or it started meanwhile
        except Exception as e:                                # noqa: BLE001 - one server's trouble must not stop the others
            out.append((s.name, f"couldn't repair mods: {type(e).__name__}: {e}"))
    return out


def run(start_servers=True, say=info, fix_mods=False, on_step=None):
    """Returns [vpn.Step]: what was checked, what was done (ok=True), what still needs a person (ok=False) or can't be told (None).
    `fix_mods` (mc fix all) also repairs the mods of every stopped server, before any server is started."""
    steps = []

    def add(ok, what, detail="", fix=""):
        steps.append(vpn.Step(ok, what, detail, fix))
        return ok

    if on_step:
        on_step("Checking Docker & servers...")
    every = all_servers()
    if not every:
        add(False, "A server exists", fix="mc create")
        return steps
    uses_docker = vpn.enabled() or any(s.docker for s in every)
    docker_ok = True
    if uses_docker:
        docker_ok = add(dk.available(), "Docker answers", fix="open Docker Desktop, wait for the whale icon to settle, then run: mc fix")
    vpn_wanted = vpn.enabled() and (bool(setting("vpn_desired", True)) or (docker_ok and dk.state(vpn.VPN) != "missing"))
    target = vpn.forward_server() if vpn_wanted else default_server_name()

    # 1b. mod configs, before any server starts: a broken one is moved aside (nothing is deleted) so the mod writes a fresh default
    if on_step:
        on_step("Checking mod configurations...")
    for s in every:
        try:
            items = modconfig.check(s)
            bad = modconfig.problems(items)
            if not bad:
                continue
            if s.up():
                add(None, f"'{s.name}': {len(bad)} mod config problem(s)", bad[0].message, f"mc -s {s.name} stop, then: mc -s {s.name} mods config --fix")
                continue
            for line in modconfig.fix(s, items):
                add(True, f"Mod config on '{s.name}': " + line)
        except Exception as e:                             # noqa: BLE001 - one unreadable folder must not stop the repair
            add(None, f"Mod config on '{s.name}'", f"couldn't be checked: {type(e).__name__}: {e}")

    # 1c. mc fix all: the mods of every stopped server (a running one is told to stop first)
    if fix_mods and on_step:
        on_step("Repairing mods on stopped servers...")
    handled = set()
    for s in every if fix_mods else []:
        try:
            if not s.loader_info.content or not (moddoctor.problems(moddoctor.check(s)) or modconfig.problems(modconfig.check(s))):
                continue
            handled.add(s.name)
            if s.up():
                add(None, f"'{s.name}' has mod problems, but it is running", "", f"mc -s {s.name} stop, then: mc fix all")
                continue
            lines = repair_mods(s)
            for line in lines:
                add(True, f"Mods on '{s.name}': " + line)
            left = moddoctor.problems(moddoctor.check(s))
            if left:
                add(None, f"'{s.name}': {len(left)} mod problem(s) mc can't fix by itself", left[0].message, f"mc -s {s.name} mods doctor")
            elif not lines:
                add(True, f"Mods on '{s.name}': nothing needed fixing")
        except Exception as e:                             # noqa: BLE001 - one server's mods must not stop the repair
            add(None, f"Mods on '{s.name}'", f"couldn't be repaired: {type(e).__name__}: {e}")

    # 2. servers
    if on_step:
        on_step("Verifying server states...")
    for s in every:
        if s.docker and not docker_ok:
            continue
        wanted_up = s.inst.desired == "running" or s.state() == "crashed" or (start_servers and s.name == target)
        if s.owner() == "mcserve":
            add(True, f"Server '{s.name}' is running (managed by mcserve, left alone)")
        elif s.up():
            add(True, f"Server '{s.name}' is running")
        elif wanted_up:
            say(f"Starting '{s.name}'...")
            try:
                servers.start(s)
                add(True, f"Server '{s.name}' was stopped: started it")
            except Fail as e:
                add(False, f"Server '{s.name}' won't start", str(e), f"mc -s {s.name} crash")

    # 3. share mode
    if on_step:
        on_step("Checking local share mode...")
    try:
        note = share.bonjour_ensure()
        if note:
            add(True, "Local name", note)
        mode = share.mode()
        for s in every:
            if s.up() and share.needs_restart(s):
                add(None, f"'{s.name}' needs a restart for {mode} mode", "", f"mc -s {s.name} restart")
    except Exception as e:                                 # noqa: BLE001 - a missing dns-sd or a busy Docker must not stop the rest
        add(None, "Share mode", f"couldn't be checked: {type(e).__name__}: {e}")

    # 4. the internet path
    if on_step:
        on_step("Checking internet path (VPN)...")
    if vpn.enabled() and not vpn_wanted:
        add(True, "Internet play (VPN) is stopped", "It was stopped with 'mc vpn stop'. Turn on: mc vpn start")
    elif vpn_wanted and docker_ok:
        hops, actions = vpn.fix(start_servers=False, say=say)
        for a in actions:
            add(not a.startswith("could not"), "Did: " + a)       # a repair that failed is not a success
        bad = [h for h in hops if h.ok is False and not h.what.startswith("Joining")]
        if bad:
            steps.extend(bad)
            if hint := vpn.fix_hint(hops):
                add(False, "The internet path is still broken", hint)
        else:
            addr = vpn.public_address(live=True)
            add(True, "The internet path: every hop answers", addr or "")
            _signin(add)
    elif not vpn.enabled():
        add(True, "Internet play is off", "friends on your Wi-Fi can still join (mc vpn setup turns it on)")

    # 5. voice chat
    if on_step:
        on_step("Checking voice chat configurations...")
    for s in voice.servers_using_voice():
        if s.owner() == "mcserve":
            add(None, f"Voice chat on '{s.name}'", "skipped: the world is running under mcserve")
            continue
        try:
            done = voice.maintain(s, log=lambda m: None, settle=0)     # an explicit repair: restart now if nobody is on
        except Exception as e:                             # noqa: BLE001
            add(None, f"Voice chat on '{s.name}'", f"couldn't be updated: {type(e).__name__}: {e}")
            continue
        route = "through the internet address" if voice.route(s) == "vpn" else "straight to this Mac"
        add(True, f"Voice chat on '{s.name}': audio goes {route}", done)

    # 6. mods
    if on_step:
        on_step("Checking mod health with doctor...")
    for s in every:
        if s.name in handled:
            continue
        try:
            bad = moddoctor.problems(moddoctor.check(s))
        except Exception:                                  # noqa: BLE001 - a jar that can't be read isn't a reason to stop
            continue
        if bad:
            add(None, f"'{s.name}': {len(bad)} mod problem(s)", bad[0].message, f"mc -s {s.name} mods doctor")
    return steps


def _signin(add):
    """Can Minecraft sign in through the Docker VPN's proxy (the launcher's route on a Wi-Fi that blocks Microsoft)? Needs the
    five hosts signing in uses; `network.auth_checks` probes them (a few seconds when something is blocked)."""
    try:
        # only the proxy route, only the five sign-in hosts, and patiently: the tunnel is usually seconds old here
        checks = network.auth_checks(probe_fn=network.patient_probe, hosts=network.SIGNIN_HOSTS, direct=False)
    except Exception as e:                                  # noqa: BLE001 - a probe must never stop the repair
        return add(None, "Minecraft sign-in", f"couldn't be checked: {type(e).__name__}: {e}")
    proxied = [c for c in checks if c.group.endswith("through the Docker VPN proxy")
               and any(h in c.message for h in network.SIGNIN_HOSTS)]
    if not proxied:
        return add(None, "Minecraft sign-in through the launcher proxy", "not measured: the sign-in proxy isn't answering", "mc vpn proxy")
    blocked = [c for c in proxied if not c.good]
    if blocked:
        shown = "; ".join(c.message for c in blocked[:3]) + ("; ..." if len(blocked) > 3 else "")
        return add(False, "Minecraft sign-in through the launcher proxy",
                   f"{len(blocked)} of {len(proxied)} sign-in hosts didn't answer, even after a second try: {shown}",
                   "wait a minute and run: mc fix   (still failing: mc vpn logs vpn, and the launcher's proxy settings: mc vpn proxy)")
    return add(True, "Minecraft sign-in through the launcher proxy", "all the sign-in hosts answer (settings for the launcher: mc vpn proxy)")
