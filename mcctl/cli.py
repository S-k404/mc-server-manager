"""`mc` command line (Typer + Rich). Running `mc` with no command opens the dashboard."""
import os
import sys
from typing import List, Optional

import typer
import typer.core
from rich.console import Console
from rich.markup import escape
from rich.progress import ProgressColumn
from rich.table import Table
from rich.text import Text

from . import admin_actions, alerts, backups, cat, chat, curseforge, errlog, health, worlds, resourcepack, share as sharing, support, container, core, countdown, datapacks, events, game, llm, loaders, metrics, modconfig, moddoctor, modmeta, modnotes, moderation, mods, network, platform, players, pregen, provision, repair, servers, settings_schema, tune, voice, vpn
from . import speedtest as speed
from .core import TMUX, Fail, all_servers, default_server_name, die, get_server, session_names, tmux_env
from .resources import Sampler, fmt_uptime

console = Console(highlight=False)
# `[ok]` and `[x]` would be read as Rich markup tags and vanish: escape them
GOOD = "[green]" + escape("[ok]") + "[/]"
FAIL = "[red]" + escape("[x]") + "[/]"
OK, BAD = escape("[ok]"), escape("[x]")
STATE = {"target": None}


class CircleProgressColumn(ProgressColumn):
    """Circular progress indicator (Unicode escapes for ASCII compliance): \u25cb \u25d4 \u25d1 \u25d5 \u25cf."""
    CIRCLES = ("\u25cb", "\u25d4", "\u25d1", "\u25d5", "\u25cf")

    def render(self, task) -> Text:
        if task.total is None:
            frames = ("\u25d0", "\u25d3", "\u25d1", "\u25d2")
            frame = frames[int((task.completed or 0) * 4) % len(frames)]
            return Text(f"{frame} ", style="bold cyan")
        pct = max(0.0, min(100.0, task.percentage or 0.0))
        idx = min(len(self.CIRCLES) - 1, int(pct / 100 * (len(self.CIRCLES) - 1)))
        color = "green" if pct >= 100 else ("cyan" if pct >= 50 else "bright_blue")
        return Text(f"{self.CIRCLES[idx]} ", style=f"bold {color}")


def circle_status(msg: str):
    """Animated circular progress spinner for interactive command execution."""
    return console.status(f"[bold cyan]{msg}[/]", spinner="circleQuarters", spinner_style="bold cyan")


class RichReporter(core.Reporter):
    # messages are plain text (jar names have [brackets], error texts quote things): only the mark in front is markup
    def __init__(self):
        self._progress = None
        self._task_id = None
        self._batch = False

    def _stop_progress(self):
        if self._progress is not None:
            try:
                self._progress.stop()
            except Exception:
                pass
            self._progress = None
            self._task_id = None
            self._batch = False

    def ok(self, msg):
        if self._batch and self._progress is not None:
            self._progress.console.print(f"{GOOD} {escape(str(msg))}")
        else:
            self._stop_progress()
            console.print(f"{GOOD} {escape(str(msg))}")

    def warn(self, msg):
        if self._batch and self._progress is not None:
            self._progress.console.print(f"[yellow]![/] {escape(str(msg))}")
        else:
            self._stop_progress()
            console.print(f"[yellow]![/] {escape(str(msg))}")

    def info(self, msg):
        if self._batch and self._progress is not None:
            self._progress.console.print(msg, markup=False)
        else:
            self._stop_progress()
            console.print(msg, markup=False)

    def heading(self, msg):
        if self._batch and self._progress is not None:
            self._progress.console.print(f"[bold cyan]{escape(str(msg))}[/]")
        else:
            self._stop_progress()
            console.print(f"[bold cyan]{escape(str(msg))}[/]")

    def progress(self, msg):
        if self._batch and self._progress is not None and self._task_id is not None:
            smsg = str(msg).strip()
            if smsg == ".":
                self._progress.refresh()
            elif smsg:
                self._progress.update(self._task_id, status=smsg)
                self._progress.refresh()
            return
        self._stop_progress()
        console.print(msg, end="", markup=False)
        try:
            if hasattr(console.file, "flush"):
                console.file.flush()
        except Exception:
            pass

    def batch_start(self, description: str, total: int, status: str = ""):
        if not console.is_terminal:
            return None
        self._stop_progress()
        from rich.progress import (
            BarColumn,
            Progress,
            SpinnerColumn,
            TextColumn,
        )
        self._progress = Progress(
            SpinnerColumn("circleQuarters", style="bold cyan"),
            CircleProgressColumn(),
            TextColumn("[bold cyan]{task.description}[/]"),
            BarColumn(bar_width=25, complete_style="bold cyan", finished_style="bold green"),
            TextColumn("[bold cyan]{task.completed:.0f}/{task.total:.0f}[/]"),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            TextColumn("[dim]- {task.fields[status]}[/]"),
            console=console,
            transient=False,
        )
        self._progress.start()
        self._batch = True
        self._task_id = self._progress.add_task(description, total=total, status=status)
        return self._progress

    def batch_update(self, completed: Optional[int] = None, advance: Optional[int] = None, total: Optional[int] = None, status: Optional[str] = None):
        if self._progress is not None and self._task_id is not None:
            kw = {}
            if completed is not None:
                kw["completed"] = completed
            if advance is not None:
                kw["advance"] = advance
            if total is not None:
                kw["total"] = total
            if status is not None:
                kw["status"] = status
            self._progress.update(self._task_id, **kw)
            self._progress.refresh()

    def batch_print(self, renderable):
        if self._batch and self._progress is not None:
            self._progress.console.print(renderable)
        else:
            console.print(renderable)

    def batch_finish(self, status: str = "Done"):
        if self._progress is not None and self._task_id is not None:
            self._progress.update(self._task_id, status=status)
            self._progress.refresh()
            self._progress.stop()
            self._progress = None
            self._task_id = None
            self._batch = False

    def download_start(self, name, total=None):
        if not console.is_terminal:
            return
        if self._progress is None:
            from rich.progress import (
                BarColumn,
                DownloadColumn,
                Progress,
                SpinnerColumn,
                TextColumn,
                TimeRemainingColumn,
                TransferSpeedColumn,
            )
            self._progress = Progress(
                SpinnerColumn("circleQuarters", style="bold cyan"),
                CircleProgressColumn(),
                TextColumn("[bold cyan]{task.description}[/]"),
                BarColumn(bar_width=25, complete_style="bold cyan", finished_style="bold green"),
                "[progress.percentage]{task.percentage:>3.0f}%",
                DownloadColumn(),
                TransferSpeedColumn(),
                TimeRemainingColumn(),
                console=console,
                transient=True,
            )
            self._progress.start()
        self._task_id = self._progress.add_task(f"{name}", total=total)

    def download_progress(self, name, got, total=None):
        if self._progress is not None and self._task_id is not None:
            self._progress.update(self._task_id, completed=got, total=total)

    def download_finish(self, name):
        self._stop_progress()


core.set_reporter(RichReporter())


def complete_servers(incomplete: str):
    return [s.name for s in all_servers() if s.name.startswith(incomplete)] + (["all"] if "all".startswith(incomplete) else [])


def completer(fn):
    """A shell-completion function that answers fast and can never fail: it returns what `fn()` lists that starts with what was typed,
    or nothing at all if anything goes wrong (a missing server, a broken file). It reads files only; it never starts a server."""
    def complete(incomplete: str):
        try:
            return sorted({x for x in fn() if x.lower().startswith(incomplete.lower())})[:200]
        except Exception:                              # noqa: BLE001 - a Tab press must never print a traceback
            return []
    return complete


def _completion_servers():
    """The server(s) a completion is about: MC_SERVER, else the default one, else every server."""
    name = os.environ.get("MC_SERVER") or default_server_name()
    chosen = [s for s in all_servers() if s.name == name]
    return chosen or all_servers()


@completer
def complete_players():
    return [n for s in _completion_servers() for n in players.known_names(s).values()]


@completer
def complete_backups():
    return [p.name for s in _completion_servers() for p in backups.list_backups(s)]


@completer
def complete_mods():
    out = []
    for s in _completion_servers():
        entries, manual = mods.read_lock(s)
        out += [e.slug for e in entries.values()] + [m.removesuffix(".jar") for m in manual]
    return out


@completer
def complete_actions():
    return list(admin_actions.BY_KEY)


@completer
def complete_disabled_mods():
    return [f.removesuffix(".jar.disabled") for s in _completion_servers() for f in mods.disabled_files(s)]


@completer
def complete_datapacks():
    return [d["name"] for s in _completion_servers() for d in datapacks.installed(s)]


@completer
def complete_settings():
    return list(settings_schema.BY_KEY)


@completer
def complete_remotes():
    from . import remote
    return list(remote.load())


@completer
def complete_commands():
    import typer.main
    root = typer.main.get_command(app)
    return [name for name, c in root.commands.items() if not getattr(c, "hidden", False)]


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty()


def pick_one(title, items, describe=str, otherwise="Give it as an argument."):
    """Choose one of `items` from a numbered list. Only in an interactive terminal: in a pipe or a script nobody can answer, so it
    stops with `otherwise` (today's behaviour) instead of waiting forever."""
    items = list(items)
    if not interactive():
        die(otherwise)
    if not items:
        die(f"There is nothing to choose from. {otherwise}")
    console.print(Text(title), style="bold cyan")
    for i, item in enumerate(items, 1):
        console.print(Text(f"{i:>3}. {describe(item)}"), soft_wrap=True)
    n = typer.prompt("Which one (number)", type=int)
    if not 1 <= n <= len(items):
        die("That number isn't in the list.")
    return items[n - 1]


app = typer.Typer(add_completion=True, no_args_is_help=False, rich_markup_mode="rich",
                  pretty_exceptions_enable=False, context_settings={"help_option_names": ["-h", "--help"]},
                  help="Manage your Minecraft servers. Run [bold]mc[/] alone for the dashboard.")


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context,
         server: Optional[str] = typer.Option(None, "-s", "--server", help="Server to act on (name, a,b, or all).",
                                              autocompletion=complete_servers)):
    platform.enable_vt_console()
    STATE["target"] = server
    if ctx.invoked_subcommand is None:
        dash()
    elif ctx.invoked_subcommand in CAT_AFTER:
        ctx.call_on_close(lambda: cat.maybe(console, ctx.invoked_subcommand))


CAT_AFTER = set(cat.COMMAND_MOODS)         # the commands that sometimes end with a cat, and (cat.py) what that cat feels


# ---------- target resolution ----------
def targets(many=False):
    target = STATE["target"] or os.environ.get("MC_SERVER") or default_server_name()
    if target is None:
        names = ", ".join(s.name for s in all_servers())
        die(f"Which server? Add -s <name> or set a default with `mc use <name>`. Servers: {names}"
            if names else "No servers yet. Create one: mc create")
    if target == "all" or "," in target:
        if not many:
            die("That command works on one server at a time; use -s <name>.")
        return all_servers() if target == "all" else [get_server(n) for n in target.split(",")]
    return [get_server(target)]


def one():
    return targets()[0]


def each(fn, many=True):
    for i, s in enumerate(targets(many)):
        if i:
            console.print()
        fn(s)


STATE_STYLE = {"running": "green", "starting": "yellow", "stopped": "dim", "crashed": "red"}


def state_text(state):
    return f"[{STATE_STYLE.get(state, 'white')}]{state}[/]"


# ---------- servers ----------
@app.command("servers")
def servers_cmd(names: bool = typer.Option(False, "--names", hidden=True)):
    """List all servers with version, port, RAM, state and players."""
    all_ = all_servers()
    if names:
        print("\n".join(s.name for s in all_))
        return
    if not all_:
        return console.print("No servers yet. Create one: [bold]mc create[/]")
    default = default_server_name()
    sessions = session_names()
    t = Table(box=None, header_style="bold cyan", pad_edge=False)
    for col in ("", "NAME", "VERSION", "PORT", "RAM", "STATE", "PLAYERS"):
        t.add_column(col)
    for s in all_:
        st = s.state(sessions=sessions)
        note = {"mcserve": " [dim]managed by mcserve[/]", "elsewhere": " [dim]outside mc's tmux[/]"}.get(s.owner(sessions), "")
        count = "-"
        if st == "running":
            count = str(len(players.online(s)))
        t.add_row("[cyan]*[/]" if s.name == default else "", s.name + (" [dim](docker)[/]" if s.docker else ""),
                  s.label, str(s.port),
                  f"{s.inst.ram_gb}G", state_text(st) + note,
                  count)
    console.print(t)
    if len(all_) > 1:
        console.print("\n[dim]* = default. Change with `mc use <name>`, or add -s <name> to any command.[/]")


app.command("ls", hidden=True)(servers_cmd)


@app.command()
def use(name: Optional[str] = typer.Argument(None, autocompletion=complete_servers)):
    """Pick the default server."""
    if name is None:
        name = pick_one("Servers", all_servers(), lambda s: f"{s.name}  ({s.label}, {s.state()})", "Give a server name: mc use NAME").name
    servers.use(name)


@app.command()
def create(name: Optional[str] = typer.Argument(None),
           version: Optional[str] = typer.Option(None, help="Minecraft version (default: latest). List: mc versions"),
           loader: str = typer.Option("fabric", help="fabric, quilt, neoforge, forge, paper or vanilla. List: mc loaders"),
           port: Optional[int] = typer.Option(None), ram: int = typer.Option(4, help="Max RAM in GB."),
           offline: Optional[bool] = typer.Option(None, "--offline/--online", help="Allow offline (cracked) accounts."),
           whitelist: bool = typer.Option(True, "--whitelist/--no-whitelist"),
           mrpack: Optional[str] = typer.Option(None, help="Build from a Modrinth modpack (.mrpack file or slug)."),
           world_name: Optional[str] = typer.Option(None, "--world-name", help="Folder / name of the world (default: world)."),
           seed: Optional[str] = typer.Option(None, help="World seed."),
           motd: Optional[str] = typer.Option(None, help="Name shown in the multiplayer list."),
           difficulty: Optional[str] = typer.Option(None, help="peaceful, easy, normal or hard."),
           gamemode: Optional[str] = typer.Option(None, help="survival, creative, adventure or spectator."),
           max_players: Optional[int] = typer.Option(None, "--max-players"),
           view_distance: Optional[int] = typer.Option(None, "--view-distance"),
           hardcore: Optional[bool] = typer.Option(None, "--hardcore/--no-hardcore"),
           gc: str = typer.Option("g1", help="Garbage collector: g1 (tuned, default) or zgc (near-zero pauses, more memory)."),
           docker: bool = typer.Option(False, "--docker", help="Run it in a container instead of on this Mac.")):
    """Create a new server (asks questions if you leave things out)."""
    if mrpack:
        if name is None:
            name = typer.prompt("Name for the modpack server")
        from . import upgrade
        with circle_status(f"Building server '{name}' from modpack '{mrpack}'..."):
            s = upgrade.create_from_mrpack(name, mrpack, port, ram if ram != 4 else None, bool(offline))
        console.print(f"  Start it: [bold]mc -s {s.name} start[/]")
        return
    if name is None:
        console.print("[bold cyan]New server[/]  (press Enter to accept the [default])")
        name = typer.prompt("Name (e.g. survival)")
        latest = provision.latest_release()
        version = typer.prompt("Minecraft version (mc versions lists them)", default=version or latest)
        version = None if version == latest else version
        ok_loaders = provision.compatible_loaders(version or latest)
        console.print("  Loaders for this version: " + ", ".join(
            f"[bold]{k}[/] ({loaders.get(k).label})" for k in ok_loaders))
        loader = typer.prompt("Loader", default=loader if loader in ok_loaders else ok_loaders[0])
        ram = typer.prompt("Max RAM in GB", default=ram, type=int)
        if offline is None:
            offline = typer.confirm("Allow offline (non-Mojang) accounts?", default=True)
        if world_name is None:
            world_name = typer.prompt("World name", default="world")
    props = {"motd": motd, "difficulty": difficulty, "gamemode": gamemode, "max-players": max_players,
             "view-distance": view_distance, "level-seed": seed,
             "hardcore": None if hardcore is None else str(hardcore).lower()}
    s = servers.create(name, version, loader, port, ram, bool(offline), whitelist, props=props,
                       world_name=None if world_name == "world" else world_name, gc=gc,
                       runtime="docker" if docker else "native")
    console.print(f"  Start it: [bold]mc -s {s.name} start[/]    Make it default: [bold]mc use {s.name}[/]")


@app.command()
def versions(snapshots: bool = typer.Option(False, "--snapshots", help="Include snapshots and release candidates."),
             loader: Optional[str] = typer.Option(None, help="Only versions this loader supports."),
             count: int = typer.Option(25, "-n", help="How many to show.")):
    """Minecraft versions you can create a server on (newest first), with the loaders that support each."""
    if loader and loader not in loaders.KEYS:
        raise typer.BadParameter(f"loader must be one of: {', '.join(loaders.KEYS)}")
    if console.is_terminal:
        with circle_status("Fetching Minecraft versions..."):
            sup = provision.supported_versions(loader) if loader else None
            shown = [v for v in provision.release_versions(snapshots) if sup is None or v in sup][:count]
    else:
        sup = provision.supported_versions(loader) if loader else None
        shown = [v for v in provision.release_versions(snapshots) if sup is None or v in sup][:count]
    t = Table(box=None, header_style="bold cyan")
    t.add_column("VERSION")
    t.add_column("LOADERS")
    for v in shown:
        t.add_row(v, ", ".join(provision.compatible_loaders(v)))
    console.print(t)
    console.print("[dim]Create one: mc create <name> --version <version> --loader <loader>[/]")


@app.command("loaders")
def loaders_cmd():
    """What you can run: Fabric, Quilt, NeoForge, Forge, Paper or vanilla, and what each is for."""
    t = Table(box=None, header_style="bold cyan")
    for col in ("LOADER", "ADD-ONS", "WHAT IT IS"):
        t.add_column(col)
    for k, info_ in loaders.LOADERS.items():
        t.add_row(k, info_.content or "none", info_.blurb)
    console.print(t)


@app.command()
def rename(new: str = typer.Argument(..., help="New server name (lowercase letters, numbers, - and _)."),
           yes: bool = typer.Option(False, "--yes", "-y")):
    """Rename the selected server (its folder, backups and settings move with it). Stop it first."""
    s = one()
    if not yes:
        typer.confirm(f"Rename '{s.name}' to '{new}'?", abort=True)
    servers.rename(s.name, new)


@app.command()
def clone(source: str = typer.Argument(..., autocompletion=complete_servers), new: str = typer.Argument(...),
          port: Optional[int] = None, with_world: bool = typer.Option(False, "--with-world")):
    """Copy a server's mods and settings into a new server."""
    if console.is_terminal:
        with circle_status(f"Cloning '{source}' to '{new}'..."):
            servers.clone(source, new, port, with_world)
    else:
        servers.clone(source, new, port, with_world)


