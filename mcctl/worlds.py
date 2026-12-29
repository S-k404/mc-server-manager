"""Worlds: what is in one (name, version, seed), which a server can open, listing them, a fresh one, singleplayer saves.

Nothing here destroys a world: whatever is replaced is moved into backups/ first (`backups.move_world_aside`), and a world made by a
newer Minecraft than the server runs is refused, because the server would damage it. `nbt.py` reads `level.dat`.
"""
import json
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import backups, datapacks, events, nbt, platform
from .atomic import write_atomic
from .core import die, dir_size, info, need_gb, ok, require_disk, safe_filename, warn

WORLD_TYPES = ("normal", "flat", "amplified", "large_biomes")
SEED_RE = re.compile(r"^[\w\- .,]{0,64}$")
JAR_PATTERNS = ("*.jar", ".fabric/server/**/*.jar", "libraries/net/minecraft/server/**/*.jar", "versions/**/*.jar")
MAX_JARS = 40


# ---------- reading level.dat ----------
def _summary(root):
    data = root.get("Data") if isinstance(root, dict) else None
    if not isinstance(data, dict):
        raise nbt.NbtError("there is no Data tag in it")
    settings = data.get("WorldGenSettings") if isinstance(data.get("WorldGenSettings"), dict) else {}
    seed = settings.get("seed", data.get("RandomSeed"))
    version = data.get("Version") if isinstance(data.get("Version"), dict) else {}
    played = data.get("LastPlayed")
    return {"name": data.get("LevelName") if isinstance(data.get("LevelName"), str) else None,
            "data_version": data.get("DataVersion") if isinstance(data.get("DataVersion"), int) else None,
            "version": version.get("Name") if isinstance(version.get("Name"), str) else None,
            "seed": seed if isinstance(seed, int) else None,
            "last_played": played / 1000 if isinstance(played, int) and played > 0 else None}


def read_level(path):
    """{'name', 'data_version', 'version', 'seed', 'last_played'} from a level.dat file, or None if it can't be read."""
    try:
        return _summary(nbt.load_file(path))
    except nbt.NbtError:
        return None


def read_seed(folder):
    """The seed of the world in `folder`, or None when it can't be read. Minecraft 26.1 and newer keep it in
    data/minecraft/world_gen_settings.dat, older ones in level.dat. A seed is private: don't print or log what this returns."""
    newer = Path(folder) / "data" / "minecraft" / "world_gen_settings.dat"
    if newer.is_file():
        try:
            data = nbt.load_file(newer).get("data")
        except nbt.NbtError:
            return None                     # never fall back to an older seed left behind in level.dat
        seed = data.get("seed") if isinstance(data, dict) else None
    else:
        seed = (read_level(Path(folder) / "level.dat") or {}).get("seed")
    return seed if isinstance(seed, int) else None


def read_level_in_zip(zpath):
    """The same for the first level.dat inside a world .zip, or None."""
    try:
        with zipfile.ZipFile(zpath) as z:
            names = sorted((n for n in z.namelist() if n.endswith("level.dat")), key=lambda n: (n.count("/"), n))
            if not names:
                return None
            info_ = z.getinfo(names[0])
            if info_.file_size > nbt.MAX_BYTES:
                return None
            return _summary(nbt.load_bytes(z.read(names[0])))
    except (OSError, zipfile.BadZipFile, nbt.NbtError):
        return None


def server_data_version(s):
    """The world data version this server writes (from `version.json` inside its Minecraft jar), or None when no jar says. The highest
    one wins, so a jar left from before an upgrade can't make a current world look too new."""
    best, seen = None, 0
    for pattern in JAR_PATTERNS:
        for jar in sorted(s.dir.glob(pattern)):
            seen += 1
            if seen > MAX_JARS or not jar.is_file():
                continue
            try:
                with zipfile.ZipFile(jar) as z:
                    raw = z.read("version.json") if "version.json" in z.namelist() else None
                if raw and len(raw) < 65536:
                    value = json.loads(raw).get("world_version")
                    if isinstance(value, int):
                        best = max(best or 0, value)
            except (OSError, zipfile.BadZipFile, ValueError, AttributeError):
                continue
    return best


