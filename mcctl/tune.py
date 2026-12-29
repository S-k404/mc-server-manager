"""Speed (`mc tune`): why a server is slow, and the safe changes that make it faster.

Three things decide how fast chunks reach a player: making new terrain (CPU: noise, structures, lighting), reading chunks that were
saved, and sending them over the player's connection. Mods can speed up the first two and the network code; the link itself only a
lower view distance (or a better network) helps. Other mods make the game logic run faster (mobs, blocks, physics), the server use
less memory, or each extra player cost less. `check` reads the server's folder and asks nobody; `apply` installs what is missing
through `mods.add` (hash-checked, with required libraries), after a backup of the world when a mod that works on chunk data goes in.

Nothing here edits server.properties: view distance changes how the game plays, so it is only measured and explained. The same
goes for the Mac itself: Low Power Mode, a hot CPU and the battery are only read (`platform.power_notes`) and reported.
"""
from dataclasses import dataclass

from . import backups, events, loaders, moddoctor, mods, platform
from .core import Fail, info, ok

TUNABLE = ("fabric", "quilt")            # loaders these Fabric mods exist for; Quilt runs Fabric mods too

LIGHTING = ("starlight", "phosphor", "scalablelux")      # two lighting engines in one server fight; only one may be there


@dataclass(frozen=True)
class Booster:
    slug: str               # the Modrinth project
    ids: tuple              # what its jar calls itself in its own metadata (the slug is tried as well)
    title: str
    what: str               # one plain line: what gets faster
    stage: str              # generate | load | light | send (chunks) | tick | memory | players
    world: bool = False     # it works on chunk data, so a backup comes first


BOOSTERS = (
    Booster("krypton", ("krypton",), "Krypton", "packets are compressed and sent faster, so chunks reach players sooner", "send"),
    Booster("c2me-fabric", ("c2me",), "C2ME", "builds and loads chunks on several CPU cores instead of one", "generate", True),
    Booster("noisium", ("noisium",), "Noisium", "terrain noise for new chunks is calculated faster", "generate", True),
    Booster("scalablelux", ("scalablelux",), "ScalableLux", "chunk lighting is calculated faster", "light", True),
    Booster("lithium", ("lithium",), "Lithium", "game logic (mobs, blocks, physics) runs faster", "tick"),
    Booster("ferrite-core", ("ferritecore",), "FerriteCore", "the server uses less memory", "memory"),
    Booster("modernfix", ("modernfix",), "ModernFix", "faster start-up and less memory", "memory"),
    Booster("vmp-fabric", ("vmp",), "Very Many Players", "each extra player costs less (chunk sending, entity tracking)", "players"),
)

PREGEN = ("Walking into land nobody has seen is the slowest case: the server has to make the terrain first. Make it ahead of time "
          "with Chunky: mc -s {name} pregen start (it installs Chunky if needed, runs for a while and uses the CPU, so do it when "
          "nobody is playing).")


@dataclass(frozen=True)
class Item:
    booster: Booster
    state: str              # installed | missing | clash
    why: str = ""           # clash: the mod in the way


@dataclass(frozen=True)
class Java:
    major: int
    gc: str
    compact: bool           # the server's `compact_headers` setting

    @property
    def active(self):
        return loaders.uses_compact_headers(self.major, self.gc, self.compact)


@dataclass(frozen=True)
class Report:
    supported: bool
    reason: str = ""        # unsupported: why, in a sentence
    items: tuple = ()
    view: int = 0
    running: bool = False
    power: tuple = ()       # sentences about the Mac (Low Power Mode, throttled, on battery); same for every server
    java: Java | None = None

    @property
    def missing(self):
        return [i for i in self.items if i.state == "missing"]


def chunks_around(view):
    """Chunks a player is sent when the view distance is `view`: a square of side 2*view+1."""
    return (2 * view + 1) ** 2


def have(s):
    """Lower-case ids of everything the jars in mods/ provide, plus the slugs mc installed them as."""
    out = set()
    for m in moddoctor.scan(s):
        out |= {i.lower() for i in m.ids()}
    entries, _ = mods.read_lock(s)
    return out | {e.slug.lower() for e in entries.values()}


def view_distance(s):
    try:
        return max(2, int(s.prop("view-distance", "10")))
    except ValueError:
        return 10