@app.command()
def delete(name: str = typer.Argument(..., autocompletion=complete_servers),
           yes: bool = typer.Option(False, "--yes", "-y")):
    """Move a server into backups/ (never erased)."""
    if not yes:
        typer.confirm(f"Move '{name}' and its world into backups/?", abort=True)
    if console.is_terminal:
        with circle_status(f"Moving '{name}' to backups..."):
            servers.delete(name)
    else:
        servers.delete(name)


# ---------- run ----------
def which_arg():
    return typer.Argument(None, metavar="[SERVER|all]", autocompletion=complete_servers,
                          help="A server name, a,b or all (same as -s). Default: the current server.")


def pick(which):
    if which:
        STATE["target"] = which


def skip_mcserve(chosen):
    """A command run on several servers (mc stop all, mc down...) leaves out the worlds mcserve runs, with a note, instead of failing
    on them. One server asked for by name still gets the refusal from servers.start/stop/kill."""
    if len(chosen) < 2:
        return chosen
    keep = []
    for s in chosen:
        if s.owner() == "mcserve":
            console.print(f"[dim]Skipped '{s.name}': it is running under mcserve; stop it from the mcserve portal.[/]")
        else:
            keep.append(s)
    return keep


def start_each(chosen, **kw):
    """Start every server in `chosen`; one that won't start doesn't keep the others from starting. Returns the failures as sentences."""
    failed = []
    chosen = skip_mcserve(chosen)
    n = len(chosen)
    use_progress = console.is_terminal and (n > 1 or (n == 1 and not chosen[0].up()))
    reporter = core._reporter

    if use_progress and hasattr(reporter, "batch_start"):
        desc = "Starting servers" if n > 1 else f"Starting '{chosen[0].name}'"
        init_status = f"Starting '{chosen[0].name}'..."
        reporter.batch_start(desc, total=n, status=init_status)
        try:
            for i, s in enumerate(chosen):
                next_desc = f"Starting '{chosen[i + 1].name}'..." if i + 1 < n else "Finalizing..."
                reporter.batch_update(status=f"Starting '{s.name}'...")
                try:
                    servers.start(s, **kw)
                except Fail as e:
                    failed.append(f"{s.name}: {e}")
                    reporter.batch_print(Text("[x] " + failed[-1], style="red"))
                reporter.batch_update(completed=i + 1, status=next_desc)
        finally:
            end_status = "All servers started." if not failed else "Started with errors."
            reporter.batch_finish(status=end_status)
        return failed

    for i, s in enumerate(chosen):
        if i:
            console.print()
        try:
            servers.start(s, **kw)
        except Fail as e:
            failed.append(f"{s.name}: {e}")
            console.print(Text("[x] " + failed[-1], style="red"))
    return failed


@app.command()
def start(which: Optional[str] = which_arg(),
          force_mods: bool = typer.Option(False, "--force-mods", help="Start even if mod doctor finds blocking mod problems.")):
    """Start the server (several can run at once): mc start, mc start all."""
    pick(which)
    chosen = targets(True)
    kw = {"force_mods": True} if force_mods else {}
    failed = start_each(chosen, **kw)
    if len(chosen) == 1 and not failed:
        info()
    if failed:
        die("Not everything started. " + " | ".join(failed))


def stop_each(chosen, **kw):
    """Stop every server in `chosen`; one that won't stop doesn't keep the others running. Returns the failures as sentences."""
    failed = []
    chosen = skip_mcserve(chosen)
    if not kw.get("force"):
        kw.pop("force", None)                      # only said when asked for: servers.stop(s) stays the call it always was

    n = len(chosen)
    use_progress = console.is_terminal and (n > 1 or (n == 1 and chosen[0].up()))
    reporter = core._reporter

    if use_progress and hasattr(reporter, "batch_start"):
        desc = "Stopping servers" if n > 1 else f"Stopping '{chosen[0].name}'"
        init_status = f"Stopping '{chosen[0].name}'..."
        reporter.batch_start(desc, total=n, status=init_status)
        try:
            for i, s in enumerate(chosen):
                next_desc = f"Stopping '{chosen[i + 1].name}'..." if i + 1 < n else "Finalizing..."
                reporter.batch_update(status=f"Stopping '{s.name}'...")
                try:
                    servers.stop(s, **kw)
                except Fail as e:
                    failed.append(f"{s.name}: {e}")
                    reporter.batch_print(Text("[x] " + failed[-1], style="red"))
                reporter.batch_update(completed=i + 1, status=next_desc)
        finally:
            end_status = "All servers stopped." if not failed else "Stopped with errors."
            reporter.batch_finish(status=end_status)
        return failed

    for i, s in enumerate(chosen):
        if i:
            console.print()
        try:
            servers.stop(s, **kw)
        except Fail as e:
            failed.append(f"{s.name}: {e}")
            console.print(Text("[x] " + failed[-1], style="red"))
    return failed


FORCE_HELP = "If a server has not stopped after 2 minutes, force-stop it instead of giving up."


@app.command()
def stop(which: Optional[str] = which_arg(),
         no_backup: bool = typer.Option(False, "--no-backup", help="Skip the auto-backup."),
         force: bool = typer.Option(False, "--force", "-f", help=FORCE_HELP),
         in_: Optional[str] = typer.Option(None, "--in", help="Warn players and stop after a delay: 30s, 5m, 1h.")):
    """Stop and save: mc stop, mc stop all. One that won't stop doesn't keep the others running; add --force to kill it after 2 minutes."""
    pick(which)
    if in_:
        return each(lambda s: countdown.schedule(s, "stop", in_))
    failed = stop_each(targets(True), backup=False if no_backup else None, force=force)
    if failed:
        die("Not everything stopped. " + " | ".join(failed))


def restart_each(chosen):
    """Restart every server in `chosen`; one that won't restart doesn't keep the others from restarting. Returns the failures as sentences."""
    failed = []
    chosen = skip_mcserve(chosen)
    n = len(chosen)
    use_progress = console.is_terminal and (n > 1 or (n == 1 and chosen[0].up()))
    reporter = core._reporter

    if use_progress and hasattr(reporter, "batch_start"):
        desc = "Restarting servers" if n > 1 else f"Restarting '{chosen[0].name}'"
        init_status = f"Restarting '{chosen[0].name}'..."
        reporter.batch_start(desc, total=n, status=init_status)
        try:
            for i, s in enumerate(chosen):
                next_desc = f"Restarting '{chosen[i + 1].name}'..." if i + 1 < n else "Finalizing..."
                reporter.batch_update(status=f"Restarting '{s.name}'...")
                try:
                    servers.restart(s)
                except Fail as e:
                    failed.append(f"{s.name}: {e}")
                    reporter.batch_print(Text("[x] " + failed[-1], style="red"))
                reporter.batch_update(completed=i + 1, status=next_desc)
        finally:
            end_status = "All servers restarted." if not failed else "Restarted with errors."
            reporter.batch_finish(status=end_status)
        return failed

    for i, s in enumerate(chosen):
        if i:
            console.print()
        try:
            servers.restart(s)
        except Fail as e:
            failed.append(f"{s.name}: {e}")
            console.print(Text("[x] " + failed[-1], style="red"))
    return failed


@app.command()
def restart(which: Optional[str] = which_arg(),
            in_: Optional[str] = typer.Option(None, "--in", help="Warn players and restart after a delay: 30s, 5m, 1h.")):
    """Stop then start: mc restart, mc restart all."""
    pick(which)
    if in_:
        return each(lambda s: countdown.schedule(s, "restart", in_))
    failed = restart_each(targets(True))
    if failed:
        die("Not everything restarted. " + " | ".join(failed))


@app.command("cancel")
def cancel_cmd():
    """Cancel a restart/stop countdown (mc restart --in 5m)."""
    each(countdown.cancel)


@app.command("_countdown", hidden=True)
def countdown_run(name: str, plan_id: str):
    """(internal) Runs a countdown started by `mc restart --in`."""
    countdown.run(get_server(name), plan_id)


@app.command()
def kill(which: Optional[str] = which_arg(), yes: bool = typer.Option(False, "--yes", "-y")):
    """Force-stop a frozen server (loses progress since the last autosave): mc kill, mc kill all."""
    pick(which)
    for s in skip_mcserve(targets(True)):
        if not yes:
            typer.confirm(f"Force-stop '{s.name}'?", abort=True)
        servers.kill(s)


@app.command()
def status():
    """State, players, mods and settings at a glance."""
    def show(s):
        inst = s.inst
        st = s.state()
        managed = " [dim](managed by mcserve)[/]" if s.owner() == "mcserve" else ""
        console.print(f"[bold cyan]{s.name}[/]  {s.label} | port {s.port} | {inst.ram_gb} GB | {state_text(st)}{managed}")
        if st == "running":
            on = players.online(s)
            console.print(f"  players: {len(on)} online" + (f" ({', '.join(on)})" if on else ""))
        if st == "crashed":
            console.print(f"  [red]{servers.crash_summary(s)['headline']}[/]")
        n = len(list(s.mods_dir.glob('*.jar'))) if s.mods_dir.exists() else 0
        flags = [f"{n} mods", "whitelist " + ("on" if s.prop("white-list") == "true" else "off"),
                 "offline accounts OK" if s.prop("online-mode") == "false" else "paid accounts only"]
        if inst.autostart: flags.append("autostart")
        if inst.keep_alive: flags.append("keep-alive")
        if inst.idle_stop: flags.append(f"stops after {inst.idle_stop} min empty")
        if inst.autobackup: flags.append("backup on stop")
        console.print("  " + " | ".join(flags))
    each(show)
    console.print("[dim]Tip: run [bold]mc[/bold] alone for the live screen: status, console, files, game and network together.[/]")


@app.command()
def info():
    """Addresses players use to join (what your share mode allows: see mc share mode)."""
    s = one()
    a = network.display_address(s)
    console.print(f"[bold cyan]Join '{s.name}'[/]\n  This Mac:   {a['this_mac']}")
    if a["wifi"]:
        reach = core.port_open(platform.lan_ip(), s.port) if s.accepting() and not platform.vpn_active() else None
        note = "" if reach is None else ("  [green](reachable)[/]" if reach else "  [yellow](not reachable: see mc doctor)[/]")
        console.print(f"  Same Wi-Fi: {a['wifi']}{note}")
    elif a["note"]:
        console.print(f"  Same Wi-Fi: [dim]{a['note']}[/]")
    if a["internet"]:
        console.print(f"  From anywhere: {a['internet']}")


def _windows_console_attach(s):
    import threading

    console.print(f"Opening '{s.name}' console (Windows runner). Type commands; Ctrl-C or empty EOF exits.")
    if s.log_path.exists():
        platform.tail_file(s.log_path, lines=25, follow=False)
    stop_flag = threading.Event()

    def _follow():
        import time

        pos = s.log_path.stat().st_size if s.log_path.exists() else 0
        while not stop_flag.is_set():
            if s.log_path.exists():
                size = s.log_path.stat().st_size
                if size < pos:
                    pos = 0
                if size > pos:
                    with s.log_path.open("r", encoding="utf-8", errors="replace") as f:
                        f.seek(pos)
                        chunk = f.read()
                        pos += len(chunk.encode("utf-8", errors="replace"))
                    sys.stdout.write(chunk)
                    sys.stdout.flush()
            time.sleep(0.25)

    t = threading.Thread(target=_follow, daemon=True)
    t.start()
    try:
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            cmd = line.rstrip("\r\n")
            if cmd:
                s.send(cmd)
    except KeyboardInterrupt:
        pass
    finally:
        stop_flag.set()


@app.command("console")
def console_cmd():
    """Live server console (type commands; Ctrl-b then d to leave it running). Only the chat: mc chat. Everything at once: mc."""
    s = one()
    if not s.up():
        die(f"'{s.name}' is not running.  (Tip: `mc` opens the live screen, which also lets you start it.)")
    if s.owner() == "mcserve":
        die(f"'{s.name}' runs under mcserve, so its console is in the mcserve portal. "
            f"One command at a time still works: mc -s {s.name} cmd list")
    where = s.elsewhere()
    if where:
        die(f"{where} One command at a time still works: mc -s {s.name} cmd list")
    console.print("[dim]Tip: plain [bold]mc[/bold] shows this console next to live status, players, files and more.[/]")
    if s.docker:
        console.print(f"Opening '{s.name}' console (Docker). Type commands; leave it running with [bold]Ctrl-c[/].")
        console.print(core.dk_tail(s), markup=False)
        path = container.docker_path()
        if platform.IS_WIN:
            import subprocess
            raise typer.Exit(subprocess.call([path, "attach", "--sig-proxy=false", s.container]))
        os.execv(path, [path, "attach", "--sig-proxy=false", s.container])
    if platform.IS_WIN:
        return _windows_console_attach(s)
    keys = "Ctrl-b, Ctrl-b, then d" if os.environ.get("TMUX") else "Ctrl-b then d"      # inside another tmux the first goes to it
    console.print(f"Opening '{s.name}' console. Leave it running with [bold]{keys}[/].")
    os.execve(TMUX, [TMUX, "attach", "-t", f"={s.session}"], tmux_env())


@app.command("runtime")
def runtime_cmd(where: Optional[str] = typer.Argument(None, metavar="[native|docker]")):
    """Show or change where a server runs: natively (tmux) or in a Docker container. Same folder either way."""
    s = one()
    if where is None:
        return console.print(f"'{s.name}' runs: [bold]{s.runtime}[/]"
                             + (f"  (container {s.container})" if s.docker else ""))
    settings_schema.apply(s, "runtime", where)


@app.command()
def logs(lines: int = typer.Argument(40), follow: bool = typer.Option(False, "-f", "--follow")):
    """Show the server log."""
    s = one()
    if not s.log_path.exists():
        die("No log yet.")
    if platform.IS_WIN or not os.path.exists("/usr/bin/tail"):
        platform.tail_file(s.log_path, lines=lines, follow=follow)
        return
    args = ["tail", "-n", str(lines)] + (["-f"] if follow else []) + [str(s.log_path)]
    os.execv("/usr/bin/tail", args)


@app.command("cracked")
def cracked_cmd(state: Optional[str] = typer.Argument(None, metavar="[on|off]"),
                insecure: bool = typer.Option(False, "--insecure", help="Allow it on a server without a login mod (unsafe)."),
                no_migrate: bool = typer.Option(False, "--no-migrate", help="Don't move players' saved data to their new IDs."),
                dry_run: bool = typer.Option(False, "--dry-run", help="Only show what would move; change nothing.")):
    """Let non-Mojang ("cracked") accounts join: on (adds EasyAuth logins) / off. No argument shows the state."""
    s = one()
    if state is None:
        on = players.cracked_allowed(s)
        return console.print(f"'{s.name}': cracked/offline accounts [bold]{'allowed' if on else 'not allowed'}[/]"
                             + ("  (EasyAuth logins on)" if on and s.has_mod("easyauth") else
                                "  [red](no login mod: unsafe!)[/]" if on else ""))
    if state not in ("on", "off"):
        die("Use: mc cracked on | off")
    players.set_cracked(s, state == "on", insecure, migrate=not no_migrate, dry_run=dry_run)


@app.command("fly")
def fly_cmd(state: Optional[str] = typer.Argument(None, metavar="[on|off]")):
    """Allow or forbid flying (server allow-flight). No argument shows the state."""
    s = one()
    if state is None:
        return console.print(f"'{s.name}': flying is [bold]{'allowed' if s.prop('allow-flight') == 'true' else 'not allowed'}[/]"
                             " (creative mode can always fly)")
    if state not in ("on", "off"):
        die("Use: mc fly on | off")
    game.set_flight(s, state == "on")


@app.command("cmd")
def cmd_(command: List[str] = typer.Argument(..., help='e.g. mc cmd time set day')):
    """Run any server console command and show the reply."""
    s = one()
    s.require_up()
    cmd_str = " ".join(command)
    if console.is_terminal:
        with circle_status(f"Running '{cmd_str}' on '{s.name}'..."):
            reply = s.run(cmd_str)
        for line in reply.splitlines() or ["(no reply)"]:
            core.info(line)
    else:
        s.run_and_show(cmd_str)


@app.command()
def crash():
    """Explain why the server last crashed."""
    s = one()
    c = servers.crash_summary(s)
    console.print(f"[bold cyan]{s.name}[/] last exit code: {c['exit']}")
    style = "green" if c["exit"] == 0 and not c["report"] else "red"
    console.print(f"[{style}]{escape(c['headline'])}[/]")
    if c["report"]:
        console.print(f"Crash report: {c['report']}", markup=False)
    for line in c["tail"]:
        console.print("  " + line, markup=False, style="dim")
    for jar in c.get("suspect_jars", ())[:2]:
        console.print(f"  -> Switch off suspected mod: mc -s {s.name} mods disable {jar}", markup=False, style="yellow")
    if (c["exit"] not in (None, 0) or c["report"]) and s.loader_info.content and mods.snapshots(s):
        console.print(f"  -> Or undo the last mod change: mc -s {s.name} mods rollback", markup=False, style="yellow")
    found = [f for f in moddoctor.collect(s) if f.level != "note"]
    if found:
        console.print("\nMods that may explain it", style="bold cyan", markup=False)
        show_findings(s, found)


# ---------- resources ----------
def circle_glyph(pct):
    """Circular progress glyph based on percentage (Unicode escapes for ASCII compliance):
    \\u25cb (0-19%), \\u25d4 (20-39%), \\u25d1 (40-59%), \\u25d5 (60-84%), \\u25cf (85-100%)."""
    pct = max(0.0, min(100.0, pct or 0.0))
    stages = ("\u25cb", "\u25d4", "\u25d1", "\u25d5", "\u25cf")
    idx = min(len(stages) - 1, int(pct / 100 * (len(stages) - 1)))
    color = "green" if pct < 60 else "yellow" if pct < 85 else "red"
    return f"[{color}]{stages[idx]}[/]"


def bar(pct, width=18):
    pct = max(0.0, min(100.0, pct or 0.0))
    filled = int(round(pct / 100 * width))
    color = "green" if pct < 60 else "yellow" if pct < 85 else "red"
    circ = circle_glyph(pct)
    return f"{circ} [{color}]{'█' * filled}[/][dim]{'░' * (width - filled)}[/] {pct:4.0f}%"