def check_version(s, level):
    """('newer' | 'older' | 'same' | 'unknown', one sentence) comparing a world (as read_level gives it) with what the server runs."""
    theirs, ours = (level or {}).get("data_version"), server_data_version(s)
    made = (level or {}).get("version") or "an unknown version"
    if theirs is None or ours is None:
        return "unknown", "mc can't tell which Minecraft this world is from (it will be checked when the server opens it)."
    if theirs > ours:
        return "newer", (f"This world was saved by Minecraft {made}, which is newer than {s.version} on '{s.name}'. "
                         f"A server can't open a newer world safely. Upgrade the server first (mc upgrade), then import it.")
    if theirs < ours:
        return "older", f"This world is from Minecraft {made}; '{s.name}' ({s.version}) upgrades it when it first opens it. The old copy is kept in backups/."
    return "same", f"The world is from Minecraft {made}, like the server."


def refuse_if_newer(s, level_dat_path_or_level):
    """Die for a world newer than the server; warn for an older one. Takes a level.dat path or the dict from read_level."""
    level = read_level(level_dat_path_or_level) if isinstance(level_dat_path_or_level, (str, Path)) else level_dat_path_or_level
    verdict, text = check_version(s, level)
    if verdict == "newer":
        die(text)
    if verdict == "older":
        warn(text)
    return verdict


# ---------- listing ----------
@dataclass
class Row:
    kind: str                 # current | aside | backup
    name: str
    size_mb: float
    level: dict | None
    command: str              # what brings it back (empty for the current world)


def _describe(path):
    if path.is_dir():
        return read_level(path / "level.dat") or next((read_level(p) for p in sorted(path.glob("*/level.dat"))), None)
    return read_level_in_zip(path)


def list_worlds(s):
    """The world on disk, the worlds that were moved aside, and the backup zips, each with the command that brings it back."""
    rows = []
    if s.world_dir.exists():
        rows.append(Row("current", s.world_name, sum(dir_size(w) for w in s.world_dirs()) / 2**20, read_level(s.world_dir / "level.dat"), ""))
    for i, p in enumerate(backups.list_backups(s), 1):          # the same numbering `mc backup list` and `mc backup restore N` use
        kind = "aside" if p.is_dir() else "backup"                 # a folder is a world that was put aside; a zip is a backup
        size = dir_size(p) / 2**20 if p.is_dir() else backups.size_mb(p)
        rows.append(Row(kind, p.name, size, _describe(p), f"mc -s {s.name} backup restore {i}"))
    return rows


def format_row(r):
    bits = [f"{r.size_mb:,.0f} MB"]
    if r.level:
        if r.level.get("version"):
            bits.append(f"Minecraft {r.level['version']}")
        if r.level.get("seed") is not None:
            bits.append(f"seed {r.level['seed']}")
        if r.level.get("last_played"):
            bits.append(f"played {datetime.fromtimestamp(r.level['last_played']):%Y-%m-%d}")
    return " | ".join(bits)


# ---------- a fresh world ----------
def has_world(s):
    """True when the server has made a world: its folders hold something besides data packs."""
    return any(p.name not in ("datapacks", "session.lock", ".DS_Store")
               for d in s.world_dirs() if d.is_dir() for p in d.iterdir())


def _stage_datapacks(packs, stage):
    """Copy the old world's datapacks/ to `stage` (same disk) before anything is moved. Returns how many packs that is."""
    shutil.rmtree(stage, ignore_errors=True)            # left by a try that was killed: only ever a copy
    if not packs.is_dir():
        return 0
    try:
        stage.mkdir(parents=True)
        platform.clone_tree(packs, stage / "datapacks", ignore=shutil.ignore_patterns(".DS_Store"))       # follows links
    except OSError as e:
        die(f"The data packs couldn't be copied, so nothing was changed: {e}")
    return sum(1 for p in (stage / "datapacks").iterdir()
               if not p.name.startswith(".") and (p.is_dir() or p.suffix.lower() == ".zip"))


