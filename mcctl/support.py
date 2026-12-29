"""One-paste diagnostics for bug reports: versions, servers, health checks, recent events and log tails, secrets stripped."""
import platform as pyplatform
import sys
from datetime import datetime

from . import core, events, game, health, network
from .core import ROOT, all_servers
from .redact import REDACTIONS, redact  # noqa: F401  (moved to redact.py; support.redact is still the name callers use)


def bundle(log_lines=40):
    out = [f"mc diagnostics | {datetime.now():%Y-%m-%d %H:%M}",
           f"python {sys.version.split()[0]} | {pyplatform.platform()}", f"folder: {ROOT}", ""]
    out.append("== Servers ==")
    servers = all_servers()
    for s in servers:
        inst = s.inst
        out.append(f"{s.name}: Minecraft {inst.mc_version} {inst.loader} | {inst.runtime} | port {s.port} | "
                   f"{inst.ram_gb} GB | {s.state()}")
    out += ["", "== System =="]
    try:
        out += health.sysinfo_lines(servers)
    except Exception as e:                            # noqa: BLE001 - a diagnostics bundle must never fail because a part did
        out.append(f"(system info failed: {type(e).__name__}: {e})")
    out += ["", "== Health check =="]
    try:
        for c in network.doctor(servers):
            out.append(f"[{'ok' if c.good else '!!'}] {c.group}: {c.message}" + (f"  -> {c.fix}" if c.fix else ""))
    except Exception as e:                            # a diagnostics bundle must never fail because a check did
        out.append(f"(health check failed: {type(e).__name__}: {e})")
    out += ["", "== Tool log (logs/mc.log, newest last) =="]
    try:
        out += game.tail_text(core.LOG_FILE, 32 * 1024).splitlines()[-log_lines:]
    except OSError:
        out.append("(no tool log yet)")
    out += ["", "== Recent events =="]
    for e in events.recent(25):
        out.append(f"{datetime.fromtimestamp(e['ts']):%d %b %H:%M:%S}  {e.get('server') or '-':<10} {e['kind']:<8} {e['text']}")
    for s in servers:
        out += ["", f"== Last log lines: {s.name} =="]
        if s.log_path.exists():
            out += game.tail_text(s.log_path, 64 * 1024).splitlines()[-log_lines:]
        else:
            out.append("(no log yet)")
    return redact("\n".join(out))