def res_history(window):
    seconds = metrics.RANGES.get(window)
    if not seconds:
        die("Use --history 5m, 1h or 24h.")
    rows = metrics.load(seconds)
    if len(rows) < 2:
        return console.print("[yellow]![/] No history yet. The background agent records it every 30 s: mc agent install")
    console.print(f"[bold cyan]Last {window}[/] ({len(rows)} samples)")
    lines = [("Mac CPU %", "sys", "cpu", None), ("Mac RAM %", "sys", "ram", None)]
    for s in all_servers():
        lines += [(f"{s.name} CPU %", "server", "cpu", s.name), (f"{s.name} RAM GB", "server", "ram", s.name),
                  (f"{s.name} ms/tick", "server", "mspt", s.name), (f"{s.name} players", "server", "players", s.name)]
    for label, kind, key, name in lines:
        vals = metrics.series(kind, key, seconds, name, points=60)
        if vals:
            console.print(f"{label:<22} {metrics.spark(vals)}  min {min(vals):.1f}  avg {sum(vals) / len(vals):.1f}  "
                          f"max {max(vals):.1f}", markup=False)


alerts_app = typer.Typer(help="Alerts (lag, RAM, disk, internet address) by Mac notification and optional Discord webhook.")
app.add_typer(alerts_app, name="alerts")


@alerts_app.callback(invoke_without_command=True)
def alerts_default(ctx: typer.Context):
    if ctx.invoked_subcommand is not None:
        return
    st = alerts.status()
    on = lambda v: "[green]on[/]" if v else "[dim]off[/]"
    console.print(f"Alerts {on(st['alerts'])} | Mac notifications {on(st['notifications'])} | "
                  f"Discord webhook {'[green]set[/]' if st['webhook'] else '[dim]not set[/]'} | join/leave to Discord {on(st['joins'])}")
    console.print("Rules: lag (< 15 TPS for 1 min), RAM (> 90 % of allowed for 2 min), disk (< 5 GB free), internet address lost/changed.")
    rows = events.recent(8, kinds={"alert", "info"})
    for e in rows:
        from datetime import datetime
        console.print(f"  {datetime.fromtimestamp(e['ts']):%d %b %H:%M}  {e['text']}", markup=False)
    if not rows:
        console.print("[dim]No alerts so far.[/]")


@alerts_app.command("on")
def alerts_on(): core.save_setting("alerts", True); console.print(f"{GOOD} Alerts on.")


@alerts_app.command("off")
def alerts_off(): core.save_setting("alerts", False); console.print("Alerts off.")


@alerts_app.command("webhook")
def alerts_webhook(url: str = typer.Argument(..., help="Discord webhook URL, or 'off' to remove it.")):
    """Send alerts to a Discord channel (the URL is a secret: stored owner-only, never shown)."""
    alerts.set_webhook(url)


@alerts_app.command("joins")
def alerts_joins(state: str = typer.Argument(..., metavar="[on|off]")):
    """Also post joins/leaves to the Discord webhook."""
    state = state.lower()
    if state not in ("on", "off"):
        die("Say: mc alerts joins on  or  mc alerts joins off")
    core.save_setting("webhook_joins", state == "on")
    console.print(f"Join/leave posts to Discord: {state}.")


@alerts_app.command("test")
def alerts_test():
    """Send a test alert through every channel."""
    alerts.deliver("info", None, "This is a test from mc. Alerts are working.")
    console.print(f"{GOOD} Sent. Discord: " + ("delivered" if alerts.send_webhook("mc test") else "not set / failed") + ".")


@app.command("support")
def support_cmd(lines: int = typer.Option(40, "-n", help="Log lines per server.")):
    """Everything useful for a bug report in one block (copied to the clipboard; passwords and keys are stripped)."""
    if console.is_terminal:
        with circle_status("Gathering support diagnostics bundle..."):
            text = support.bundle(lines)
    else:
        text = support.bundle(lines)
    console.print(text, markup=False)
    if platform.copy_to_clipboard(text):
        console.print(f"\n{GOOD} Copied to the clipboard.")


def _show_root_help():
    import typer.main
    root = typer.main.get_command(app)
    ctx = typer.Context(root, info_name="mc")
    out = root.get_help(ctx)
    if out:
        console.print(out, markup=False)


def _show_command_help(words: List[str]):
    import difflib
    import typer.main
    root = typer.main.get_command(app)
    ctx = typer.Context(root, info_name="mc")
    curr = root
    curr_ctx = ctx
    for word in words:
        sub = curr.get_command(curr_ctx, word)
        if sub is None:
            visible = [n for n, c in getattr(curr, "commands", {}).items() if not getattr(c, "hidden", False)]
            matches = difflib.get_close_matches(word, visible, n=3)
            console.print(f"[yellow]Unknown command:[/] '{escape(word)}'.")
            if matches:
                console.print(f"Did you mean: {', '.join(matches)}?")
            console.print("Run [bold]mc commands[/] or [bold]mc help[/] to see all available commands.")
            raise typer.Exit(code=1)
        curr_ctx = typer.Context(sub, info_name=word, parent=curr_ctx)
        curr = sub
    out = curr.get_help(curr_ctx)
    if out:
        console.print(out, markup=False)


def _list_all_commands():
    import typer.main
    root = typer.main.get_command(app)
    rows = []

    def usage(cmd):
        parts = []
        for p in cmd.params:
            if p.param_type_name == "argument":
                name = p.name.rstrip("_").replace("_", " ").replace(" ", "_")
                parts.append(f"<{name}>" if p.required else f"[{name}]")
        return " ".join(parts)

    def walk(cmd, prefix):
        for name, sub in sorted(getattr(cmd, "commands", {}).items()):
            if getattr(sub, "hidden", False):
                continue
            path = f"{prefix} {name}".strip()
            summary = (sub.help or "").split("\n")[0].strip()
            rows.append((f"mc {path} {usage(sub)}".strip(), summary))
            walk(sub, path)

    walk(root, "")
    for cmd_str, summary in rows:
        console.print(f"[bold cyan]{cmd_str:<38}[/] {escape(summary)}")


@app.command("commands")
def commands_cmd(topic: Optional[List[str]] = typer.Argument(None, autocompletion=complete_commands, help="Command name to show help for."),
                 all_: bool = typer.Option(False, "-a", "--all", help="List every command and subcommand.")):
    """List all mc commands with descriptions, or inspect a specific command."""
    if topic:
        normalized = [w.lower() for w in topic]
        if normalized in (["of", "commands"], ["commands"]):
            topic = None
        elif normalized == ["all"]:
            all_ = True
            topic = None
        elif normalized in (["server"], ["servers"]):
            return servers_cmd()
    if topic:
        return _show_command_help(topic)
    if all_:
        return _list_all_commands()
    _show_root_help()
    console.print("\n[dim]Tip: Run 'mc commands --all' to list all subcommands, or 'mc help <command>' for details.[/]")


@app.command("help")
def help_cmd(topic: Optional[List[str]] = typer.Argument(None, autocompletion=complete_commands, help="Command or topic to explain.")):
    """Show help for any command, or the full list of commands."""
    if topic:
        normalized = [w.lower() for w in topic]
        if normalized in (["of", "commands"], ["commands"]):
            topic = None
        elif normalized == ["all"]:
            return _list_all_commands()
        elif normalized in (["server"], ["servers"]):
            return servers_cmd()
    if topic:
        return _show_command_help(topic)
    _show_root_help()
    console.print("\n[dim]Tip: Run 'mc commands' to browse all commands, or 'mc help <command>' for details.[/]")


app.command("list-commands", hidden=True)(commands_cmd)
app.command("list", hidden=True)(commands_cmd)