def _swap_worlds(s, stage, folder, seed, kind):
    """Move the old world aside, put the staged data packs in the new world's folder and write the settings: all of it or none.
    Returns what move_world_aside moved."""
    old = s.world_name
    props = s.dir / "server.properties"
    before = props.read_bytes() if props.exists() else None
    moved, fresh = [], None
    try:
        moved = backups.move_world_aside(s, "new-world")
        if (stage / "datapacks").is_dir():
            (s.dir / folder).mkdir()
            fresh = s.dir / folder
            (stage / "datapacks").rename(fresh / "datapacks")
        s.set_prop("level-seed", seed)
        if kind != "same":
            s.set_prop("level-type", f"minecraft:{kind}")
        if folder != old:
            s.set_prop("level-name", folder)
    except BaseException as e:
        try:
            if fresh is not None:
                shutil.rmtree(fresh)                     # only the copy of the data packs made a moment ago
            backups.put_world_back(moved)
        except OSError as again:
            die(f"The new world couldn't be set up, and the old one couldn't be put back. It is safe in "
                f"backups/{s.name}/{moved[0][1].name}: {again}")
        if before is not None:
            write_atomic(props, before)
        if isinstance(e, OSError):
            die(f"The new world couldn't be set up, so the old one was put back: {e}")
        raise
    return moved


def _forget_gone_packs(s, kept):
    """datapacks.lock.json lists the packs that came from Modrinth: drop the ones the new world doesn't have, or mc would call
    them installed (and `mc datapack update` would bring them back). The old list is kept beside the old world."""
    try:
        lock = datapacks.read_lock(s)
        here = set(datapacks.list_packs(s))
        left = {k: e for k, e in lock.items() if e.get("filename") in here}
        if left != lock:
            shutil.copy2(s.dir / datapacks.LOCK, s.backups_dir / f"{kept}.{datapacks.LOCK}")
            datapacks.write_lock(s, left)
    except Exception as e:              # noqa: BLE001 - the new world is set up: a bad list mustn't report that as failed
        warn(f"Couldn't update the list of data packs: {e}")


def new_world(s, seed=None, kind="normal", name=None, *, same_seed=False, backup=False, keep_datapacks=False):
    """Put the current world aside (into backups/) and set the server up to make a new one the next time it starts.

    kind "same" leaves level-type as it is (a type from a mod stays). same_seed uses the present world's seed. backup makes a
    full zip and checks it before anything is changed. keep_datapacks copies the old world's datapacks/ into the new world's
    folder, so the packs are there before the first terrain is made. When something fails, the old world and server.properties
    stay as they were. No seed, given or read, is printed or logged: a seed is private.
    Returns {"kept": the folder in backups/ or None, "backup": the zip's name or None, "datapacks": how many came along}."""
    kind = (kind or "normal").lower()
    if kind != "same" and kind not in WORLD_TYPES:
        die(f"The world type is one of: same, {', '.join(WORLD_TYPES)}.")
    seed = "" if seed is None else str(seed).strip()
    if not SEED_RE.match(seed):
        die("A seed is up to 64 letters, digits, spaces and - _ . , (no other characters).")
    if seed and same_seed:
        die("Ask for the same seed or give one, not both.")
    if name is not None:
        from .servers import check_world_name
        check_world_name(name)
    with s.op_lock("making a new world"):
        s.require_stopped("make a new world")
        folder = name or s.world_name
        if folder != s.world_name and any((s.dir / (folder + end)).exists() for end in ("", *backups.DIMENSION_SUFFIXES)):
            die(f"'{folder}' is already there in the server folder. Pick another name.")
        how = "with the seed you gave" if seed else ""
        if same_seed:
            found = read_seed(s.world_dir)
            if found is None:
                die("The seed of this world can't be read, so nothing was changed. Choose a random seed, or give one.")
            seed, how = str(found), "with the same seed"
        s.backups_dir.mkdir(parents=True, exist_ok=True)
        require_disk(s.backups_dir, need_gb(sum(dir_size(w) for w in s.world_dirs())), "keep the old world")
        made = None
        if backup and has_world(s):
            try:
                made = backups.make_backup(s, label="before-new-world")      # not "world-": pruning never removes it
            except OSError as e:
                die(f"The backup couldn't be made, so nothing was changed: {e}")
            if backups.status(made) != "verified":
                die("The backup failed its check, so nothing was changed. Fix the world or free disk space, then try again.")
        stage = s.state_dir / "new-world"
        try:
            packs = _stage_datapacks(s.world_dir / "datapacks", stage) if keep_datapacks else 0
            moved = _swap_worlds(s, stage, folder, seed, kind)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        kept = moved[0][1].name if moved else None
        if kept:
            _forget_gone_packs(s, kept)
    what = "a new world" if kind == "same" else f"a new {kind} world"
    events.add(s.name, "info", " ".join(x for x in ("new", "" if kind == "same" else kind, "world prepared", how) if x))
    ok(f"'{s.name}' will make {what}{' ' + how if how else ''} when it starts. The old one is kept in backups/.")
    if packs:
        info(f"  Data packs already in the new world's folder: {packs}")
    if s.has_mod("chunky"):
        info(f"  After the first start you can pre-generate it: mc -s {s.name} pregen start")
    return {"kept": kept, "backup": made.name if made else None, "datapacks": packs}


