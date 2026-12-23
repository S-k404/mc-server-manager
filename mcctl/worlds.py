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

from . import backups, events, nbt, platform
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
def new_world(s, seed=None, kind="normal", name=None):
    """Put the current world aside (into backups/) and set the server up to make a new one the next time it starts."""
    kind = (kind or "normal").lower()
    if kind not in WORLD_TYPES:
        die(f"The world type is one of: {', '.join(WORLD_TYPES)}.")
    seed = "" if seed is None else str(seed).strip()
    if not SEED_RE.match(seed):
        die("A seed is up to 64 letters, digits, spaces and - _ . , (no other characters).")
    if name is not None:
        from .servers import check_world_name
        check_world_name(name)
    with s.op_lock("making a new world"):
        s.require_stopped("make a new world")
        s.backups_dir.mkdir(parents=True, exist_ok=True)
        require_disk(s.backups_dir, need_gb(sum(dir_size(w) for w in s.world_dirs())), "keep the old world")
        backups.move_world_aside(s, "new-world")
        s.set_prop("level-seed", seed)
        s.set_prop("level-type", f"minecraft:{kind}")
        if name and name != s.world_name:
            s.set_prop("level-name", name)
    events.add(s.name, "info", f"new {kind} world prepared" + (f" with seed {seed}" if seed else ""))
    ok(f"'{s.name}' will make a new {kind} world" + (f" (seed {seed})" if seed else "") + " when it starts. The old one is kept in backups/.")
    if s.has_mod("chunky"):
        info(f"  After the first start you can pre-generate it: mc -s {s.name} pregen start")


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
def compact_region_file(path: Path, dry_run: bool = False) -> tuple[int, int, int]:
    """Compact an Anvil (.mca) region file by packing valid chunks and removing unused dead sectors.
    Returns (original_bytes, new_bytes, chunk_count)."""
    try:
        data = path.read_bytes()
    except OSError:
        return 0, 0, 0

    orig_size = len(data)
    if orig_size < 8192:
        return orig_size, orig_size, 0

    locations = data[:4096]
    timestamps = data[4096:8192]

    valid_chunks = []
    for i in range(1024):
        loc_offset = i * 4
        off = (locations[loc_offset] << 16) | (locations[loc_offset + 1] << 8) | locations[loc_offset + 2]
        cnt = locations[loc_offset + 3]
        if off < 2 or cnt == 0:
            continue
        start = off * 4096
        if start + 4 > orig_size:
            continue
        chunk_len = int.from_bytes(data[start : start + 4], "big")
        total_chunk_bytes = chunk_len + 4
        if chunk_len <= 1 or start + total_chunk_bytes > orig_size:
            continue
        comp_type = data[start + 4]
        if (comp_type & 0x7F) not in (1, 2, 3):
            continue
        chunk_bytes = data[start : start + total_chunk_bytes]
        ts = timestamps[loc_offset : loc_offset + 4]
        valid_chunks.append((i, chunk_bytes, ts))

    # Reconstruct compacted file
    new_locations = bytearray(4096)
    new_timestamps = bytearray(4096)
    out_body = bytearray()
    current_sector = 2

    for idx, c_bytes, ts in valid_chunks:
        pad = (4096 - (len(c_bytes) % 4096)) % 4096
        sec_count = (len(c_bytes) + pad) // 4096
        if sec_count > 255:
            sec_count = 255
        loc_offset = idx * 4
        new_locations[loc_offset] = (current_sector >> 16) & 0xFF
        new_locations[loc_offset + 1] = (current_sector >> 8) & 0xFF
        new_locations[loc_offset + 2] = current_sector & 0xFF
        new_locations[loc_offset + 3] = sec_count
        new_timestamps[loc_offset : loc_offset + 4] = ts
        out_body.extend(c_bytes)
        if pad:
            out_body.extend(b"\x00" * pad)
        current_sector += sec_count

    compacted = bytes(new_locations) + bytes(new_timestamps) + bytes(out_body)
    new_size = len(compacted)

    if new_size < orig_size and not dry_run:
        part = path.with_name(path.name + ".part")
        try:
            part.write_bytes(compacted)
            part.replace(path)
        except OSError:
            part.unlink(missing_ok=True)
            return orig_size, orig_size, len(valid_chunks)

    return orig_size, new_size if new_size < orig_size else orig_size, len(valid_chunks)


def run_force_upgrade(s):
    """Run the server with --forceUpgrade --eraseCache to convert legacy chunk formats and rebuild lighting."""
    if s.docker:
        die("World force-upgrade via container is not supported offline. Run `mc world compact` without --upgrade.")
    from . import provision
    import subprocess
    inst = s.inst
    java = provision.ensure_java(inst.java_major)
    argv = [str(java), *s.java_flags(), "--forceUpgrade", "--eraseCache"]
    res = subprocess.run(argv, cwd=str(s.dir), capture_output=True, text=True, timeout=600)
    if res.returncode != 0:
        err = res.stderr[-400:] if res.stderr else res.stdout[-400:]
        die(f"World upgrade failed (exit code {res.returncode}): {err}")


def compact_world(s, dry_run: bool = False, upgrade: bool = False, backup: bool = True, say=None):
    """Defragment and compact all .mca region files across all dimensions of server `s`."""
    s.require_stopped("compact its world")
    if not s.world_dir.exists():
        die(f"'{s.name}' has no world yet. Start it once first.")

    with s.op_lock("compacting the world"):
        if backup and not dry_run:
            if say:
                say(f"Backing up '{s.name}' before compacting...")
            backups.make_backup(s, label="pre-compact")
            backups.prune(s, s.inst.backup_keep, quiet=True)

        if upgrade and not dry_run:
            if say:
                say(f"Running Minecraft chunk upgrade (--forceUpgrade) on '{s.name}'...")
            run_force_upgrade(s)

        mca_files = []
        for d in s.world_dirs():
            mca_files.extend(sorted(d.rglob("*.mca")))

        total_files = len(mca_files)
        compacted_files = 0
        total_chunks = 0
        before_bytes = 0
        after_bytes = 0

        for p in mca_files:
            orig, new, chunks = compact_region_file(p, dry_run=dry_run)
            before_bytes += orig
            after_bytes += new
            total_chunks += chunks
            if new < orig:
                compacted_files += 1

        if not dry_run:
            for d in s.world_dirs():
                for part in d.rglob("*.part"):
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