def check(s):
    """What this server has and lacks for speed, and what the Mac is doing to it. Reads files (and asks the Mac's own `pmset`, a local
    command): no network, no console."""
    inst = s.inst
    about = {"power": tuple(platform.power_notes()), "java": Java(inst.java_major, inst.gc, inst.compact_headers)}
    if not s.loader_info.content:
        return Report(False, "Vanilla can't load mods. Create a Fabric server to use these: mc create <name> --loader fabric", **about)
    if inst.loader == "paper":
        return Report(False, "Paper already makes and sends chunks on several threads; there is nothing to add. "
                             "Lowering the view distance is the one thing left to do.", view=view_distance(s), running=s.up(), **about)
    if inst.loader not in TUNABLE:
        return Report(False, f"These mods are for Fabric and Quilt; {s.loader_info.label} isn't covered yet.",
                      view=view_distance(s), running=s.up(), **about)
    ids = have(s)
    items = []
    for b in BOOSTERS:
        if ids & {b.slug, *b.ids}:
            items.append(Item(b, "installed"))
            continue
        other = next((x for x in LIGHTING if b.stage == "light" and x in ids), "")
        items.append(Item(b, "clash", other) if other else Item(b, "missing"))
    return Report(True, items=tuple(items), view=view_distance(s), running=s.up(), **about)


def java_line(s, java):
    """(style, text) for the compact object headers of this server's Java, or None."""
    if java is None:
        return None
    if java.active:
        return "green", f"[ok] Java {java.major}: compact object headers on (less memory per object)"
    if java.major < loaders.COMPACT_HEADERS_JAVA:
        return "", f"Java {java.major}: compact object headers need Java {loaders.COMPACT_HEADERS_JAVA} or newer."
    if java.gc != "g1":
        return "", f"Java {java.major}: compact object headers are only used with the g1 collector (this server uses {java.gc})."
    return "yellow", (f"[!] Java {java.major}: compact object headers are off. Less memory per object with them on: "
                      f"mc -s {s.name} set compact_headers true (then restart)")


def lines(s, report):
    """The check as plain lines (marks [ok] / [!]; the caller must not read them as markup): (style, text) pairs."""
    out = []
    if not report.supported:
        out.append(("yellow", report.reason))
    out += [("yellow", f"[!] {note}") for note in report.power]
    for i in report.items:
        b = i.booster
        if i.state == "installed":
            out.append(("green", f"[ok] {b.title}: installed ({b.what})"))
        elif i.state == "clash":
            out.append(("yellow", f"[!] {b.title}: not installed, {i.why} is already the lighting engine here ({b.what})"))
        else:
            out.append(("yellow", f"[!] {b.title}: not installed ({b.what})"))
    line = java_line(s, report.java)
    if line:
        out.append(line)
    if report.view:
        n = chunks_around(report.view)
        out.append(("", f"View distance {report.view}: {n} chunks are sent to each player who joins or teleports "
                        f"(6 -> {chunks_around(6)}, 8 -> {chunks_around(8)}, 10 -> {chunks_around(10)}). On a slow link this is "
                        f"what limits it; lower it with: mc -s {s.name} set view-distance <n>"))
    if report.supported:
        out.append(("", PREGEN.format(name=s.name)))
    return out


def apply(s, prerelease=False):
    """Install the missing boosters. Returns (installed titles, [(title, why it was left out)]).

    A build that is only alpha or beta is left out unless `prerelease` (C2ME is often one): it can corrupt chunks, and chunks are
    the world. When anything that touches chunk data goes in and a world exists, it is backed up first."""
    report = check(s)
    if not report.supported:
        return [], []                       # the reason is in the report the caller shows
    left = [(i.booster.title, f"{i.why} is already the lighting engine") for i in report.items if i.state == "clash"]
    todo = []
    for i in report.missing:
        b = i.booster
        try:
            v = mods.latest_version(b.slug, s.version, s.loader_info.modrinth)
        except moddoctor.ODD_REPLY as e:
            left.append((b.title, f"couldn't ask Modrinth ({e})"))
            continue
        if not v:
            left.append((b.title, f"no {s.label} build yet"))
        elif v.get("version_type") != "release" and not prerelease:
            kind = v.get("version_type") or "test"
            left.append((b.title, f"its newest build for {s.version} is {'an' if kind[0] in 'aeiou' else 'a'} {kind} one "
                                  f"({v.get('version_number', '?')}); add --prerelease to take that risk"))
        else:
            todo.append(b)
    if todo and s.world_dir.exists() and any(b.world for b in todo):
        info(f"Backing up '{s.name}' before changing how chunks are made...")
        saved = backups.make_backup(s, label="before-tune")
        if backups.status(saved) != "verified":          # make_backup only warns when its own check fails: that is no backup
            raise Fail(f"The backup {saved.name} did not verify, so nothing was installed. Check it: mc -s {s.name} backup verify")
    for b in todo:                                       # one at a time: a download that fails leaves the others standing
        try:
            mods.add(s, [b.slug])
        except moddoctor.ODD_REPLY as e:
            left.append((b.title, f"the install stopped: {e}"))
    now = check(s)
    done = [i.booster.title for i in now.items if i.state == "installed" and i.booster in todo]
    said = {title for title, _ in left}
    left += [(b.title, "the download didn't finish (see above)") for b in todo if b.title not in done and b.title not in said]
    if done:
        events.add(s.name, "info", "chunk speed: installed " + ", ".join(done))
        ok(f"'{s.name}': installed {', '.join(done)}.")
    return done, left