# ---------- singleplayer saves ----------
def singleplayer_roots(home=None):
    """Folders that hold singleplayer saves on this machine (the Minecraft launcher's, and Prism Launcher instances'), existing ones only."""
    home = Path(home) if home else Path.home()
    mac = sys.platform == "darwin"
    base = home / "Library" / "Application Support" if mac else home / ".local" / "share"
    candidates = [home / "Library" / "Application Support" / "minecraft" / "saves"] if mac else [home / ".minecraft" / "saves"]
    for instances in (base / "PrismLauncher" / "instances", base / "multimc" / "instances"):
        if instances.is_dir():
            for inst in sorted(instances.iterdir()):
                candidates += [inst / "minecraft" / "saves", inst / ".minecraft" / "saves"]
    return [p for p in candidates if p.is_dir()]


@dataclass
class Save:
    path: Path
    name: str
    version: str | None
    last_played: float | None
    source: str


def _source(root):
    """Where a saves folder belongs: 'Minecraft', or 'Prism: <instance>'."""
    if any(part in ("PrismLauncher", "multimc") for part in root.parts):
        instance = root.parent.parent.name if root.parent.name in ("minecraft", ".minecraft") else root.parent.name
        return f"Prism: {instance}"
    return "Minecraft"


def singleplayer_saves(home=None):
    """Every singleplayer world found, newest played first."""
    out = []
    for root in singleplayer_roots(home):
        for d in sorted(root.iterdir()):
            if d.is_dir() and (d / "level.dat").is_file():
                level = read_level(d / "level.dat") or {}
                out.append(Save(d, level.get("name") or d.name, level.get("version"), level.get("last_played"), _source(root)))
    return sorted(out, key=lambda x: x.last_played or 0, reverse=True)


def export_singleplayer(s, to=None):
    """Copy the world into a singleplayer saves folder (never over an existing save; a number is added). Paper's split Nether and End
    are put back where the game looks for them (DIM-1, DIM1). Returns the new folder."""
    with s.op_lock("exporting the world"):
        s.require_stopped("export its world")
        if not s.world_dir.exists():
            die(f"'{s.name}' has no world yet. Start it once first.")
        if to:
            saves = Path(to).expanduser().resolve()
            saves.mkdir(parents=True, exist_ok=True)
        else:
            roots = singleplayer_roots()
            if not roots:
                die("No singleplayer saves folder found. Give one: mc world export --singleplayer --to FOLDER")
            saves = roots[0]
        require_disk(saves, need_gb(sum(dir_size(w) for w in s.world_dirs())), "export the world")
        base = safe_filename(re.sub(r"[^\w\- .]", "_", s.world_name) or "world", "world name")
        dest, n = saves / base, 1
        while dest.exists():
            n += 1
            dest = saves / f"{base} ({n})"
        platform.clone_tree(s.world_dir, dest, ignore=shutil.ignore_patterns("session.lock"))
        if s.loader_info.separate_dimensions:
            for suffix, dim in (("_nether", "DIM-1"), ("_the_end", "DIM1")):
                src = s.dir / f"{s.world_name}{suffix}" / dim
                if src.is_dir() and not (dest / dim).exists():
                    platform.clone_tree(src, dest / dim, ignore=shutil.ignore_patterns("session.lock"))
    ok(f"Copied the world of '{s.name}' to {dest}")
    return dest