@app.command("api", hidden=True, context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def api_cmd(ctx: typer.Context, verb: str = typer.Argument("")):
    """(for other programs on this Mac) One request, answered as one JSON object. Arguments come as JSON on stdin."""
    from . import api                        # imported here: only this command needs it
    raise typer.Exit(api.main(verb, ctx.args))


@app.command("docs", hidden=True)
def docs_cmd():
    """(maintenance) Regenerate docs/COMMANDS.md from the CLI itself."""
    import typer.main
    root = typer.main.get_command(app)
    rows = []

    def usage(cmd):
        parts = []
        for p in cmd.params:
            if p.param_type_name == "argument":
                name = p.name.rstrip("_").replace("_", " ").replace(" ", "_")
                parts.append(f"<{name}>" if p.required else f"[{name}]")
        return " ".join(parts)

    def walk(cmd, prefix):
        for name, sub in sorted(getattr(cmd, "commands", {}).items()):
            if getattr(sub, "hidden", False):
                continue
            path = f"{prefix} {name}".strip()
            rows.append((f"mc {path} {usage(sub)}".strip(), (sub.help or "").split("\n")[0].strip()))
            walk(sub, path)
    walk(root, "")
    target = core.ROOT / "docs" / "COMMANDS.md"
    intro = target.read_text(encoding="utf-8", errors="replace").split("```")[0] if target.exists() else "# Every `mc` command\n\n"
    body = "\n".join(f"{a:<36} {b}".rstrip() for a, b in rows)
    target.write_text(f"{intro}```\n{body}\n```\n", encoding="utf-8")
    console.print(f"{GOOD} Wrote {target.relative_to(core.ROOT)} ({len(rows)} commands).")


@app.command("events")
def events_cmd(n: int = typer.Option(25, "-n", help="How many events."),
               all_servers_: bool = typer.Option(False, "--all", help="Every server, not just the selected one.")):
    """What happened recently: starts, stops, backups, crashes, joins, alerts."""
    from datetime import datetime
    name = None if all_servers_ or (STATE["target"] in ("all",)) else (STATE["target"] or default_server_name())
    rows = events.recent(n, server=name)
    if not rows:
        return console.print("No events yet.")
    for e in rows:
        when = datetime.fromtimestamp(e["ts"]).strftime("%d %b %H:%M:%S")
        console.print(f"{when}  {(e.get('server') or '-'):<10} {e['kind']:<8} {e['text']}", markup=False)


@app.command("res")
def res(watch: bool = typer.Option(False, "-w", "--watch", help="Refresh every 2s (Ctrl-C to quit)."),
        history: Optional[str] = typer.Option(None, "--history", help="Graphs from the agent's history: 5m, 1h or 24h.")):
    """System + server resource usage (CPU, RAM, disk, network, lag)."""
    import time
    if history:
        return res_history(history)
    sampler = Sampler()

    def render():
        sysd = sampler.system()
        t = Table.grid(padding=(0, 2))
        t.add_row("[bold]CPU[/]", bar(sysd.cpu_percent), f"{len(sysd.per_cpu)} cores | load {sysd.load[0]:.1f}")
        t.add_row("[bold]RAM[/]", bar(sysd.ram_percent), f"{sysd.ram_used_gb:.1f} / {sysd.ram_total_gb:.0f} GB")
        t.add_row("[bold]Disk[/]", bar(100 - sysd.disk_free_gb / sysd.disk_total_gb * 100),
                  f"{sysd.disk_free_gb:.0f} GB free")
        t.add_row("[bold]Net[/]", f"up {sysd.net_up_kbs:7.1f} KB/s   down {sysd.net_down_kbs:7.1f} KB/s", "")
        if sysd.battery is not None:
            t.add_row("[bold]Battery[/]", f"{sysd.battery}%" + (" [yellow](on battery)[/]" if sysd.on_battery else ""), "")
        st = Table(box=None, header_style="bold cyan")
        for col in ("SERVER", "STATE", "CPU", "RAM", "TPS", "MSPT", "PLAYERS", "UPTIME", "WORLD"):
            st.add_column(col)
        for s in all_servers():
            x = sampler.server(s)
            st.add_row(s.name, state_text(x.state),
                       f"{x.cpu_percent:.0f}%" if x.cpu_percent is not None else "-",
                       f"{x.ram_gb:.1f}/{x.ram_max_gb} GB" if x.ram_gb is not None else f"-/{x.ram_max_gb} GB",
                       f"{x.tps:.1f}" if x.tps else "-", f"{x.mspt:.1f}" if x.mspt else "-",
                       f"{len(x.players)}/{x.max_players}" if x.max_players else "-",
                       fmt_uptime(x.uptime_s), f"{x.world_mb:.0f} MB" if x.world_mb else "-")
        out = Table.grid()
        out.add_row("[bold cyan]This Mac[/]")
        out.add_row(t)
        out.add_row("")
        out.add_row(st)
        return out

    if not watch:
        sampler.system()
        time.sleep(1)  # let CPU % and network rates accumulate
        console.print(render())
        return
    from rich.live import Live
    with Live(render(), console=console, refresh_per_second=1) as live:
        try:
            while True:
                time.sleep(2)
                live.update(render())
        except KeyboardInterrupt:
            pass


app.command("perf", hidden=True)(res)
app.command("top", hidden=True)(res)


# ---------- settings ----------
@app.command("set")
def set_cmd(key: Optional[str] = typer.Argument(None, help="Setting name (see `mc set`).", autocompletion=complete_settings),
            value: Optional[str] = typer.Argument(None)):
    """Show all settings, or change one: mc set difficulty hard."""
    s = one()
    if key is None:
        running = s.accepting()
        unreadable = None                   # why the game rules can't be read, once one of them couldn't
        for section, group in _sections(s):
            t = Table(box=None, title=f"[bold cyan]{section}[/]", title_justify="left", show_header=False)
            t.add_column(style="bold", min_width=20)
            t.add_column(min_width=10)
            t.add_column(style="green", min_width=4)
            t.add_column(style="dim")
            for st in group:
                val = None
                if not (unreadable and st in settings_schema.GAMERULES):
                    try:
                        val = settings_schema.current(s, st, running)
                    except Fail as e:       # RCON off or silent: show "-", and don't wait for it again for every other rule
                        unreadable = e
                live = "live" if st.live or st in settings_schema.GAMERULES else ""
                t.add_row(st.key, "-" if val is None else val, live, st.label)
            console.print(t)
        if not running:
            console.print("[dim]Game rules show when the server is running.[/]")
        if unreadable:
            console.print(f"Game rules couldn't be read: {unreadable}", style="dim", markup=False)
        console.print("[dim]Change with: mc set <name> <value>   ('live' = applies without restart)[/]")
        return
    if value is None:
        st = settings_schema.find(key, s)
        val = settings_schema.current(s, st) if st else s.prop(key, None)
        console.print(f"{key} = {val}" + (f"   [dim]{st.label}; choices: {', '.join(st.choices)}[/]" if st and st.choices else ""))
        return
    result = settings_schema.apply(s, key, value)
    if result == "restart":
        console.print(f"[yellow]Restart to apply:[/] mc -s {s.name} restart")


def _sections(s):
    groups = {}
    for st in settings_schema.props_for(s):
        groups.setdefault(st.section, []).append(st)
    groups["mc options"] = settings_schema.INSTANCE
    if s.accepting():
        groups["Game rules (live)"] = settings_schema.GAMERULES
    return groups.items()


@app.command()
def ram(gb: Optional[int] = typer.Argument(None)):
    """Show or change the server's max RAM."""
    s = one()
    if gb is None:
        return console.print(f"'{s.name}' max RAM: {s.inst.ram_gb} GB (Mac has {platform.total_ram_gb()} GB)")
    if settings_schema.apply(s, "ram_gb", gb) == "restart":
        console.print(f"[yellow]Restart to apply:[/] mc -s {s.name} restart")


# ---------- players ----------
@app.command("players")
def players_cmd():
    """Everyone the server knows: online, ops, whitelist, bans."""
    s = one()
    roster = players.roster(s)
    t = Table(box=None, header_style="bold cyan")
    for col in ("", "PLAYER", "OP", "WHITELISTED", "BANNED", "LAST LEFT"):
        t.add_column(col)
    for n, r in roster.items():
        t.add_row("[green]*[/]" if r["online"] else "[dim]o[/]", n, "yes" if r["op"] else "",
                  "yes" if r["whitelisted"] else "", "[red]yes[/]" if r["banned"] else "", r["last_left"] or "")
    console.print(t if roster else "No players yet.")


@app.command()
def say(message: List[str]):
    """Broadcast a chat message."""
    each(lambda s: players.say(s, " ".join(message)))


@app.command()
def op(names: List[str] = typer.Argument(..., autocompletion=complete_players)):
    """Make players operators."""
    players.op(one(), names)


@app.command()
def deop(names: List[str] = typer.Argument(..., autocompletion=complete_players)):
    """Remove operator."""
    players.deop(one(), names)


@app.command()
def kick(name: str = typer.Argument(..., autocompletion=complete_players), reason: List[str] = typer.Argument(None)):
    """Kick a player."""
    players.kick(one(), name, " ".join(reason or []))


@app.command()
def ban(name: str = typer.Argument(..., autocompletion=complete_players), reason: List[str] = typer.Argument(None, help="An optional length first (30m, 3d, 2w or forever), then the reason.")):
    """Ban a player, for good or for a while (mc ban NAME 3d griefing). Works while the server is stopped."""
    words = list(reason or [])
    length = words.pop(0) if words and moderation.looks_like_duration(words[0]) else None
    players.ban(one(), name, " ".join(words), length)


@app.command()
def unban(name: str = typer.Argument(..., autocompletion=complete_players)):
    """Unban a player (works while the server is stopped)."""
    players.unban(one(), name)


@app.command("ban-ip")
def ban_ip_cmd(target: str = typer.Argument(..., metavar="NAME|IP", help="An address, or a player (the address they last joined from)."),
               reason: List[str] = typer.Argument(None)):
    """Ban an address (not available in hidden mode, where everyone arrives from the same one)."""
    ip = moderation.ban_ip(one(), target, " ".join(reason or []))
    console.print(Text(f"Banned {ip}."))


@app.command("unban-ip")
def unban_ip_cmd(ip: str):
    """Lift the ban of an address."""
    moderation.unban_ip(one(), ip)


@app.command("tell")
def tell_cmd(name: str = typer.Argument(..., autocompletion=complete_players), message: List[str] = typer.Argument(...)):
    """Send a private message to one online player."""
    players.tell(one(), name, " ".join(message))


@app.command("player")
def player_cmd(name: str = typer.Argument(..., autocompletion=complete_players)):
    """Everything known about one player: roles, ban, playtime, deaths, advancements, last seen."""
    console.print(players.format_details(players.details(one(), name)), markup=False)


@app.command("bans")
def bans_cmd():
    """Banned players (with how long is left) and banned addresses."""
    s = one()
    rows, ips = moderation.ban_rows(s), moderation.banned_ips(s)
    if not rows and not ips:
        return console.print("Nobody is banned.")
    for name, reason, until in rows:
        console.print(f"{name:<18} {until:<16} {reason or '(no reason)'}", markup=False)
    for ip, reason, created in ips:
        console.print(f"{ip:<18} {'address':<16} {reason or '(no reason)'}  |  {created}", markup=False)


blocklist_app = typer.Typer(help="Names that may not join: patterns (regular expressions); a matching name is banned when it joins.")
app.add_typer(blocklist_app, name="blocklist")


@blocklist_app.callback(invoke_without_command=True)
def blocklist_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        blocklist_list()


@blocklist_app.command("list")
def blocklist_list():
    """Show the blocked name patterns."""
    s = one()
    items = moderation.blocklist(s)
    console.print(Text(f"'{s.name}' blocklist ({len(items)})"), style="bold cyan")
    for p in items:
        console.print(Text("  " + p))
    if not items:
        console.print(Text("  Nothing blocked. Add a pattern: mc blocklist add '^admin'"), style="dim")


@blocklist_app.command("add")
def blocklist_add(pattern: str):
    """Block names matching a pattern, e.g. '^admin' or 'xX.*Xx'. The background agent bans a match within about 30 seconds of joining."""
    moderation.block_add(one(), pattern)


@blocklist_app.command("remove")
def blocklist_remove(pattern: str):
    """Stop blocking a pattern."""
    moderation.block_remove(one(), pattern)


@app.command("access")
def access_cmd(mode: Optional[str] = typer.Argument(None, metavar="[open|whitelist|maintenance]",
                                                    help="open: anyone. whitelist: only listed names. maintenance: only operators.")):
    """Who may join: mc access open | whitelist | maintenance. Without a word, shows the current mode."""
    s = one()
    if mode is None:
        return console.print(f"'{s.name}' access: {moderation.access_mode(s)}", markup=False)
    moderation.set_access(s, mode)


class _AddByDefault(typer.core.TyperGroup):
    """`mc whitelist NAME ...` means `mc whitelist add NAME ...`; a near-miss like `remvoe` still says "did you mean"."""

    def resolve_command(self, ctx, args):
        from difflib import get_close_matches
        if args and args[0] not in self.commands and not args[0].startswith("-") \
                and not get_close_matches(args[0], list(self.commands)):
            args = ["add", *args]
        return super().resolve_command(ctx, args)


wl_app = typer.Typer(help="Whitelist: list, add, remove, on, off. `mc whitelist NAME` adds NAME.", cls=_AddByDefault)
app.add_typer(wl_app, name="whitelist")


@wl_app.callback(invoke_without_command=True)
def wl_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        s = one()
        names = sorted((e["name"] for e in players._entries(s, "whitelist.json") if isinstance(e.get("name"), str)),
                       key=str.lower)
        state = "on" if s.prop("white-list") == "true" else "off"
        console.print(f"[bold cyan]'{s.name}' whitelist ({state}, {len(names)})[/]")
        for n in names:
            console.print(f"  {n}", markup=False)
        for n in players.whitelist_problems(s):
            console.print(f"[yellow]{escape(n)} is saved under a paid-account ID only, so a cracked login won't match. "
                          f"Fix: mc whitelist add {escape(n)}[/]")


@wl_app.command("add")
def wl_add(names: List[str] = typer.Argument(..., autocompletion=complete_players)): players.whitelist_add(one(), names)


@wl_app.command("remove")
def wl_remove(names: List[str] = typer.Argument(..., autocompletion=complete_players)): players.whitelist_remove(one(), names)


@wl_app.command("online")
def wl_online(): players.whitelist_online(one())


@wl_app.command("import")
def wl_import(file: str = typer.Argument(..., help="A text file with one player name per line (# starts a comment).")):
    """Add every name in a file. Lines that aren't player names are reported and skipped."""
    good, bad = moderation.whitelist_import(one(), file)
    console.print(Text(f"{len(good)} name(s) added, {len(bad)} line(s) skipped."))


@wl_app.command("export")
def wl_export(file: Optional[str] = typer.Argument(None, help="Where to write the names. Without it they are printed.")):
    """Write the whitelist's names, one per line."""
    text = moderation.whitelist_export(one(), file)
    console.print(Text(f"Wrote {len(text.splitlines())} name(s) to {file}.") if file else Text(text, no_wrap=False), soft_wrap=True)


@wl_app.command("on")
def wl_on(): players.whitelist_enabled(one(), True)


@wl_app.command("off")
def wl_off(): players.whitelist_enabled(one(), False)


dp_app = typer.Typer(help="Datapacks: list, add, remove.")
app.add_typer(dp_app, name="datapack")
app.add_typer(dp_app, name="datapacks", hidden=True)


@dp_app.callback(invoke_without_command=True)
def dp_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        s = one()
        packs = datapacks.installed(s)
        console.print(f"[bold cyan]'{s.name}' datapacks ({len(packs)})[/]")
        for p in packs:
            console.print(f"  {p['name']}  [dim]{p['source']}{' ' + p['version'] if p['version'] else ''}[/]")
        if not packs:
            console.print("  none yet. Add one: mc datapack add <file.zip or folder>")


@dp_app.command("add")
def dp_add(path: str = typer.Argument(..., help="A datapack .zip or folder (pack.mcmeta at its top).")):
    """Add a datapack to the world (a running server runs /reload)."""
    s = one()
    if console.is_terminal:
        with circle_status(f"Adding datapack to '{s.name}'..."):
            datapacks.add(s, path)
    else:
        datapacks.add(s, path)


@dp_app.command("search")
def dp_search(query: List[str]):
    """Find datapacks on Modrinth that work on this server's version."""
    s = one()
    q_str = " ".join(query)
    if console.is_terminal:
        with circle_status(f"Searching datapacks on Modrinth for '{q_str}'..."):
            hits = datapacks.search(s, q_str)
    else:
        hits = datapacks.search(s, q_str)
    if not hits:
        return console.print("No datapacks found for that.")
    for h in hits:
        console.print(f"[bold]{h['slug']}[/]  {h['title']}  [dim]{h['downloads']:,} downloads[/]")
        console.print(f"    {' '.join(h['description'].split())[:100]}", markup=False)
    console.print("[dim]Install with: mc datapack install <slug>[/]")


@dp_app.command("install")
def dp_install(names: List[str]):
    """Install datapacks from Modrinth (a running server runs /reload)."""
    s = one()
    if console.is_terminal:
        with circle_status(f"Resolving & installing datapacks on '{s.name}'..."):
            datapacks.install(s, names)
    else:
        datapacks.install(s, names)


@dp_app.command("update")
def dp_update():
    """Update Modrinth datapacks that have a newer build."""
    s = one()
    if console.is_terminal:
        with circle_status(f"Checking & updating datapacks on '{s.name}'..."):
            datapacks.update(s)
    else:
        datapacks.update(s)


@dp_app.command("remove")
def dp_remove(name: Optional[str] = typer.Argument(None, autocompletion=complete_datapacks)):
    """Move a datapack out of the world into backups/. Without a name, pick one from the list."""
    s = one()
    if name is None:
        name = pick_one(f"Datapacks of '{s.name}'", datapacks.installed(s), lambda d: d["name"], "Which datapack? See: mc datapack")["name"]
    datapacks.remove(s, name)


pw_app = typer.Typer(help="EasyAuth login passwords.")
app.add_typer(pw_app, name="password")


@pw_app.command("reset")
def pw_reset(name: str):
    """Forgotten password: lets the player /register again."""
    players.password_reset(one(), name)


@pw_app.command("set")
def pw_set(name: str, password: str):
    """Set a player's login password."""
    players.password_set(one(), name, password)


# ---------- mods ----------
mods_app = typer.Typer(help="Mods from Modrinth (filtered to the server's version + loader).")
app.add_typer(mods_app, name="mods")
app.add_typer(mods_app, name="mod", hidden=True)


def side(client_side):
    return "[yellow]players need it too[/]" if client_side == "required" else "[green]server-only[/]"


@mods_app.callback(invoke_without_command=True)
def mods_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        def show(s):
            if console.is_terminal:
                with circle_status(f"Checking '{s.name}' mods..."):
                    entries, manual = mods.sync(s)
            else:
                entries, manual = mods.sync(s)
            t = Table(box=None, header_style="bold cyan", title=f"[bold cyan]'{s.name}' mods ({s.label})[/]",
                      title_justify="left")
            for col in ("MOD", "VERSION", "WHO NEEDS IT", ""):
                t.add_column(col)
            for e in sorted(entries.values(), key=lambda e: e.slug):
                t.add_row(e.slug, e.version_number, side(e.client_side), "pinned" if e.pinned else "")
            for f in manual:
                t.add_row(f, "[dim]manual jar[/]", "", "")
            for f in mods.disabled_files(s):
                t.add_row(escape(f.removesuffix(".jar.disabled")), "[dim]switched off[/]", "", f"mc mods enable {escape(f.removesuffix('.jar.disabled'))}")
            console.print(t)
        each(show)


@mods_app.command("search")
def mods_search(query: List[str],
                source: Optional[str] = typer.Option(None, "--source", "-s", help="Where to search: modrinth | curseforge | all.")):
    """Find mods that work on this server."""
    s = one()
    with circle_status(f"Searching {source or 'mods'}..."):
        if source is not None:
            hits = mods.search(s, " ".join(query), source=source)
        else:
            hits = mods.search(s, " ".join(query))
    if not hits:
        return console.print(f"No {s.label} server-compatible mods found.")
    t = Table(box=None, header_style="bold cyan", title="Install with: mc mods add <slug>", title_justify="left")
    for col in ("SLUG", "DOWNLOADS", "WHO NEEDS IT", "DESCRIPTION"):
        t.add_column(col, overflow="fold")
    for h in hits:
        dls = h.get("downloads", h.get("downloadCount", 0))
        dls_str = f"{dls:,}" if isinstance(dls, int) else str(dls)
        t.add_row(f"[bold]{h['slug']}[/]", dls_str, side(h.get("client_side")),
                  " ".join(h.get("description", "").split())[:70])
    console.print(t)


def _restart_hint(s):
    if s.up():
        console.print(f"[yellow]Restart for mod changes to take effect:[/] mc -s {s.name} restart")


@mods_app.command("add")
def mods_add(names: Optional[List[str]] = typer.Argument(None),
             preset: Optional[str] = typer.Option(None, "--preset", help=f"Install a set of mods: {', '.join(mods.PRESETS)}."),
             source: Optional[str] = typer.Option(None, "--source", help="Source: modrinth | curseforge")):
    """Install mods (+ required dependencies), or a named set with --preset."""
    s = one()
    with circle_status("Resolving & adding mods..."):
        if preset:
            mods.add_preset(s, preset)
        if names or not preset:
            if source is not None:
                mods.add(s, names or [], notes=True, source=source)
            else:
                mods.add(s, names or [], notes=True)
    _restart_hint(s)


@mods_app.command("curseforge-key")
def mods_curseforge_key(key: Optional[str] = typer.Argument(None, help="CurseForge API key, or 'clear' to remove.")):
    """Set, view or clear the CurseForge API key."""
    if key is None:
        if curseforge.is_configured():
            console.print(f"{GOOD} CurseForge API key is set ({curseforge.mask_key()}).")
        else:
            console.print("CurseForge API key is not set. Get a free key at: https://console.curseforge.com/")
            console.print("Then set it with: mc mods curseforge-key <KEY>  (or: mc config curseforge-key <KEY>)")
    else:
        curseforge.set_api_key(key)
        if curseforge.is_configured():
            console.print(f"{GOOD} CurseForge API key saved ({curseforge.mask_key()}). Stored securely in .mc-settings.json.")
        else:
            console.print(f"{GOOD} CurseForge API key cleared.")


@mods_app.command("disable")
def mods_disable(name: Optional[str] = typer.Argument(None, autocompletion=complete_mods)):
    """Switch a mod off without removing it (the way to find which mod crashes the server). Stop the server first. Undo: mc mods enable."""
    s = one()
    if name is None:
        entries, manual = mods.read_lock(s)
        found = [e.slug for e in entries.values()] + [m.removesuffix(".jar") for m in manual]
        name = pick_one(f"Mods on '{s.name}'", sorted(found), str, "Which mod? See installed ones with: mc mods")
    mods.disable(s, name)
    _restart_hint(s)


@mods_app.command("enable")
def mods_enable(name: Optional[str] = typer.Argument(None, autocompletion=complete_disabled_mods)):
    """Switch a mod that was switched off back on. Stop the server first."""
    s = one()
    if name is None:
        name = pick_one(f"Switched-off mods on '{s.name}'", [f.removesuffix(".jar.disabled") for f in mods.disabled_files(s)], str,
                        "Which mod? See the switched-off ones with: mc mods")
    mods.enable(s, name)
    _restart_hint(s)


@mods_app.command("snapshots")
def mods_snapshots():
    """The saved copies of the mods folder (one is made before every add, remove, update and switch). Roll back with: mc mods rollback N."""
    s = one()
    rows = mods.snapshot_rows(s)
    if not rows:
        return console.print(Text("No saved copy yet. One is made before the next mc mods add, remove or update."))
    for n, name, why, count in rows:
        console.print(Text(f"{n:>2}. {name}  ({count} files)  {why}"), soft_wrap=True)


@mods_app.command("rollback")
def mods_rollback(number: Optional[str] = typer.Argument(None, metavar="[N]", help="Which copy (see mc mods snapshots). Default: the newest."),
                  good: bool = typer.Option(False, "--good", help="Restore the last mod set that booted cleanly.")):
    """Put the mods folder back as it was in a saved copy. What it replaces is kept too, so this can be undone. Stop the server first."""
    s = one()
    target = "good" if good else number
    if console.is_terminal:
        with circle_status(f"Restoring mods snapshot for '{s.name}'..."):
            mods.rollback(s, target)
    else:
        mods.rollback(s, target)


@mods_app.command("add-jar")
def mods_add_jar(path: str = typer.Argument(..., help="A mod or plugin .jar you downloaded (e.g. from CurseForge).")):
    """Copy a downloaded mod or plugin .jar into mods/ or plugins/ (for ones that aren't on Modrinth); it must suit this server's loader."""
    s = one()
    mods.add_jar(s, path)
    _restart_hint(s)


@mods_app.command("remove")
def mods_remove(names: Optional[List[str]] = typer.Argument(None, autocompletion=complete_mods)):
    """Uninstall mods. Without a name, pick one from the list."""
    s = one()
    if not names:
        entries, manual = mods.read_lock(s)
        found = [e.slug for e in entries.values()] + [m.removesuffix(".jar") for m in manual]
        names = [pick_one(f"Mods on '{s.name}'", sorted(found), str, "Which mod? See installed ones with: mc mods")]
    mods.remove(s, names)
    _restart_hint(s)


@mods_app.command("update")
def mods_update():
    """Update all unpinned mods."""
    def run(s):
        if mods.update(s):
            _restart_hint(s)
    with circle_status("Checking for mod updates..."):
        each(run)


@mods_app.command("explain")
def mods_explain(name: str = typer.Argument(..., help="A Modrinth slug, or a mod/jar that is installed.")):
    """Have the small local model read a mod's page and say what it does and what setup it needs (uses your Ollama)."""
    s = one()
    if console.is_terminal:
        with circle_status(f"Analyzing mod '{name}' with local AI..."):
            lines = list(modnotes.explain(s, name))
    else:
        lines = list(modnotes.explain(s, name))
    for line in lines:
        console.print(line, markup=False)


FINDING_STYLE = {"error": "red", "warn": "yellow", "note": "cyan", "fix": "green"}


def show_findings(s, found):
    for level, text in moddoctor.lines(s, found):          # text can hold [brackets] from jar names: never markup
        console.print(text, markup=False, style=FINDING_STYLE.get(level, ""))


@mods_app.command("config")
def mods_config(fix: bool = typer.Option(False, "--fix", help="Move unreadable or empty configs aside (into backups/, never deleted) so the mod writes a "
                                         "fresh one, and give Simple Voice Chat a free UDP port. The server must be stopped.")):
    """Look at every mod's config file: unreadable ones, empty ones, and Simple Voice Chat's port. --fix repairs them."""
    s = one()
    mods.require_modded(s)
    items = modconfig.check(s)
    marks = {"ok": ("[ok]", "green"), "error": ("[x]", "red"), "note": ("[i]", "cyan")}
    for item in items:
        mark, colour = marks[item.level]
        line = Text.assemble((mark, colour), " " + item.message + (f"  ({item.mod})" if item.mod and item.level == "ok" else ""))
        console.print(line, soft_wrap=True)
        for step in item.steps if not fix else ():
            console.print(Text("    -> " + step), soft_wrap=True)
    bad = modconfig.problems(items)
    if not items:
        console.print(Text("No config files yet: mods write theirs the first time the server starts."))
    if fix:
        done = modconfig.fix(s, items)
        for line in done:
            console.print(Text("[ok] " + line, style="green"), soft_wrap=True)
        if bad and not done:
            console.print(Text("Nothing here can be repaired automatically."), style="yellow")
    elif bad:
        console.print(Text(f"{len(bad)} problem(s). Repair them: mc -s {s.name} mods config --fix"), style="bold", soft_wrap=True)
        raise typer.Exit(1)


@mods_app.command("doctor")
def mods_doctor(
        jar: Optional[str] = typer.Argument(None, help="A mod .jar you haven't installed yet: what would it need?"),
        fix: bool = typer.Option(False, "--fix", help="Install missing libraries, update mods built for another "
                                 "Minecraft version, move useless jars aside (into backups/, never deleted)."),
        now: bool = typer.Option(False, "--now", help="With --fix on a running server: warn the players, stop it, fix, start it again.")):
    """Find mods that need something (a library, setup, another version) or clash, and say how to fix it."""
    s = one()
    mods.require_modded(s)
    if now and not fix:
        die("--now goes with --fix.")
    if jar:
        if console.is_terminal:
            with circle_status(f"Inspecting jar '{jar}'..."):
                meta, found = moddoctor.preview(s, jar)
        else:
            meta, found = moddoctor.preview(s, jar)
        if meta.kind:
            needs = [n.id + ("" if n.range in ("", "*") else f" {n.range}") for n in meta.needs
                     if n.required and n.id not in moddoctor.PLATFORM]
            console.print(f"{meta.title} {meta.version} ({meta.id}), a {modmeta.FAMILY[meta.kind]} mod", markup=False)
            console.print("Needs: " + (", ".join(needs) or "no other mods"), markup=False)
        if not [f for f in found if f.level != "note"]:
            console.print("[ok] Nothing missing: it can be added as it is.", markup=False, style="green")
        show_findings(s, found)
    elif fix:
        if console.is_terminal:
            with circle_status(f"Fixing mod issues on '{s.name}'..."):
                done, left = moddoctor.fix_now(s) if now else moddoctor.fix(s)
        else:
            done, left = moddoctor.fix_now(s) if now else moddoctor.fix(s)
        console.print(f"[ok] Fixed {len(done)} thing(s)." if done else "[i] Nothing could be fixed automatically.",
                      markup=False, style="green" if done else "yellow")
        if left:
            console.print("Still open:" if moddoctor.problems(left) else "To know:", markup=False, style="bold cyan")
            show_findings(s, left)
        elif done:
            console.print("[ok] No problems left. Start the server to try it.", markup=False, style="green")
    else:
        if console.is_terminal:
            with circle_status(f"Inspecting '{s.name}' mods..."):
                found = moddoctor.collect(s)
        else:
            found = moddoctor.collect(s)
        console.print(moddoctor.headline(found), markup=False,
                      style="green" if not [f for f in found if f.level != "note"] else "yellow")
        show_findings(s, found)


@mods_app.command("pin")
def mods_pin(name: Optional[str] = typer.Argument(None, autocompletion=complete_mods)):
    """Keep a mod at its current version. Without a name, pick one from the list."""
    s = one()
    if name is None:
        entries, manual = mods.read_lock(s)
        name = pick_one(f"Mods on '{s.name}'", sorted(e.slug for e in entries.values()), str, "Which mod? See installed ones with: mc mods")
    mods.pin(s, name, True)


@mods_app.command("unpin")
def mods_unpin(name: Optional[str] = typer.Argument(None, autocompletion=complete_mods)):
    """Allow a pinned mod to update again. Without a name, pick one from the list."""
    s = one()
    if name is None:
        entries, manual = mods.read_lock(s)
        name = pick_one(f"Mods on '{s.name}'", sorted(e.slug for e in entries.values()), str, "Which mod? See installed ones with: mc mods")
    mods.pin(s, name, False)


# ---------- upgrades & packs ----------
@app.command()
def upgrade(version: Optional[str] = typer.Argument(None, help="Target version (default: latest release)."),
            check: bool = typer.Option(False, "--check", help="Only show what would happen."),
            drop_missing: bool = typer.Option(False, "--drop-missing", help="Remove mods with no build for it."),
            allow_downgrade: bool = typer.Option(False, "--allow-downgrade", hidden=True),
            yes: bool = typer.Option(False, "--yes", "-y")):
    """Move a server (and its mods) to another Minecraft version, safely."""
    from . import upgrade as up
    s = one()
    if console.is_terminal:
        with circle_status(f"Checking upgrade compatibility for '{s.name}'..."):
            p = up.plan(s, version)
    else:
        p = up.plan(s, version)
    inst = s.inst
    console.print(f"[bold cyan]{s.name}[/]: Minecraft {inst.mc_version} -> [bold]{p.target}[/]"
                  + (f" | {s.loader_info.label} {inst.loader_version} -> {p.loader_version}" if p.loader_version else "")
                  + f" | Java {inst.java_major} -> {p.java_major}")
    if p.downgrade:
        console.print("[red]That is a downgrade: worlds can break when opened in older versions.[/]")
    if p.rows:
        t = Table(box=None, header_style="bold cyan")
        for col in ("MOD", "NOW", f"FOR {p.target}"):
            t.add_column(col)
        for e, v in p.rows:
            t.add_row(e.title, e.version_number, v["version_number"] if v else "[red]not available yet[/]")
        console.print(t)
    for f in p.manual:
        console.print(f"[yellow]![/] {f}: manual jar, check it yourself")
    if check:
        verdict = ("[green]Ready to upgrade.[/]" if not p.missing else
                   f"[yellow]{len(p.missing)} mod(s) not ready yet.[/]")
        return console.print(verdict + f"  Run: mc -s {s.name} upgrade {p.target}")
    if not yes:
        typer.confirm(f"Upgrade '{s.name}' to {p.target}? (world + mods are backed up first)", abort=True)
    if console.is_terminal:
        with circle_status(f"Upgrading '{s.name}' to {p.target}..."):
            up.apply(p, drop_missing, allow_downgrade)
    else:
        up.apply(p, drop_missing, allow_downgrade)


pack_app = typer.Typer(help="Modpacks for friends' game clients.")
app.add_typer(pack_app, name="pack")


@pack_app.callback(invoke_without_command=True)
def pack_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        r = resourcepack.current(one())
        if not r["url"]:
            return console.print("No server resource pack. Set one: mc pack set <direct .zip link>")
        console.print(f"Resource pack: {r['url']}\n  sha1 {r['sha1'] or '(missing!)'} | "
                      f"{'required' if r['required'] else 'optional'}", markup=False)


@pack_app.command("set")
def pack_set(url: str, required: Optional[bool] = typer.Option(None, "--required/--optional", help="Kick players who refuse it.")):
    """Offer a resource pack to players when they join (downloads it once to compute the checksum)."""
    if console.is_terminal:
        with circle_status("Downloading resource pack to compute checksum..."):
            resourcepack.set_pack(one(), url, required)
    else:
        resourcepack.set_pack(one(), url, required)


@pack_app.command("clear")
def pack_clear():
    """Stop offering a resource pack."""
    resourcepack.clear(one())


@pack_app.command("export")
def pack_export(folder: str = typer.Argument("~/Downloads")):
    """Make a .mrpack of the client mods players need (import it in Modrinth App / Prism)."""
    from . import upgrade as up
    s = one()
    if console.is_terminal:
        with circle_status(f"Exporting client modpack for '{s.name}'..."):
            up.export_client_pack(s, folder)
    else:
        up.export_client_pack(s, folder)


# ---------- backups & worlds ----------
backup_app = typer.Typer(help="World backups.")
app.add_typer(backup_app, name="backup")


def backup_each(chosen, label: str = "world"):
    """Back up every server in `chosen`; one that won't back up doesn't keep the others from backing up. Returns the failures as sentences."""
    failed = []
    n = len(chosen)
    use_progress = console.is_terminal and n > 1
    reporter = core._reporter

    if use_progress and hasattr(reporter, "batch_start"):
        desc = "Backing up servers"
        init_status = f"Backing up '{chosen[0].name}'..."
        reporter.batch_start(desc, total=n, status=init_status)
        try:
            for i, s in enumerate(chosen):
                next_desc = f"Backing up '{chosen[i + 1].name}'..." if i + 1 < n else "Finalizing..."
                reporter.batch_update(status=f"Backing up '{s.name}'...")
                try:
                    backups.make_backup(s, label=label)
                except Fail as e:
                    failed.append(f"{s.name}: {e}")
                    reporter.batch_print(Text("[x] " + failed[-1], style="red"))
                reporter.batch_update(completed=i + 1, status=next_desc)
        finally:
            end_status = "All backups complete." if not failed else "Backups finished with errors."
            reporter.batch_finish(status=end_status)
        return failed

    for i, s in enumerate(chosen):
        if i:
            console.print()
        try:
            if console.is_terminal:
                with circle_status(f"Backing up '{s.name}'..."):
                    backups.make_backup(s, label=label)
            else:
                backups.make_backup(s, label=label)
        except Fail as e:
            failed.append(f"{s.name}: {e}")
            console.print(Text("[x] " + failed[-1], style="red"))
    return failed


@backup_app.callback(invoke_without_command=True)
def backup_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        failed = backup_each(targets(True))
        if failed:
            die("Not everything backed up. " + " | ".join(failed))


@backup_app.command("list")
def backup_list():
    """List backups (newest first)."""
    from datetime import datetime
    s = one()
    items = backups.list_backups(s)
    t = Table(box=None, header_style="bold cyan", title=f"[bold cyan]'{s.name}' backups[/]", title_justify="left")
    for col in ("#", "NAME", "WHEN", "SIZE", "CHECK"):
        t.add_column(col)
    marks = {"verified": f"[green]{OK} verified[/]", "corrupt": f"[red]{BAD} corrupt[/]", "unverified": "[dim]? not checked[/]"}
    for i, p in enumerate(items, 1):
        t.add_row(str(i), p.name, datetime.fromtimestamp(p.stat().st_mtime).strftime("%d %b %H:%M"),
                  f"{backups.size_mb(p):.1f} MB", marks[backups.status(p)])
    console.print(t if items else "No backups yet. Make one: mc backup")
    if items:
        console.print("[dim]Restore with: mc backup restore <#>[/]")


@backup_app.command("restore")
def backup_restore(which: Optional[str] = typer.Argument(None, autocompletion=complete_backups), yes: bool = typer.Option(False, "--yes", "-y")):
    """Restore a backup (current world is kept in backups/). Without a name or number, pick one from the list."""
    s = one()
    if which is None:
        which = pick_one(f"Backups of '{s.name}'", backups.list_backups(s), lambda p: f"{p.name}  ({backups.size_mb(p):,.0f} MB, {backups.status(p)})",
                         "Which backup? See: mc backup list").name
    chosen = backups.pick(s, which)
    if not yes:
        console.print(backups.describe_text(backups.describe(s, chosen.name)), markup=False)
        typer.confirm(f"Replace '{s.name}' world with {chosen.name}?", abort=True)
    if console.is_terminal:
        with circle_status(f"Restoring {chosen.name}..."):
            backups.restore(s, chosen.name)
    else:
        backups.restore(s, chosen.name)


@backup_app.command("verify")
def backup_verify(which: Optional[str] = typer.Argument(None, help="Backup # or name; default: every unchecked one.")):
    """Check backups are readable zips containing a world."""
    s = one()
    if which:
        if console.is_terminal:
            with circle_status(f"Verifying backup {which}..."):
                p = backups.pick(s, which)
                r = backups.verify(p)
        else:
            p = backups.pick(s, which)
            r = backups.verify(p)
        console.print(f"{p.name}: " + (f"{GOOD} ({r['files']} files)" if r["ok"] else f"{FAIL} {r['problem']}"))
        return
    if console.is_terminal:
        with circle_status("Verifying backup(s)..."):
            results = backups.verify_all(s)
    else:
        results = backups.verify_all(s)
    bad = [n for n, v in results.items() if v == "corrupt"]
    console.print(f"{len(results) - len(bad)} of {len(results)} backups verified." + (f" [red]Corrupt: {', '.join(bad)}[/]" if bad else ""))


@backup_app.command("push")
def backup_push(remote_name: Optional[str] = typer.Argument(None, help="Saved remote (mc remote list); default: backup_push_to.")):
    """Copy the newest verified backup to a remote machine (nothing is deleted there)."""
    s = one()
    target = remote_name or getattr(s.inst, "backup_push_to", None) or "remote"
    if console.is_terminal:
        with circle_status(f"Pushing newest backup of '{s.name}' to '{target}'..."):
            backups.push(s, remote_name)
    else:
        backups.push(s, remote_name)


@backup_app.command("prune")
def backup_prune(keep: int = typer.Argument(10)):
    """Delete old zip backups, keeping the newest N."""
    backups.prune(one(), keep)


@backup_app.command("auto")
def backup_auto(state: str = typer.Argument(..., help="on or off")):
    """Back up automatically on every stop."""
    backups.set_auto(one(), state == "on")


world_app = typer.Typer(help="List, import, export, rename or duplicate the world, or start a new one.")
app.add_typer(world_app, name="world")


@world_app.callback(invoke_without_command=True)
def world_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        world_list()


@world_app.command("list")
def world_list():
    """The world, the worlds that were put aside, and the backups: size, Minecraft version, seed, and how to bring each back."""
    s = one()
    rows = worlds.list_worlds(s)
    if not rows:
        return console.print(Text(f"'{s.name}' has no world yet. Start it once to make one."))
    shown = {"current": "now", "aside": "put aside", "backup": "backup"}
    for r in rows:
        console.print(Text(f"{shown[r.kind]:<10}{r.name}  ({worlds.format_row(r)})"), style="bold" if r.kind == "current" else None, soft_wrap=True)
        if r.command:
            console.print(Text("          -> " + r.command), style="dim", soft_wrap=True)


@world_app.command("import")
def world_import(path: Optional[str] = typer.Argument(None, help="A world .zip or folder. Without it: pick one of your singleplayer worlds.")):
    """Swap in a world from a .zip or folder (old one kept). A world from a newer Minecraft than the server is refused."""
    s = one()
    if path is None:
        saves = worlds.singleplayer_saves()
        if not saves:
            die("No singleplayer worlds found. Give the world: mc world import PATH   (a folder or a .zip)")
        for i, sv in enumerate(saves, 1):
            when = f"{datetime_fmt(sv.last_played)}" if sv.last_played else "never played"
            console.print(Text(f"{i:>2}. {sv.name}  ({sv.version or 'unknown version'}, {when}, {sv.source})"), soft_wrap=True)
        choice = typer.prompt("Which world (number)", type=int)
        if not 1 <= choice <= len(saves):
            die("That number isn't in the list.")
        path = str(saves[choice - 1].path)
    if console.is_terminal:
        with circle_status(f"Importing world into '{s.name}'..."):
            backups.world_import(s, path)
    else:
        backups.world_import(s, path)


def datetime_fmt(ts):
    from datetime import datetime
    return f"{datetime.fromtimestamp(ts):%Y-%m-%d}"


@world_app.command("rename")
def world_rename(new: str = typer.Argument(..., help="New world name, e.g. survival-world.")):
    """Rename the world (its folder and level-name). Stop the server first."""
    servers.rename_world(one(), new)


@world_app.command("export")
def world_export(folder: str = typer.Argument("~/Downloads"),
                 singleplayer: bool = typer.Option(False, "--singleplayer", help="Copy it into your singleplayer saves instead of zipping it."),
                 to: Optional[str] = typer.Option(None, "--to", help="With --singleplayer: the saves folder to use.")):
    """Zip the world to share it, or copy it into your singleplayer saves (--singleplayer)."""
    s = one()
    if singleplayer:
        if console.is_terminal:
            with circle_status("Exporting world to singleplayer saves..."):
                worlds.export_singleplayer(s, to)
        else:
            worlds.export_singleplayer(s, to)
    else:
        if console.is_terminal:
            with circle_status(f"Exporting and compressing world for '{s.name}'..."):
                backups.world_export(s, folder)
        else:
            backups.world_export(s, folder)


@world_app.command("duplicate")
def world_duplicate(new: str = typer.Argument(..., help="Name of the new server."), port: Optional[int] = None):
    """Make a new server with a copy of this world, the same mods and settings. Stop this server first."""
    if console.is_terminal:
        with circle_status(f"Cloning server '{one().name}' to '{new}' (with world)..."):
            servers.clone(one().name, new, port, with_world=True)
    else:
        servers.clone(one().name, new, port, with_world=True)


@world_app.command("new")
def world_new(seed: Optional[str] = typer.Option(None, "--seed", help="Any text or number; empty = random."),
              kind: str = typer.Option("normal", "--type", help=f"One of: {', '.join(worlds.WORLD_TYPES)}, or same (keep level-type)."),
              name: Optional[str] = typer.Option(None, "--name", help="A new world folder name."),
              same_seed: bool = typer.Option(False, "--same-seed", help="Use the present world's seed again (not shown)."),
              backup: bool = typer.Option(True, "--backup/--no-backup", help="First make a full backup zip and check it."),
              keep_datapacks: bool = typer.Option(True, "--keep-datapacks/--no-datapacks",
                                                  help="Copy the world's data packs into the new one.")):
    """Put the world aside (into backups/) and make a new one the next time the server starts. Stop the server first."""
    s = one()
    more = {"same_seed": same_seed, "backup": backup, "keep_datapacks": keep_datapacks}
    if console.is_terminal:
        with circle_status(f"Setting up new world for '{s.name}'..."):
            worlds.new_world(s, seed, kind, name, **more)
    else:
        worlds.new_world(s, seed, kind, name, **more)


def compact_one(s, dry_run: bool = False, no_backup: bool = False, upgrade: bool = False):
    """Compact a single server's world and print summary."""
    action_label = "Analyzing" if dry_run else "Compacting"
    if console.is_terminal:
        with circle_status(f"{action_label} world files for '{s.name}'..."):
            res = worlds.compact_world(s, dry_run=dry_run, upgrade=upgrade, backup=not no_backup)
    else:
        res = worlds.compact_world(s, dry_run=dry_run, upgrade=upgrade, backup=not no_backup)

    saved_mb = res["saved_bytes"] / 2**20
    before_mb = res["before_bytes"] / 2**20
    after_mb = res["after_bytes"] / 2**20
    pct = (res["saved_bytes"] / res["before_bytes"] * 100) if res["before_bytes"] else 0.0

    console.print(f"[bold cyan]World for '{s.name}' ({s.label})[/]")
    console.print(f"  Scanned {res['files_scanned']} region file(s) ({res['chunks']:,} chunks)")
    if res["files_compacted"] > 0:
        console.print(f"  Compacted {res['files_compacted']} fragmented file(s)")
        console.print(f"  Size: {before_mb:.1f} MB -> {after_mb:.1f} MB")
        prefix = "Dry run: " if dry_run else ""
        console.print(f"[bold green]{OK}[/] {prefix}{saved_mb:.1f} MB saved ({pct:.1f}% reduction).")
        if dry_run:
            console.print("  [dim]Run without --dry-run to apply compaction.[/]")
    else:
        console.print(f"[bold green]{OK}[/] World is already fully compacted (0 bytes to save).")
    return res


@world_app.command("compact")
def world_compact(which: Optional[str] = which_arg(),
                  dry_run: bool = typer.Option(False, "--dry-run", help="Analyze potential savings without writing changes."),
                  no_backup: bool = typer.Option(False, "--no-backup", help="Skip the pre-compaction backup."),
                  upgrade: bool = typer.Option(False, "--upgrade", help="Also run Minecraft's --forceUpgrade to upgrade chunk schemas & lighting.")):
    """Defragment and compact region (.mca) files to reclaim disk space: mc world compact."""
    pick(which)
    chosen = targets(True)
    if console.is_terminal and len(chosen) > 1:
        core.batch_start("Compacting worlds", total=len(chosen), status=f"Compacting '{chosen[0].name}'...")
        try:
            for i, s in enumerate(chosen):
                core.batch_update(completed=i, status=f"Compacting '{s.name}'...")
                if i:
                    core.batch_print("")
                compact_one(s, dry_run=dry_run, no_backup=no_backup, upgrade=upgrade)
                core.batch_update(completed=i + 1)
        finally:
            core.batch_finish(status="Compaction complete")
        return
    for i, s in enumerate(chosen):
        if i:
            console.print()
        compact_one(s, dry_run=dry_run, no_backup=no_backup, upgrade=upgrade)


@world_app.command("optimize")
def world_optimize(which: Optional[str] = which_arg(),
                   dry_run: bool = typer.Option(False, "--dry-run", help="Analyze potential savings without writing changes."),
                   no_backup: bool = typer.Option(False, "--no-backup", help="Skip the pre-compaction backup."),
                   upgrade: bool = typer.Option(False, "--upgrade", help="Also run Minecraft's --forceUpgrade to upgrade chunk schemas & lighting.")):
    """Optimize and compact world files: mc world optimize."""
    return world_compact(which=which, dry_run=dry_run, no_backup=no_backup, upgrade=upgrade)


@app.command("compact", hidden=True)
def compact_alias(which: Optional[str] = which_arg(),
                  dry_run: bool = typer.Option(False, "--dry-run"),
                  no_backup: bool = typer.Option(False, "--no-backup"),
                  upgrade: bool = typer.Option(False, "--upgrade")):
    """Alias for: mc world compact."""
    return world_compact(which=which, dry_run=dry_run, no_backup=no_backup, upgrade=upgrade)


@app.command("optimize-world", hidden=True)
def optimize_world_alias(which: Optional[str] = which_arg(),
                         dry_run: bool = typer.Option(False, "--dry-run"),
                         no_backup: bool = typer.Option(False, "--no-backup"),
                         upgrade: bool = typer.Option(False, "--upgrade")):
    """Alias for: mc world optimize."""
    return world_compact(which=which, dry_run=dry_run, no_backup=no_backup, upgrade=upgrade)


# ---------- health & sharing ----------
@app.command()
def doctor():
    """Check for lag, VPN, firewall, port and security problems."""
    tgt = targets(True) if STATE["target"] else all_servers()
    if console.is_terminal:
        with circle_status("Running system & network diagnostics..."):
            checks = network.doctor(tgt, auth=True)
    else:
        checks = network.doctor(tgt, auth=True)
    group = None
    for c in checks:
        if c.group != group:
            group = c.group
            console.print(f"[bold cyan]{group}[/]")
        console.print((f"{GOOD} " if c.good else "[yellow]![/] ") + c.message)
        if c.fix:
            console.print(f"    [dim]-> {c.fix}[/]")
    bad = sum(not c.good for c in checks)
    console.print("\n" + ("[green]All good![/]" if not bad else f"[yellow]{bad} thing(s) to look at above.[/]"))
    for s in tgt:                                      # one line each: the whole answer is `mc health`
        try:
            text, level = health.verdict(health.report(s))
        except Exception:                              # noqa: BLE001 - the verdict is a bonus; the checks above are the doctor
            continue
        console.print(Text(f"Health of '{s.name}': {text}" + ("" if level == health.OK else f"   (details: mc -s {s.name} health)")),
                      style={health.OK: "green", health.WARN: "yellow", health.BAD: "red"}[level])


HEALTH_STYLE = {health.OK: "green", health.WARN: "yellow", health.BAD: "red", health.NOTE: "cyan"}


def show_health(s, online):
    if console.is_terminal:
        with circle_status(f"Evaluating health of '{s.name}'..."):
            items = health.report(s, online=online)
    else:
        items = health.report(s, online=online)
    console.print(Text(f"Health of '{s.name}' ({s.label})"), style="bold cyan")
    for level, text in health.lines(items):
        console.print(Text(text), style=HEALTH_STYLE[level] if not text.startswith("==") else "bold", soft_wrap=True)
    text, level = health.verdict(items)
    console.print(Text(f"Verdict: {text}"), style="bold " + HEALTH_STYLE[level])
    return level


@app.command("health")
def health_cmd(watch: bool = typer.Option(False, "--watch", help="Redraw every 5 seconds, with the last hour of tick time and RAM."),
               updates: bool = typer.Option(False, "--updates", help="Also ask Modrinth whether mods have updates (needs the internet).")):
    """One traffic-light answer: is the server healthy, and if not, what to do (speed, memory, disk, crashes, backups, mods, security)."""
    s = one()
    if not watch:
        if show_health(s, updates) == health.BAD:
            raise typer.Exit(1)
        return
    import time as _time
    try:
        while True:
            console.clear()
            show_health(s, updates)
            for label, spark in health.sparklines(s).items():
                console.print(Text(f"{label:<16}{spark}"))
            console.print(Text("Ctrl+C to leave."), style="dim")
            _time.sleep(5)
    except KeyboardInterrupt:
        pass


@app.command("sysinfo")
def sysinfo_cmd(show_ip: bool = typer.Option(False, "--show-ip", help="Also show this Mac's Wi-Fi address (hidden mode otherwise keeps it out).")):
    """This Mac and every server in one place: system, CPU, RAM, disk, power, Java, tmux, Docker, mc version, join addresses."""
    if console.is_terminal:
        with circle_status("Gathering system information..."):
            lines = health.sysinfo_lines(all_servers(), show_ip)
    else:
        lines = health.sysinfo_lines(all_servers(), show_ip)
    for line in lines:
        console.print(Text(line), soft_wrap=True)


@app.command("tune")
def tune_cmd(apply: bool = typer.Option(False, "--apply", help="Install the missing mods (the world is backed up first if one works on chunk data)."),
             prerelease: bool = typer.Option(False, "--prerelease", help="With --apply: also accept alpha and beta builds (C2ME is often one).")):
    """Check the speed mods (chunks, game logic, memory, many players) and the Mac, and install the missing mods with --apply."""
    s = one()
    if prerelease and not apply:
        die("--prerelease goes with --apply.")
    console.print(f"Speed for '{s.name}' ({s.label})", markup=False, style="bold cyan")
    if apply:
        if console.is_terminal:
            with circle_status(f"Applying speed mods for '{s.name}'..."):
                done, left = tune.apply(s, prerelease)
        else:
            done, left = tune.apply(s, prerelease)
        for title, why in left:
            console.print(f"[!] {title} left out: {why}", markup=False, style="yellow")
        if done:
            bad = moddoctor.problems(moddoctor.check(s))
            if bad:
                console.print(f"[!] {len(bad)} mod problem(s) after the install, e.g. {bad[0].message}  ->  mc -s {s.name} mods doctor --fix",
                              markup=False, style="yellow")
            _restart_hint(s)
    if console.is_terminal and not apply:
        with circle_status(f"Analyzing speed & booster mods for '{s.name}'..."):
            check_res = tune.check(s)
    else:
        check_res = tune.check(s)
    for style, text in tune.lines(s, check_res):
        console.print(text, markup=False, style=style or None)
    if not apply and check_res.missing:
        console.print(f"\nInstall what is missing: mc -s {s.name} tune --apply", markup=False)


pregen_app = typer.Typer(help="Make the land around spawn ahead of time with Chunky, so exploring new terrain isn't slow.", no_args_is_help=True)
app.add_typer(pregen_app, name="pregen")


@pregen_app.command("start")
def pregen_start(radius: int = typer.Option(pregen.DEFAULT_RADIUS, "--radius", help=f"Blocks from spawn in every direction ({pregen.MIN_RADIUS} to {pregen.MAX_RADIUS}).")):
    """Pre-generate the world around spawn (installs Chunky first if it is missing)."""
    s = one()
    if console.is_terminal:
        with circle_status(f"Checking Chunky & starting pre-generation on '{s.name}'..."):
            ensured = pregen.ensure(s)
    else:
        ensured = pregen.ensure(s)
    if not ensured:
        if s.up():
            _restart_hint(s)
            console.print(f"Then run this again: mc -s {s.name} pregen start --radius {radius}", markup=False)
        else:
            console.print(f"Chunky is installed. Start the server, then run this again: mc -s {s.name} start", markup=False)
        return
    console.print(pregen.start(s, radius), markup=False)
    console.print(f"It runs on its own, using the CPU: best while nobody plays. Follow it: mc -s {s.name} pregen status", markup=False)


@pregen_app.command("status")
def pregen_status():
    """How far the pre-generation has got."""
    console.print(pregen.status(one()), markup=False)


@pregen_app.command("pause")
def pregen_pause():
    """Pause the pre-generation (continue it with: pregen resume)."""
    console.print(pregen.pause(one()), markup=False)


@pregen_app.command("resume")
def pregen_resume():
    """Carry on with a paused pre-generation."""
    console.print(pregen.resume(one()), markup=False)


@pregen_app.command("cancel")
def pregen_cancel():
    """Stop the pre-generation for good (what is made so far stays)."""
    console.print(pregen.cancel(one()), markup=False)


@app.command()
def speedtest(samples: int = typer.Option(8, "-n", "--samples", min=1, max=60, help="Pings per address."),
              internet: bool = typer.Option(False, "--internet", help="Also test this Mac's internet speed (about 20 s, uses bandwidth)."),
              players_only: bool = typer.Option(False, "--players", help="Only the connected players' latency (instant).")):
    """Latency to the server, to each address people join by, and to each connected player."""
    s = one()
    if players_only:
        s.require_up()
        return console.print("\n".join(speed.format_players(speed.players_latency(s))), markup=False, highlight=False)
    if console.is_terminal:
        with circle_status("Running latency speedtest..."):
            report = speed.run(s, samples, internet, say=lambda text: None)
    else:
        report = speed.run(s, samples, internet, say=lambda text: console.print(f"[dim]{text}[/]"))
    console.print("\n" + speed.format_report(report), markup=False, highlight=False)


share_app = typer.Typer(help="Invite message for friends, and how they find your server (hidden, or by a local name).")
app.add_typer(share_app, name="share")


@share_app.callback(invoke_without_command=True)
def share_default(ctx: typer.Context,
                  show_ip: bool = typer.Option(False, "--show-ip", help="Show this Mac's Wi-Fi address even in hidden or local mode.")):
    """Copy an invite message for friends to the clipboard."""
    if ctx.invoked_subcommand is not None:
        return
    msg = network.invite(one(), live=True, show_ip=show_ip)
    console.print(msg, markup=False)
    if platform.copy_to_clipboard(msg):
        console.print(f"{GOOD} Copied to clipboard.")


@app.command("private")
def private_cmd():
    """Hide this Mac: friends join only through the internet address (the same as: mc share mode hidden)."""
    share_mode("hidden")


@app.command("lan")
def lan_cmd():
    """Let friends on your Wi-Fi join by a name, not the number (the same as: mc share mode local)."""
    share_mode("local")


@share_app.command("mode")
def share_mode(choice: Optional[str] = typer.Argument(None, metavar="[hidden|local]")):
    """Show or choose how friends find your server: hidden (only the Docker VPN address) or local (a name, not the number)."""
    if choice is None:
        current = sharing.mode()
        fallback = "not chosen (the invite shows this Mac's Wi-Fi address)"
        console.print(f"Share mode: {current or fallback}", markup=False)
        for name, text in sharing.MODES.items():
            console.print(f"  {name:<7}{text}", markup=False)
        return console.print("Choose one: mc share mode hidden|local", markup=False)
    restart = sharing.set_mode(choice, say=lambda msg: console.print(f"[ok] {msg}", markup=False, style="green"))
    for name in restart:
        console.print(f"Restart '{name}' to apply it: mc -s {name} restart   (warn players first: "
                      f"mc -s {name} restart --in 2m)", markup=False, style="yellow")


# ---------- removed: playit tunnel ----------
@app.command("tunnel", hidden=True, context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def tunnel_removed():
    """(removed) The playit.gg tunnel is gone."""
    die("The playit tunnel was removed. Internet play now uses ProtonVPN port forwarding: mc vpn")


# ---------- game features ----------
@app.command("do")
def do_cmd(action: Optional[str] = typer.Argument(None, autocompletion=complete_actions, help="What to do. Without it, every action is listed."),
           words: Optional[List[str]] = typer.Argument(None, help="Its details, e.g. a player name."),
           yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask before an action that cannot be undone.")):
    """Do one admin thing: mc do heal Steve, mc do day, mc do count-entities. Without an action, lists them all."""
    if action is None:
        for group in admin_actions.GROUPS:
            console.print(Text(group), style="bold cyan")
            for a in (a for a in admin_actions.ACTIONS if a.group == group):
                console.print(Text(f"  {admin_actions.usage(a)[6:]:<34}{a.label}" + ("  (asks first)" if a.danger else "")), soft_wrap=True)
        return
    chosen = admin_actions.BY_KEY.get(action)
    if chosen is None:
        die(f"No action '{action}'. See them all: mc do")
    s = one()
    words = list(words or [])
    for p in chosen.params[len(words):]:                       # whatever was left out is asked for, where somebody can answer
        if p.default is not None or not interactive():
            continue
        if p.kind == "player":
            online = players.online(s)
            words.append(pick_one("Players online", online, str, "Who? Give a player name.") if online else typer.prompt(p.label))
        else:
            words.append(typer.prompt(p.label + (f" ({', '.join(p.choices)})" if p.choices else "")))
    admin_actions.values_for(chosen, words)                  # everything is checked before anybody is asked to confirm
    if chosen.danger and not yes:
        typer.confirm(f"{chosen.danger} Do it on '{s.name}'?", abort=True)
    if console.is_terminal:
        with circle_status(f"Running {chosen.label.lower()} on '{s.name}'..."):
            admin_actions.run(s, action, words)
    else:
        admin_actions.run(s, action, words)


@app.command("chat")
def chat_cmd(search: Optional[str] = typer.Option(None, "--search", help="Look for a word in the chat of the current and the older logs."),
             since: Optional[str] = typer.Option(None, "--since", help="With --search: only this far back (30m, 12h, 2d, 1w)."),
             limit: int = typer.Option(200, "--limit", help="With --search: at most this many lines (the newest)."),
             send: Optional[str] = typer.Option(None, "--send", help="Say something in the game as [Admin] and leave."),
             talk: bool = typer.Option(False, "--talk", help="Follow the chat and send what you type.")):
    """The chat on its own: follow it live (Ctrl+C leaves), search the old logs (--search), or say something (--send, --talk)."""
    s = one()
    if search is not None:
        rows = chat.search(s, search, since, max(1, limit))
        for when, name, text in rows:
            console.print(Text(f"{when:%Y-%m-%d %H:%M}  <{name}> {text}"), soft_wrap=True)
        return console.print(Text(f"{len(rows)} line(s)." if rows else "Nothing found."), style="dim")
    if send is not None:
        return console.print(Text(chat.send(s, send)), soft_wrap=True)
    style = {"chat": "", "join": "green", "leave": "dim"}

    def show(when, kind, text):
        console.print(Text(f"[{when}] {text}"), style=style.get(kind, ""), soft_wrap=True)
    for row in chat.recent(s):
        show(*row)
    console.print(Text("Following the chat" + (" (type to talk; an empty line or Ctrl+D leaves)" if talk else " (Ctrl+C leaves)")), style="dim")
    try:
        if not talk:
            return chat.follow(s, show)
        import threading
        done = threading.Event()
        threading.Thread(target=chat.follow, args=(s, show, done.is_set), daemon=True).start()
        try:
            while True:
                line = input("")
                if not line.strip():
                    break
                chat.send(s, line)
        except EOFError:
            pass
        finally:
            done.set()
    except KeyboardInterrupt:
        pass


game_app = typer.Typer(help="In-game helpers: time, weather, modes, teleports, items, border, who's where, stats, feed.")
app.add_typer(game_app, name="game")


@game_app.command("time")
def game_time(value: str = typer.Argument(..., help="day | noon | night | midnight | sunrise | sunset | 0-24000")):
    """Set the time of day."""
    game.set_time(one(), value)


@game_app.command("weather")
def game_weather(kind: str = typer.Argument(..., help="clear | rain | thunder"),
                 minutes: Optional[int] = typer.Argument(None, help="How long (default: Minecraft's choice).")):
    """Change the weather."""
    game.set_weather(one(), kind, minutes)


@game_app.command("mode")
def game_mode(mode: str = typer.Argument(..., help="survival | creative | adventure | spectator"), name: str = typer.Argument(...)):
    """Set a player's game mode: mc game mode creative Steve"""
    game.gamemode(one(), mode, name)


@game_app.command("tp")
def game_tp(who: str, target: List[str] = typer.Argument(..., help="a player, or x y z")):
    """Teleport a player to another player or to coordinates."""
    game.teleport(one(), who, tuple(target))


@game_app.command("give")
def game_give(name: str, thing: str, count: int = typer.Argument(1)):
    """Give a player items: mc game give Steve diamond 16"""
    game.give(one(), name, thing, count)


@game_app.command("seed")
def game_seed():
    """Show the world seed."""
    game.seed(one())


@game_app.command("save")
def game_save():
    """Flush the world to disk right now (no backup)."""
    game.save(one())


@game_app.command("border")
def game_border(size: Optional[int] = typer.Argument(None, help="New diameter in blocks."),
                seconds: int = typer.Option(0, "--over", help="Shrink/grow gradually over this many seconds."),
                center: Optional[List[float]] = typer.Option(None, "--center", help="x z (give it twice: --center 0 --center 0)")):
    """Show the world border, or set its size."""
    game.border(one(), size, seconds, tuple(center) if center else None)


@game_app.command("spawn")
def game_spawn(x: int, y: int, z: int):
    """Set the world spawn point."""
    game.set_spawn(one(), x, y, z)


@game_app.command("where")
def game_where(name: Optional[str] = typer.Argument(None, help="A player; omit for everyone online.")):
    """Where players are (coordinates + dimension)."""
    s = one()
    found = {name: game.where(s, name)} if name else game.where_everyone(s)
    if not found:
        return console.print("Nobody is online.")
    for who, pos in found.items():
        console.print(f"[bold]{who}[/]  " + (f"{pos['x']:.0f}, {pos['y']:.0f}, {pos['z']:.0f}  [dim]{pos['dimension']}[/]"
                                           if pos else "[dim]not online[/]"))


@game_app.command("top")
def game_top(stat: str = typer.Argument("playtime", help="playtime | deaths | mobs | walked | jumps"),
             n: int = typer.Option(10, "-n")):
    """Leaderboard from the world's stats (works while the server is stopped)."""
    rows = game.leaderboard(one(), stat, n)
    if not rows:
        return console.print("No stats yet: players need to have played.")
    t = Table(box=None, header_style="bold cyan", pad_edge=False)
    for col in ("#", "PLAYER", stat.upper()):
        t.add_column(col)
    for i, (who, value) in enumerate(rows, 1):
        t.add_row(str(i), who, game.format_stat(stat, value))
    console.print(t)


FEED_STYLE = {"join": "green", "leave": "dim", "chat": "white", "advancement": "yellow", "death": "red"}


@game_app.command("feed")
def game_feed(lines: int = typer.Argument(25)):
    """Recent joins, leaves, chat, advancements and deaths."""
    events = game.feed(one(), lines)
    if not events:
        return console.print("Nothing yet.")
    for when, kind, text in events:
        console.print(f"[dim]{escape(str(when))}[/] [{FEED_STYLE[kind]}]{escape(text)}[/]", markup=True, highlight=False)     # chat can hold [x]


@game_app.command("info")
def game_info():
    """World summary: version, seed, day, border, difficulty, who's online."""
    s = one()
    d = game.overview(s)
    console.print(f"[bold cyan]{s.name}[/]  {d['version']}  |  {d['difficulty']}  |  default mode {d['mode']}"
                  + ("  |  [red]hardcore[/]" if d["hardcore"] else "") + "")
    console.print(f"World on disk: {d['world_mb']} MB  |  view distance {d['view']}")
    if "seed" in d:
        console.print(f"Seed {d['seed']}  |  day {d['day']}  |  {d['border']}")
        console.print("Online: " + (", ".join(d["online"]) or "nobody"))
    else:
        console.print("[dim]Start the server to see seed, day, border and who's online.[/]")


# ---------- docker vpn (internet play via ProtonVPN port forwarding) ----------
vpn_app = typer.Typer(help="Internet play: ProtonVPN port forwarding in Docker (paid Proton plan). Friends join the VPN's "
                           "IP and forwarded port; the Mac stays off the VPN so LAN play keeps working.")
app.add_typer(vpn_app, name="vpn")


@vpn_app.callback(invoke_without_command=True)
def vpn_default(ctx: typer.Context):
    if ctx.invoked_subcommand is not None:
        return
    vpn_status()


@vpn_app.command("status")
def vpn_status():
    """Show the VPN, the forwarder, the internet address and what is wrong (same as plain `mc vpn`)."""
    if console.is_terminal:
        with circle_status("Checking VPN status..."):
            st = vpn.status()
    else:
        st = vpn.status()
    if not st["docker"]:
        return console.print("[yellow]![/] Docker isn't running (or isn't installed).")
    if not st["configured"]:
        return console.print("[yellow]![/] Not set up. Run: [bold]mc vpn setup[/]")
    names = {vpn.VPN: "VPN", vpn.FORWARD: "forwarder"}
    for name, label in names.items():
        stt = st["containers"][name]
        console.print(f"{label:<10} {state_text('running' if stt == 'running' else 'stopped')} ({name}: {stt})")
    country, city = vpn.place()
    console.print(f"VPN health {st['vpn_health']}" + (f" | exit {st['exit']}" if "exit" in st else "")
                  + f" | set to exit in {vpn.describe_place(country, city)}", markup=False)
    if st.get("public"):
        lag = speed.address_latency(st["public"])
        console.print(f"Friends join '{st['forward_server']}' at [bold]{st['public']}[/]" + (f" | {lag}" if lag else ""))
        if note := vpn.server_down_note():
            console.print(Text("! " + note, style="yellow"))
    elif st["containers"][vpn.VPN] == "running":
        if st.get("vpn_health") == "healthy":
            console.print(f"[yellow]![/] {vpn.NEED_NATPMP}")
            console.print("gluetun said:" + ("" if (clues := vpn.forward_clues()) else " nothing about port forwarding (mc vpn logs vpn)"),
                          markup=False)
            for line in clues:
                console.print("  " + line, markup=False)
            console.print("Check the whole path with: mc vpn test", markup=False)
        else:
            if not platform.vpn_active():
                console.print("[yellow]![/] The VPN cannot connect because plain WireGuard UDP is blocked on this network.\n"
                              "    Turn on Proton VPN on this Mac (enable 'Allow LAN connections' in its settings), then: mc vpn fix", markup=False)
            else:
                console.print(f"[yellow]![/] The VPN isn't healthy ({st.get('vpn_health')}). See: mc vpn logs vpn\n    Repair it: mc vpn fix", markup=False)
    if st["containers"][vpn.VPN] == "running":
        console.print(f"Sign-in proxy {state_text('running' if st.get('proxy_up') else 'stopped')} "
                      f"({vpn.PROXY_HOST}:{vpn.PROXY_PORT}; launcher settings: mc vpn proxy)")
        if st.get("vpn_health") != "healthy":
            console.print(Text("! The VPN isn't healthy. Repair it: mc fix"), style="yellow")


@vpn_app.command("setup")
def vpn_setup(key: Optional[str] = typer.Option(None, "--key", help="ProtonVPN WireGuard private key."),
              country: Optional[str] = typer.Option(None, "--country", help="Exit country (needs P2P servers; paid plan). "
                                                    "Default: the saved one, else Proton picks. 'any' clears it."),
              city: Optional[str] = typer.Option(None, "--city", help="Exit city inside that country, e.g. Amsterdam: a nearer "
                                                 "city means less lag. 'any' clears it."),
              openvpn: bool = typer.Option(False, "--openvpn", help="Connect the container with OpenVPN over TCP instead of WireGuard: "
                                           "gets through a managed Wi-Fi that drops WireGuard, so this Mac needs no Proton VPN."),
              user: Optional[str] = typer.Option(None, "--user", help="With --openvpn: Proton's OpenVPN user name (asked if missing)."),
              password: Optional[str] = typer.Option(None, "--password", help="With --openvpn: Proton's OpenVPN password "
                                                     "(asked, hidden, if missing; a typed one stays in your shell history).")):
    """Save your ProtonVPN WireGuard key (made with NAT-PMP / Port Forwarding ticked) and turn the Docker VPN on.
    With a key already saved, `--country` / `--city` alone just change where the VPN exits. `--openvpn` uses Proton's OpenVPN
    login (account.proton.me -> VPN -> OpenVPN / IKEv2) over TCP instead, for a firewall that blocks WireGuard."""
    if openvpn or user is not None or password is not None:
        if user is None:
            user = typer.prompt("Proton OpenVPN user name (account.proton.me -> VPN -> OpenVPN / IKEv2)")
        if password is None:
            password = typer.prompt("Proton OpenVPN password", hide_input=True)
        if country is None and not vpn.place()[0]:
            country = typer.prompt("Exit country, near your friends for less lag (e.g. Netherlands; empty = Proton picks)",
                                   default="", show_default=False)
        vpn.setup_openvpn(user, password, country, city)
        return
    if key is None and vpn.configured() and (country or city is not None):
        vpn.set_place(country, city)
        return
    if key is None:
        key = typer.prompt("ProtonVPN WireGuard private key", hide_input=True)
        if country is None and not vpn.place()[0]:       # no country chosen yet: ask, rather than let Proton pick a far one
            country = typer.prompt("Exit country, near your friends for less lag (e.g. Netherlands; empty = Proton picks)",
                                   default="", show_default=False)
    vpn.setup(key, country, city)


@vpn_app.command("start")
def vpn_start(): vpn.start()


@vpn_app.command("stop")
def vpn_stop(
    target: Optional[str] = typer.Argument(
        None,
        help="Pass 'all' to stop all running servers/worlds as well as the VPN.",
        autocompletion=lambda: ["all"]
    ),
    all_flag: bool = typer.Option(False, "--all", "-a", help="Stop all running servers/worlds as well as the VPN.")
):
    """Stop the VPN stack, or pass 'all' to stop all running worlds and the VPN: mc vpn stop all."""
    target_clean = (target or "").strip().lower()
    stop_all = all_flag or target_clean in ("all", "worlds")
    if target is not None and target_clean not in ("all", "worlds"):
        die(f"Unknown target '{target}'. Use 'mc vpn stop' to stop only the VPN, or 'mc vpn stop all' to stop all servers and the VPN.")
    vpn.stop(stop_all=stop_all)


@vpn_app.command("address")
def vpn_address():
    """Show (and copy) the address friends use to join from the internet."""
    if console.is_terminal:
        with circle_status("Checking public address..."):
            addr = vpn.public_address(live=True)
    else:
        addr = vpn.public_address(live=True)
    if not addr:
        die("No internet address yet. Is the VPN running with port forwarding? See: mc vpn")
    console.print(f"{addr}  -> '{vpn.forward_server()}'", markup=False)
    if note := vpn.server_down_note():
        console.print(Text("! " + note, style="yellow"))
    if lag := speed.address_latency(addr):
        console.print(f"Last latency test: {lag}", markup=False)
    if platform.copy_to_clipboard(addr):
        console.print(f"{GOOD} Copied to clipboard.")


@vpn_app.command("proxy")
def vpn_proxy(copy: bool = typer.Option(False, "--copy", help="Copy the password to the clipboard.")):
    """Settings for your launcher's sign-in proxy (so Microsoft sign-in works without a Mac-wide VPN)."""
    info = vpn.proxy_info()
    for line in vpn.proxy_help(info):
        console.print(line, markup=False)
    if info["password"]:
        if copy and platform.copy_to_clipboard(info["password"]):
            console.print("[ok] Password copied to the clipboard.", markup=False, style="green")
        console.print("Check it works: mc net auth", markup=False)


@vpn_app.command("forward")
def vpn_forward(name: Optional[str] = typer.Argument(None, help="Server the internet address should lead to.")):
    """Choose which server the internet address leads to (Proton forwards one port, so one server is public)."""
    if name is None:
        return console.print(f"The internet address leads to '{vpn.forward_server()}'.", markup=False)
    vpn.set_forward_server(name)


def print_trace(steps, stop_line=True):
    """One hop per line (so grep and copy-paste keep the whole message); returns the first failing step, if any."""
    marks = {True: ("[ok]", "green"), False: ("[x]", "red"), None: ("[!]", "yellow")}
    for st in steps:
        mark, colour = marks[st.ok]
        line = Text.assemble((mark, colour), " " + st.what)
        if st.detail:
            line.append("  " + st.detail, style="dim")
        console.print(line, soft_wrap=True)
        if st.ok is False and st.fix:
            console.print(Text("    -> " + st.fix), soft_wrap=True)
    broken = next((st for st in steps if st.ok is False), None)
    if broken and stop_line:
        console.print(Text("Stops at: " + broken.what), style="bold", soft_wrap=True)
    return broken


fix_app = typer.Typer(help="Repair everything mc can, in order: Docker, servers, share mode, the internet path, voice chat. Safe to run any time. Also: mc fix all (and the mods), mc fix auto on|off (the agent does the mods by itself).")
app.add_typer(fix_app, name="fix")
NO_START_HELP = "Don't start the server the internet address leads to when it is stopped."


def _call_with_step(fn, *args, on_step=None, **kwargs):
    import inspect
    try:
        sig = inspect.signature(fn)
        if "on_step" in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            kwargs["on_step"] = on_step
    except Exception:
        pass
    return fn(*args, **kwargs)


def do_fix(no_start, mods):
    core.batch_start("Repairing system", total=8, status="Checking Docker & servers...")
    curr = [0]
    def _on_step(msg):
        curr[0] += 1
        core.batch_update(completed=curr[0], status=msg)
    try:
        steps = _call_with_step(repair.run, start_servers=not no_start, say=lambda m: core.batch_print(Text(m)), fix_mods=mods, on_step=_on_step)
    finally:
        core.batch_finish(status="Repairs complete")
    broken = print_trace(steps, stop_line=False)
    todo = [st for st in steps if st.ok is False]
    if todo:
        console.print(Text(f"{len(todo)} thing(s) still need you; the lines marked [x] say what to do."), style="bold", soft_wrap=True)
        raise typer.Exit(1)
    target = vpn.forward_server() if vpn.enabled() else default_server_name()
    if target and (srv := next((x for x in all_servers() if x.name == target), None)) is not None:
        console.print()
        console.print(network.invite(srv, live=True), markup=False)
    return broken


@fix_app.callback(invoke_without_command=True)
def fix_cmd(ctx: typer.Context, no_start: bool = typer.Option(False, "--no-start", help=NO_START_HELP)):
    """Repair everything mc can, in order: Docker, servers, share mode, the internet path, voice chat. Safe to run any time."""
    if ctx.invoked_subcommand is None:
        do_fix(no_start, mods=False)


@fix_app.command("all")
def fix_all(no_start: bool = typer.Option(False, "--no-start", help=NO_START_HELP)):
    """Everything `mc fix` does, plus the mods of every stopped server: missing libraries installed, old mods updated, junk moved to backups/."""
    do_fix(no_start, mods=True)


@fix_app.command("auto")
def fix_auto(state: Optional[str] = typer.Argument(None, metavar="[on|off]", help="on or off. Without it: show the setting.")):
    """Let the background agent repair the mods of stopped servers by itself (every 30 minutes). Off unless you turn it on."""
    from . import agent
    if state is None:
        on = repair.auto_enabled()
        console.print(f"Automatic repair is {'on' if on else 'off'}." + ("" if on else " Turn it on with: mc fix auto on"), markup=False)
        if on and not agent.agent_installed():
            console.print(Text("It needs the background agent: mc agent install"), style="yellow")
        return
    if state not in ("on", "off"):
        die("Use: mc fix auto on   or   mc fix auto off")
    core.save_setting("auto_fix", state == "on")
    console.print(f"{GOOD} Automatic repair {state}." + ("  The agent checks stopped servers' mods every 30 minutes; see what it did: mc events" if state == "on" else ""))
    if state == "on" and not agent.agent_installed():
        console.print(Text("It needs the background agent: mc agent install"), style="yellow")


@vpn_app.command("test")
def vpn_test():
    """Check every hop of the internet path (VPN, forwarded port, redirect, forwarder, server) and show where it stops."""
    core.batch_start("Testing internet path", total=12, status="Checking Docker & VPN...")
    curr = [0]
    def _on_step(msg):
        curr[0] += 1
        core.batch_update(completed=curr[0], status=msg)
    try:
        steps = _call_with_step(vpn.trace, on_step=_on_step)
    finally:
        core.batch_finish(status="Trace complete")
    if print_trace(steps):
        raise typer.Exit(1)
    console.print(Text("Every hop answers. If a friend still can't join, send me this output and `mc logs 30` from the moment they try."),
                  soft_wrap=True)


@vpn_app.command("fix")
def vpn_fix(start_server: bool = typer.Option(False, "--start-server", help="Also start the server the address leads to if it is stopped.")):
    """Check the internet path and repair it: recreates the VPN when the tunnel, port or forwarder is bad (the address changes), then checks again."""
    core.batch_start("Repairing internet path", total=12, status="Checking internet path...")
    curr = [0]
    def _on_step(msg):
        curr[0] += 1
        core.batch_update(completed=curr[0], status=msg)
    try:
        steps, actions = _call_with_step(vpn.fix, start_servers=start_server, say=lambda m: core.batch_print(Text(m)), on_step=_on_step)
    finally:
        core.batch_finish(status="Repair complete")
    broken = print_trace(steps)
    for a in actions:
        console.print(Text("Did: " + a))
    if broken and broken.what.startswith("Joining"):
        broken = None            # a test from this Mac alone proves nothing (Proton -> Proton); the hops above are what count
    if broken:
        if hint := vpn.fix_hint(steps):
            console.print(Text(hint), soft_wrap=True)
        elif broken.what.startswith("Server '"):
            console.print(Text(f"Start it: mc -s {vpn.forward_server()} start   (or: mc vpn fix --start-server)"))
        raise typer.Exit(1)
    if (addr := vpn.public_address(live=True)):
        console.print(Text(f"Friends join: {addr}"), style="bold")


@vpn_app.command("voice")
def vpn_voice(restart: bool = typer.Option(False, "--restart", help="Restart a running server now (players are warned 15 seconds ahead) "
                                                                   "so Simple Voice Chat reads its new address.")):
    """Simple Voice Chat through the internet address: where audio goes and the address players are given. Rewrites it when it is stale."""
    with circle_status("Checking Simple Voice Chat..."):
        mods = voice.servers_using_voice()
    if not mods:
        return console.print(Text("No server has Simple Voice Chat installed."))
    for s in mods:
        changed = voice.sync(s)
        route, vp = voice.route(s), voice.udp_port(s)
        conf, want = voice.props(s), voice.wanted(s)
        console.print(Text(f"{s.name}: audio goes " + ("through the internet address" if route == "vpn" else "straight to this Mac")
                           + f" (the mod's UDP port is {vp})"))
        if conf is None:
            console.print(Text("  its config file doesn't exist yet: start the server once"))
            continue
        console.print(Text(f"  voice_host: {conf.get('voice_host') or 'empty'}" + (f"   (just updated: {changed})" if changed else "")
                           + ("" if want in (None, conf.get('voice_host', '')) else f"   (should be {want or 'empty'}; mc leaves a hand-written value alone)")))
        pending = voice.pending_restart(s)
        if pending:
            console.print(Text("  the server restarts by itself once nobody is on it, so the mod reads the new address"))
        if restart and s.up() and (changed or pending):
            countdown.schedule(s, "restart", "15s")
    if route == "vpn":
        console.print(Text("Players need the Simple Voice Chat mod too. Check the whole path with: mc vpn test"))


@vpn_app.command("mtu")
def vpn_mtu(value: Optional[str] = typer.Argument(None, metavar="[SIZE|auto]",
                                                  help="Packet size of the container's tunnel, 1000-1420, or auto.")):
    """Show or set the container tunnel's packet size. A smaller one helps when this Mac's own VPN is on (a tunnel inside a tunnel)."""
    if value is not None:
        return vpn.set_mtu(value)
    now = vpn.mtu()
    console.print(Text(f"Packet size: {now if now else 'gluetun default (1400)'}"
                       + (" (chosen automatically: this Mac's own VPN is on)" if now == vpn.NESTED_MTU and core.setting("vpn_mtu") in (None, "auto") else "")))
    console.print(Text("Change it with: mc vpn mtu 1200   (then mc vpn start). Back to automatic: mc vpn mtu auto"))


@vpn_app.command("logs")
def vpn_logs(which: str = typer.Argument("vpn", help="vpn | forward"),
             lines: int = typer.Option(40, "-n")):
    """Show container logs (the forwarded port shows up in the vpn logs)."""
    name = {"vpn": vpn.VPN, "forward": vpn.FORWARD}.get(which)
    if not name:
        die("Choose one of: vpn, forward.")
    console.print(vpn.logs(name, lines), markup=False)


llm_app = typer.Typer(help="A small language model on this Mac (your own Ollama, or a copy in Docker) that reads a new "
                           "mod's page and explains things. mc only ever shows what it says.")
app.add_typer(llm_app, name="llm")


@llm_app.callback(invoke_without_command=True)
def llm_default(ctx: typer.Context):
    if ctx.invoked_subcommand is not None:
        return
    st = llm.status()
    if not st["allowed"]:
        console.print("Local model: off (mc has stopped using it). Turn it on: [bold]mc llm start[/]")
    elif not st["ready"] and st["host_installed"]:
        console.print("Local model: not running. Open the Ollama app on this Mac.")
    elif not st["ready"]:
        console.print("Local model: not running. mc uses the Ollama app when it is open. Without Ollama, "
                      "[bold]mc llm start[/] runs a copy in Docker (about 1 GB).")
    else:
        where = "a copy in Docker (" + llm.CONTAINER + ")" if st["source"] == "docker" else "the Ollama on this Mac"
        console.print(f"Local model {state_text('running')}  ({where}, {llm.HOST}:{llm.PORT}, this Mac only)", markup=True)
    missing = "mc llm start" if st["source"] == "docker" else f"ollama pull {st['model']}"
    console.print(f"Model: {st['model']}" + ("" if not st["ready"] else "  (downloaded)" if st["model_present"]
                                             else f"  (not downloaded yet: {missing})"), markup=False)
    others = [m for m in st["models"] if m != st["model"]]
    if others:
        console.print("Also downloaded: " + ", ".join(others) + "   (change with: mc llm model <name>)", markup=False)
    console.print("Notes on new mods: " + ("off  (mc llm notes on)" if not st["notes"] else
                                           "on" if st["enabled"] else "off until you run: mc llm start"), markup=False)


@llm_app.command("start")
def llm_start():
    """Use the Ollama on this Mac. Without one, run a copy in Docker (first time: downloads about 1 GB)."""
    with circle_status("Starting the local model..."):
        llm.start()


@llm_app.command("stop")
def llm_stop():
    """Stop using the model. Removes mc's own Docker copy only; your Ollama app is left running."""
    with circle_status("Stopping the local model..."):
        llm.stop()


@llm_app.command("model")
def llm_model(name: Optional[str] = typer.Argument(None, help="e.g. qwen2.5:1.5b or llama3.2:1b")):
    """Show or change the model (see ollama.com/library; a small one is plenty). Nothing is downloaded."""
    if name is None:
        return console.print(f"Model: {llm.model()}", markup=False)
    llm.set_model(name)


@llm_app.command("notes")
def llm_notes(state: str = typer.Argument(..., metavar="on|off")):
    """Turn the notes after each new mod install on or off (the model stays available for `mc mods explain`)."""
    if state not in ("on", "off"):
        die("Usage: mc llm notes on|off")
    core.save_setting("mod_notes", state == "on")
    console.print(f"Notes on new mods: {state}", markup=False)


net_app = typer.Typer(help="Network checks.")
app.add_typer(net_app, name="net")


@net_app.command("auth")
def net_auth():
    """Which Minecraft/Microsoft sign-in servers this network lets through, straight and via the Docker VPN proxy."""
    with circle_status("Testing sign-in servers (straight & via VPN proxy)..."):
        checks = network.auth_checks()
    group = None
    for c in checks:
        if c.group != group:
            group = c.group
            console.print(group, style="bold cyan", markup=False)
        console.print(("[ok] " if c.good else "[x] ") + c.message, markup=False, style="green" if c.good else "red")
        if c.fix:
            console.print(f"      -> {c.fix}", markup=False, style="dim")


@app.command("cat")
def cat_cmd(setting_: Optional[str] = typer.Argument(None, metavar="[on|off|all|often|always|normal|MOOD|AVATAR|N]")):
    """Show a cat. `mc cat off` / `mc cat on` turns the occasional cats after commands off/on; `mc cat often` / `mc cat always`
    makes them appear much more frequently; `mc cat all` is a gallery of every avatar and mood; `mc cat sleepy` / `mc cat pirate` pick a mood or an avatar."""
    if setting_ in ("on", "off"):
        cat.set_enabled(setting_ == "on")
        return console.print(f"Cats {setting_}." + (" (:" if setting_ == "on" else ""))
    if setting_ in ("often", "more"):
        cat.set_chance(0.5)
        return console.print("Cats set to appear often (50% of commands). (:")
    if setting_ == "always":
        cat.set_chance(1.0)
        return console.print("Cats set to appear after every command (100%). (:")
    if setting_ in ("normal", "default"):
        cat.set_chance(cat.CHANCE)
        return console.print("Cats set to normal frequency (18% of commands). (:")
    if setting_ and setting_.isdigit():
        count = min(max(int(setting_), 1), 20)
        for i in range(count):
            if i > 0:
                console.print()
            cat.show(console)
        return
    if setting_ == "all":
        return cat.gallery(console)
    if setting_ in cat.EMOTIONS:
        return cat.show(console, (setting_,))
    if setting_ in cat.AVATARS:
        return cat.show(console, avatar=setting_)
    if setting_:
        die(f"No such cat. Moods: {', '.join(cat.MOODS)}. Avatars: {', '.join(cat.AVATARS)}.")
    cat.show(console)


@app.command()
def up():
    """Start server(s) + the Docker VPN (internet play) when it's set up."""
    failed = start_each(targets(True))
    if vpn.enabled():
        vpn.start()
    else:
        console.print("[dim]Internet play is off (LAN works). Turn it on with: mc vpn setup[/]")
    if failed:
        die("Not everything started. " + " | ".join(failed))


@app.command()
def down(which: Optional[str] = which_arg(),
         force: bool = typer.Option(False, "--force", "-f", help=FORCE_HELP)):
    """Stop server(s); stops the Docker VPN when nothing else is running."""
    pick(which)
    failed = stop_each(targets(True), force=force)
    if vpn.enabled() and not any(s.up() for s in all_servers()):
        vpn.stop()
    if failed:
        die("Not everything stopped. " + " | ".join(failed))


# ---------- automation ----------
agent_app = typer.Typer(help="Background agent: autostart, crash restarts, schedules, notifications.")
app.add_typer(agent_app, name="agent")


@agent_app.callback(invoke_without_command=True)
def agent_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        from . import agent
        age = agent.heartbeat_age()
        if not agent.agent_installed():
            console.print("[yellow]![/] Agent not installed. Turn it on with: [bold]mc agent install[/]")
        elif age is not None and age < agent.STALE_AFTER:
            console.print(f"{GOOD} Agent running (last check {age:.0f}s ago).")
        else:
            exit_code = agent.launchd_last_exit()
            extra = f" (launchd last exit code {exit_code})" if exit_code else ""
            console.print(f"[yellow]![/] Agent installed but not checking in{extra}. See: mc agent logs")
        hours = agent.hold_hours()
        if hours is not None:
            console.print(f"[yellow]![/] Development hold is on ({hours:.1f} h): the agent keeps running old code when mcctl changes. "
                          "Apply the changes: [bold]mc agent reload[/]; end the hold: [bold]mc agent hold off[/]")
        if agent.legacy_installed():
            console.print("[yellow]![/] The agent is installed under its earlier name. Move it to the current one: [bold]mc agent install[/]")
        for s in all_servers():
            inst = s.inst
            bits = [b for b, on in (("autostart", inst.autostart), ("keep-alive", inst.keep_alive)) if on]
            bits += agent.describe(inst.schedules)
            if inst.idle_stop:
                bits.append(f"stop after {inst.idle_stop} min empty")
            console.print(f"  {s.name}: {', '.join(bits) or 'nothing automated'}")
        console.print(f"  notifications: crashes {'on' if core.setting('notifications', True) else 'off'}, "
                      f"player joins {'on' if core.setting('notify_joins', False) else 'off'}")


@agent_app.command("install")
def agent_install():
    """Start the agent now and at every login."""
    from . import agent
    agent.install()


@agent_app.command("uninstall")
def agent_uninstall():
    """Remove the agent."""
    from . import agent
    agent.uninstall()


@agent_app.command("hold")
def agent_hold(state: str = typer.Argument(..., help="on or off")):
    """Development switch: while on, the agent keeps running when mcctl's code changes (it used to restart on every save)."""
    from . import agent
    if state not in ("on", "off"):
        die("Say: mc agent hold on  or  mc agent hold off")
    agent.set_hold(state == "on")


@agent_app.command("reload")
def agent_reload():
    """Restart the agent now so it runs the current code (after a hold)."""
    from . import agent
    agent.reload()


@agent_app.command("run", hidden=True)
def agent_run():
    """Run the agent loop in the foreground (launchd uses this)."""
    from . import agent
    agent.run_forever()


menubar_app = typer.Typer(help="Menu bar icon (macOS): servers, Docker, VPN and players in a small popover.")
app.add_typer(menubar_app, name="menubar")


@menubar_app.callback(invoke_without_command=True)
def menubar_default(ctx: typer.Context, stay: bool = typer.Option(False, "--stay", help="Keep the icon even when no server is running.")):
    """Show the icon now. It also appears by itself when a server or the VPN starts, and leaves when both are off."""
    if ctx.invoked_subcommand is None:
        from . import menubar
        menubar.start(stay)


@menubar_app.command("run", hidden=True)
def menubar_run(stay: bool = typer.Option(False, "--stay")):
    """Run the icon in the foreground (what starting a server launches)."""
    from . import menubar
    menubar.run(stay)


@menubar_app.command("status")
def menubar_status():
    """Is the icon running, and where did it put itself on the screen."""
    from . import menubar
    menubar.status()


@menubar_app.command("preview")
def menubar_preview():
    """Draw the icon and every page into PNG files (logs/menubar-preview) to see how it really looks."""
    from . import menubar
    menubar.preview()


@menubar_app.command("restart")
def menubar_restart(stay: bool = typer.Option(False, "--stay", help="Keep the icon even when nothing is running.")):
    """Take the icon away and show it again, on the newest code."""
    from . import menubar
    menubar.restart(stay)


@menubar_app.command("stop")
def menubar_stop():
    """Take the icon away now (servers keep running)."""
    from . import menubar
    ok_ = menubar.stop()
    console.print(f"{GOOD} Menu bar icon stopped." if ok_ else "The menu bar icon isn't running.")


@menubar_app.command("on")
def menubar_on():
    """Show the icon whenever a server starts (the default)."""
    core.save_setting("menubar", True)
    console.print(f"{GOOD} The menu bar icon will show up whenever a server starts.")


@menubar_app.command("off")
def menubar_off():
    """Never show the icon by itself (mc menubar still works)."""
    from . import menubar
    core.save_setting("menubar", False)
    menubar.stop()
    console.print(f"{GOOD} The menu bar icon won't show up by itself. Show it when you want: mc menubar")


@agent_app.command("logs")
def agent_logs(follow: bool = typer.Option(False, "-f", "--follow")):
    """Show what the agent has been doing."""
    from . import agent
    if not agent.LOG_FILE.exists():
        die("No agent log yet.")
    if platform.IS_WIN or not os.path.exists("/usr/bin/tail"):
        platform.tail_file(agent.LOG_FILE, lines=40, follow=follow)
        return
    os.execv("/usr/bin/tail", ["tail", "-n", "40"] + (["-f"] if follow else []) + [str(agent.LOG_FILE)])


@agent_app.command("changes")
def agent_changes(lines: int = typer.Option(30, "-n", "--lines", help="Number of change lines to show.")):
    """Show what the background agent has changed and why."""
    from . import agent
    if not agent.CHANGES_LOG.exists() or agent.CHANGES_LOG.stat().st_size == 0:
        console.print("No agent changes recorded yet.")
        return
    for line in agent.CHANGES_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]:
        console.print(line, markup=False)


@agent_app.command("notify")
def agent_notify(what: str = typer.Argument(..., help="crashes or joins"), state: str = typer.Argument(..., help="on/off")):
    """Mac notifications for crashes or player joins."""
    key = {"crashes": "notifications", "joins": "notify_joins"}.get(what)
    if key is None or state not in ("on", "off"):
        die("Usage: mc agent notify crashes|joins on|off")
    core.save_setting(key, state == "on")
    console.print(f"{GOOD} {what} notifications {state}.")


@app.command()
def schedule(kind: Optional[str] = typer.Argument(None, help="backup or restart"),
             value: Optional[str] = typer.Argument(None, help="backup: 6h / 30m / 1d | restart: 05:00 | or off")):
    """Automatic backups / daily restarts: mc schedule backup 6h | mc schedule restart 05:00."""
    from . import agent
    s = one()
    if kind is None:
        items = agent.describe(s.inst.schedules)
        console.print(f"'{s.name}': " + (", ".join(items) if items else "no schedules")
                      + "\n[dim]Set: mc schedule backup 6h | mc schedule restart 05:00 | mc schedule backup off[/]")
        return
    agent.set_schedule(s, kind, value)


# ---------- remotes (Linux VPS over SSH) ----------
remote_app = typer.Typer(help="Remote machines (a VPS) you run mc on over SSH: mc -r vps status.")
app.add_typer(remote_app, name="remote")


@remote_app.callback(invoke_without_command=True)
def remote_default(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        remote_list()


@remote_app.command("list")
def remote_list():
    """Saved remotes."""
    from . import remote
    items = remote.load()
    if not items:
        console.print("No remotes yet. Add one: [bold]mc remote add vps user@host[/]")
    for name, r in items.items():
        console.print(f"[bold]{name}[/]  {remote.dest(r)}:{r['port']}  {r['path']}")


@remote_app.command("add")
def remote_add(name: str, target: str = typer.Argument(..., help="user@host"),
               path: str = typer.Option("~/minecraft", help="Where mc lives on the remote."),
               port: int = typer.Option(22, help="SSH port.")):
    """Save a remote."""
    from . import remote
    remote.add(name, target, path, port)


@remote_app.command("remove")
def remote_remove(name: Optional[str] = typer.Argument(None, autocompletion=complete_remotes)):
    """Forget a remote (touches nothing on it). Without a name, pick one from the list."""
    from . import remote
    remote.remove(name or pick_one("Remotes", remote.load(), str, "Which remote? See: mc remote"))


@remote_app.command("setup")
def remote_setup(name: Optional[str] = typer.Argument(None, autocompletion=complete_remotes)):
    """Install mc itself on the remote (copies the tool only, no worlds). Without a name, pick one from the list."""
    from . import remote
    target = name or pick_one("Remotes", remote.load(), str, "Which remote? See: mc remote")
    if console.is_terminal:
        with circle_status(f"Setting up mc on remote '{target}'..."):
            remote.setup(target)
    else:
        remote.setup(target)


@app.command()
def deploy(remote_name: str = typer.Argument(..., metavar="REMOTE", help="A saved remote (mc remote add)."),
           start: bool = typer.Option(False, "--start", help="Start it on the remote afterwards.")):
    """Copy a stopped server to a remote with rsync (never deletes anything remotely)."""
    from . import remote
    s = one()
    if console.is_terminal:
        with circle_status(f"Deploying '{s.name}' to remote '{remote_name}'..."):
            remote.deploy(s, remote_name, start=start)
    else:
        remote.deploy(s, remote_name, start=start)


# ---------- tool-wide config ----------
config_app = typer.Typer(help="Tool-wide settings (CurseForge API key, where mc serv is).")
app.add_typer(config_app, name="config")


@config_app.command("curseforge-key")
def config_cf_key(key: Optional[str] = typer.Argument(None, help="CurseForge API key from console.curseforge.com, or 'clear' to remove.")):
    """Set, view or clear the CurseForge API key (stored securely in .mc-settings.json with 0600 permissions)."""
    mods_curseforge_key(key)


@config_app.command("mcserve-url")
def config_mcserve_url(url: Optional[str] = typer.Argument(None, help="Address of mc serv on this Mac, such as localhost:8081, or 'clear' for the usual one.")):
    """Show or change where mc looks for mc serv (the menu bar's "Open mc serv" uses it). This Mac's addresses only."""
    from . import menubar
    if url is None:
        console.print(f"mc looks for mc serv at {menubar.portal_address()}")
    else:
        saved = menubar.set_portal_address(menubar.PORTAL_DEFAULT if url == "clear" else url)
        console.print(f"{GOOD} mc serv address saved: {saved}")


# ---------- dashboard ----------
@app.command()
def dash():
    """Open the interactive dashboard."""
    from .tui.app import run
    run(STATE["target"])


# ---------- entry ----------
def pop_server_flag(argv):
    """Allow -s NAME anywhere (e.g. `mc start -s main`) by moving it to the front."""
    out, target, i = [], [], 0
    while i < len(argv):
        a = argv[i]
        if a in ("-s", "--server") and i + 1 < len(argv):
            target, i = ["-s", argv[i + 1]], i + 2
            continue
        if a.startswith("--server="):
            target = ["-s", a.split("=", 1)[1]]
        else:
            out.append(a)
        i += 1
    return target + out


def pop_remote_flag(argv):
    """Pull `-r NAME` / `--remote NAME` out of argv -> (name or None, rest)."""
    for i, a in enumerate(argv):
        if a in ("-r", "--remote") and i + 1 < len(argv):
            return argv[i + 1], argv[:i] + argv[i + 2:]
        if a.startswith("--remote="):
            return a.split("=", 1)[1], argv[:i] + argv[i + 1:]
    return None, argv


HELP_PANELS = {
    "Server": "start stop restart kill up down status servers create clone delete rename use set ram info cancel upgrade versions loaders runtime dash",
    "Console & Chat": "console chat cmd say tell logs crash events",
    "Players": "players player op deop kick ban unban ban-ip unban-ip bans whitelist blocklist access password cracked",
    "Game": "game do fly pregen",
    "Mods & Datapacks": "mods datapack pack tune config",
    "Worlds & Backups": "world backup",
    "Health": "health doctor fix res sysinfo support speedtest alerts",
    "Network & VPN": "vpn net share private lan",
    "Automation": "agent schedule menubar llm",
    "Remote": "remote deploy",
    "Help & Commands": "help commands",
}
PANEL_OF = {name: panel for panel, names in HELP_PANELS.items() for name in names.split()}


def group_help():
    """Sort `mc --help` into panels (Server, Players, Health, ...) instead of one long list. Anything not listed lands in Misc."""
    for info in app.registered_commands:
        name = info.name or info.callback.__name__.replace("_", "-")
        info.rich_help_panel = PANEL_OF.get(name, "Misc")
    for info in app.registered_groups:
        info.rich_help_panel = PANEL_OF.get(info.name, "Misc")
    order = {panel: i for i, panel in enumerate([*HELP_PANELS, "Misc"])}      # the panels in the order above; within one, definition order stays
    app.registered_commands.sort(key=lambda c: order[c.rich_help_panel])
    app.registered_groups.sort(key=lambda g: order[g.rich_help_panel])


group_help()


def run(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not os.environ.get("_MC_COMPLETE"):
        name, rest = pop_remote_flag(argv)
        if name:
            from . import remote
            try:
                sys.exit(remote.run_mc(name, rest))
            except Fail as e:
                console.print(f"{FAIL} {e}")
                sys.exit(1)
    if not os.environ.get("_MC_COMPLETE"):
        argv = pop_server_flag(argv)
    try:
        app(args=argv, prog_name="mc")
    except (Fail, KeyboardInterrupt, BrokenPipeError, Exception) as e:
        handle_error(e, argv)


def handle_error(e, argv):
    """What `mc` shows (and where it keeps the details) for an error that escaped a command. Always exits."""
    if isinstance(e, Fail):
        core.log_line("fail", e)
        console.print(f"{FAIL} {escape(str(e))}")
        sys.exit(1)
    if isinstance(e, KeyboardInterrupt):
        console.print()
        sys.exit(130)
    if isinstance(e, BrokenPipeError):                # `mc ... | head`: the reader left, nothing to report
        sys.exit(1)
    path = errlog.record(e, argv)                     # a bug: a short message for the person, the whole traceback in the log
    core.log_line("bug", f"{type(e).__name__}; see mc-errors.log")
    if os.environ.get("MC_DEBUG"):
        raise e
    console.print(f"{FAIL} Something went wrong: " + escape(f"{type(e).__name__}: {e}"))
    try:
        shown = path.relative_to(core.ROOT)
    except ValueError:
        shown = path
    console.print(escape(f"    Details are in {shown} (run with MC_DEBUG=1 to see the traceback here)."), style="dim")
    sys.exit(1)
