"""The server software mc can create and run (Fabric, Quilt, NeoForge, Forge, Paper, vanilla).

Pure data and small helpers, no network: downloads and version lookups live in provision.py. Everything that used to
ask "is this Fabric?" asks this table instead, so a new loader is one entry here plus its installer in provision.py.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Loader:
    key: str                        # stored in instance.json
    label: str                      # shown in the create dialog
    blurb: str                      # one line of "what is this / who is it for"
    content: str = ""               # folder that holds add-ons: "mods", "plugins", or "" (none)
    modrinth: tuple = ()            # Modrinth loader names used to search / update add-ons
    markers: tuple = ()             # files inside an add-on jar that prove it is built for this loader
    separate_dimensions: bool = False   # keeps the Nether / End in <level>_nether / <level>_the_end (Bukkit family)
    login_mods: bool = False        # EasyAuth can run on it (needed for offline/cracked accounts)
    installer: bool = False         # set up by running the loader's installer jar
    project_type: str = "mod"       # Modrinth project type to search: mod | plugin
    mrpack: str = ""                # this loader's key in a .mrpack's "dependencies" ("" = a client pack makes no sense for it)
    curseforge_types: tuple = ()    # CurseForge modLoaderType enum (1=Forge, 4=Fabric, 5=Quilt, 6=NeoForge)


LOADERS = {
    "fabric": Loader("fabric", "Fabric", "Mods. Light and fast; the best-supported mod loader for new versions.",
                     "mods", ("fabric",), ("fabric.mod.json",), login_mods=True, mrpack="fabric-loader",
                     curseforge_types=(4,)),
    "quilt": Loader("quilt", "Quilt", "Mods. Runs Fabric mods too, plus Quilt-only ones.",
                     "mods", ("quilt", "fabric"), ("quilt.mod.json", "fabric.mod.json"), login_mods=True, installer=True,
                     mrpack="quilt-loader", curseforge_types=(5, 4)),
    "neoforge": Loader("neoforge", "NeoForge", "Mods. Big content mods and modpacks (the successor to Forge).",
                       "mods", ("neoforge",), ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"), installer=True,
                       mrpack="neoforge", curseforge_types=(6, 1)),
    "forge": Loader("forge", "Forge", "Mods. The classic loader; older and large modpacks.",
                    "mods", ("forge",), ("META-INF/mods.toml",), installer=True, mrpack="forge",
                    curseforge_types=(1,)),
    "paper": Loader("paper", "Paper", "Plugins. Highest performance for survival / minigame servers; no client mods.",
                    "plugins", ("paper", "bukkit", "spigot"), ("plugin.yml", "paper-plugin.yml"),
                    separate_dimensions=True, project_type="plugin"),
    "vanilla": Loader("vanilla", "Vanilla", "No mods or plugins. The official server, unchanged."),
}
KEYS = tuple(LOADERS)


def get(key):
    return LOADERS.get(key) or LOADERS["vanilla"]


def pack_loader(dependencies):
    """(loader key, loader version) a .mrpack asks for, from its "dependencies" ({"minecraft": ..., "fabric-loader": ...}), else None."""
    for key, loader in LOADERS.items():
        if loader.mrpack and loader.mrpack in (dependencies or {}):
            return key, str(dependencies[loader.mrpack] or "") or None
    return None


def pack_loader_names():
    """Modrinth's loader names for every loader a modpack can be made for."""
    return [name for loader in LOADERS.values() if loader.mrpack for name in loader.modrinth[:1]]


def launch_args(inst):
    """Everything after the JVM flags: the jar or argument file that starts this loader, then `nogui`."""
    key = inst.loader
    if key == "fabric":
        return ["-jar", "fabric-server-launch.jar", "nogui"]
    if key == "quilt":
        return ["-jar", "quilt-server-launch.jar", "nogui"]
    if key == "neoforge":
        return [f"@libraries/net/neoforged/neoforge/{inst.loader_version}/unix_args.txt", "nogui"]
    if key == "forge":
        return [f"@libraries/net/minecraftforge/forge/{inst.mc_version}-{inst.loader_version}/unix_args.txt", "nogui"]
    return ["-jar", "server.jar", "nogui"]            # vanilla, and Paper (its jar is saved as server.jar)


COMPACT_HEADERS_JAVA = 25       # first Java where -XX:+UseCompactObjectHeaders is a product flag (JEP 519)


def uses_compact_headers(java_major, gc="g1", compact=True):
    """True when a server with this Java, collector and setting is started with compact object headers (see `gc_flags`)."""
    return bool(compact) and gc == "g1" and java_major >= COMPACT_HEADERS_JAVA


def gc_flags(ram_gb, gc="g1", java_major=0, compact=True):
    """JVM memory + garbage-collector flags. Measured on this project's `modded` server with a Chunky pregeneration
    (same speed, 33% less total pause and a 3.6x shorter worst pause than plain G1; ZGC pauses ~1 ms but is ~25% slower
    and uses ~70% more memory, so it is opt-in).

    `-XX:+UseCompactObjectHeaders` (smaller object headers: less heap, a little less CPU) is a product flag from Java 25 (JEP 519);
    on 24 it was experimental and an older JVM refuses to start with an option it does not know, so it needs `java_major >= 25`.
    It is added for G1 only, the combination this project's default uses. It is NOT measured on this Mac: to compare, run the same
    Chunky pregeneration (as in the 2026-10-02 G1 benchmark) with `mc set compact_headers false` and again with `true`, and look at
    `/tick query` and the heap in `mc stats`."""
    heap = [f"-Xms{ram_gb}G", f"-Xmx{ram_gb}G"]
    if gc == "zgc":
        return [*heap, "-XX:+UseZGC", "-XX:+DisableExplicitGC"]
    shared = ["-XX:+UseG1GC", "-XX:+ParallelRefProcEnabled", "-XX:MaxGCPauseMillis=200",
              "-XX:+UnlockExperimentalVMOptions", "-XX:+DisableExplicitGC", "-XX:G1HeapWastePercent=5",
              "-XX:G1MixedGCCountTarget=4", "-XX:G1MixedGCLiveThresholdPercent=90",
              "-XX:G1RSetUpdatingPauseTimePercent=5", "-XX:SurvivorRatio=32", "-XX:+PerfDisableSharedMem",
              "-XX:MaxTenuringThreshold=1"]
    if ram_gb >= 12:
        sized = ["-XX:G1NewSizePercent=40", "-XX:G1MaxNewSizePercent=50", "-XX:G1HeapRegionSize=16M",
                 "-XX:G1ReservePercent=15", "-XX:InitiatingHeapOccupancyPercent=20"]
    else:
        sized = ["-XX:G1NewSizePercent=30", "-XX:G1MaxNewSizePercent=40", "-XX:G1HeapRegionSize=8M",
                 "-XX:G1ReservePercent=20", "-XX:InitiatingHeapOccupancyPercent=15"]
    compact_flag = ["-XX:+UseCompactObjectHeaders"] if uses_compact_headers(java_major, gc, compact) else []
    return [*heap, *shared, *sized, *compact_flag]