# ---------- world compaction & optimization ----------
FORCE_UPGRADE_LIMIT = 6 * 3600          # a big world takes hours to convert; a server killed half way through leaves it damaged


def compact_region_file(path: Path, dry_run: bool = False, name: str | None = None) -> tuple[int, int, int]:
    """Pack the chunks of an Anvil (.mca) region file together, without the unused sectors between them.
    Returns (original_bytes, new_bytes, chunk_count).

    Compaction only moves chunks. It never reads their contents (any compression, and the one-byte stub of an oversized chunk
    kept in a .mcc file, is copied as it is) and never decides that one is bad: when any header entry doesn't add up (into the
    header, past the end of the file, a length that doesn't fit its sectors) the whole file is left exactly as it was. So is a
    file whose header is blank while data follows it. Each file left alone for such a reason is named (`name`) in a warning."""
    def left_alone(why):
        warn(f"Left {name or path.name} as it was: {why}.")

    try:
        data = path.read_bytes()
    except OSError as e:
        left_alone(f"it couldn't be read ({e.strerror or e})")
        return 0, 0, 0

    orig_size = len(data)
    if orig_size < 8192:
        if orig_size:                               # an empty file is normal: the game makes them
            left_alone("it looks damaged (shorter than a region file's header)")
        return orig_size, orig_size, 0
    if orig_size > 8192 and data[:8192] == bytes(8192):
        left_alone("it looks damaged (its header is blank but data follows)")
        return orig_size, orig_size, 0

    chunks = []
    for i in range(1024):
        entry = data[i * 4 : i * 4 + 4]
        if entry == bytes(4):
            continue
        off, cnt = int.from_bytes(entry[:3], "big"), entry[3]
        start = off * 4096
        length = int.from_bytes(data[start : start + 4], "big")
        if off < 2 or start + 5 > orig_size or not 1 <= length <= cnt * 4096 - 4 or start + 4 + length > orig_size:
            left_alone("it looks damaged (a header entry doesn't add up)")
            return orig_size, orig_size, len(chunks)
        chunks.append((i, data[start : start + 4 + length], data[4096 + i * 4 : 4096 + i * 4 + 4]))

    if not chunks and orig_size > 8192 and path.parent.name == "region":
        # entities/ and poi/ files are emptied like this in play; a region file loses its chunks only by damage
        left_alone("it looks damaged (its header lists no chunks but data follows)")
        return orig_size, orig_size, 0

    # Reconstruct compacted file
    new_locations = bytearray(4096)
    new_timestamps = bytearray(4096)
    out_body = bytearray()
    current_sector = 2

    for idx, c_bytes, ts in chunks:
        sec_count = (len(c_bytes) + 4095) // 4096
        loc_offset = idx * 4
        new_locations[loc_offset : loc_offset + 4] = current_sector.to_bytes(3, "big") + bytes([sec_count])
        new_timestamps[loc_offset : loc_offset + 4] = ts
        out_body.extend(c_bytes)
        out_body.extend(b"\x00" * (sec_count * 4096 - len(c_bytes)))
        current_sector += sec_count

    compacted = bytes(new_locations) + bytes(new_timestamps) + bytes(out_body)
    new_size = len(compacted)
    if new_size >= orig_size:
        return orig_size, orig_size, len(chunks)
    if not dry_run:
        try:
            write_atomic(path, compacted)                  # on disk in full before it replaces the region file
        except OSError as e:
            left_alone(f"the smaller copy couldn't be written ({e.strerror or e})")
            return orig_size, orig_size, len(chunks)
    return orig_size, new_size, len(chunks)


def run_force_upgrade(s, backup=None):
    """Run the server with --forceUpgrade --eraseCache to convert legacy chunk formats and rebuild lighting. The server starts
    normally once it has converted the world, so "stop" is typed into its console straight away (it is read on the first tick)."""
    if s.docker:
        die("World force-upgrade via container is not supported offline. Run `mc world compact` without --upgrade.")
    from . import provision
    import subprocess
    inst = s.inst
    java = provision.ensure_java(inst.java_major)
    argv = [str(java), *s.java_flags(), "--forceUpgrade", "--eraseCache"]
    proc = subprocess.Popen(argv, cwd=str(s.dir), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, errors="replace")
    try:
        out, err = proc.communicate("stop\n", timeout=FORCE_UPGRADE_LIMIT)
    except BaseException as e:                              # too long, or Ctrl-C: ask it to stop (it saves), kill only if it won't
        proc.terminate()
        try:
            proc.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
        if isinstance(e, subprocess.TimeoutExpired):
            before = f"The backup taken before it is backups/{s.name}/{backup.name}." if backup else "No backup was taken before it."
            die(f"World upgrade of '{s.name}' did not finish in {FORCE_UPGRADE_LIMIT // 3600} hours and was stopped. {before}")
        raise
    if proc.returncode != 0:
        die(f"World upgrade failed (exit code {proc.returncode}): {(err or out or '')[-400:]}")


def compact_world(s, dry_run: bool = False, upgrade: bool = False, backup: bool = True, say=None):
    """Defragment and compact all .mca region files across all dimensions of server `s`."""
    s.require_stopped("compact its world")
    if not s.world_dir.exists():
        die(f"'{s.name}' has no world yet. Start it once first.")

    with s.op_lock("compacting the world"):
        s.require_stopped("compact its world")          # inside the lock: a start can't slip in between the check and the work
        made = None
        if backup and not dry_run:
            if say:
                say(f"Backing up '{s.name}' before compacting...")
            made = backups.make_backup(s, label="pre-compact")
            if backups.status(made) != "verified":
                die("The pre-compact backup failed verification, so nothing was changed. Fix the world or free disk space, "
                    "then retry.")
            backups.prune(s, s.inst.backup_keep, quiet=True)

        if upgrade and not dry_run:
            if say:
                say(f"Running Minecraft chunk upgrade (--forceUpgrade) on '{s.name}'...")
            run_force_upgrade(s, made)

        mca_files = []
        for d in s.world_dirs():
            mca_files.extend(sorted(d.rglob("*.mca")))

        total_files = len(mca_files)
        compacted_files = 0
        total_chunks = 0
        before_bytes = 0
        after_bytes = 0

        for p in mca_files:
            orig, new, chunks = compact_region_file(p, dry_run=dry_run, name=str(p.relative_to(s.dir)))
            before_bytes += orig
            after_bytes += new
            total_chunks += chunks
            if new < orig:
                compacted_files += 1

        if not dry_run:
            for d in s.world_dirs():
                for part in d.rglob("*.mca.part"):          # left by an interrupted compaction of an older mc
                    try:
                        part.unlink(missing_ok=True)
                    except OSError:
                        pass

        saved_bytes = max(0, before_bytes - after_bytes)
        if not dry_run and saved_bytes > 0:
            events.add(s.name, "compact", f"world compacted: {saved_bytes / 2**20:.1f} MB saved")

        return {
            "files_scanned": total_files,
            "files_compacted": compacted_files,
            "chunks": total_chunks,
            "before_bytes": before_bytes,
            "after_bytes": after_bytes,
            "saved_bytes": saved_bytes,
            "dry_run": dry_run,
            "upgraded": upgrade,
        }
