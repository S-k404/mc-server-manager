"""Mods (or Paper plugins) from Modrinth, matched to each server's Minecraft version + loader, tracked in mods.lock.json."""
import json
import shutil
import time
import urllib.error
import urllib.parse
from dataclasses import asdict, dataclass
from pathlib import Path

from . import modmeta, platform
from .atomic import write_atomic, write_json_atomic
from .core import Fail, dir_size, die, download, http, info, need_gb, ok, require_disk, safe_filename, sha1, warn

MODRINTH = "https://api.modrinth.com/v2"
LOCK = "mods.lock.json"


@dataclass
class ModEntry:
    project_id: str
    slug: str
    title: str
    version_id: str
    version_number: str
    filename: str
    sha1: str
    client_side: str = "unknown"
    server_side: str = "unknown"
    pinned: bool = False
    source: str = "modrinth"

    @property
    def players_need_it(self):
        return self.client_side == "required"


def require_modded(s):
    if not s.loader_info.content:
        die(f"'{s.name}' is a vanilla server and can't load mods or plugins. "
            "Create a Fabric or Paper one: mc create <name> --loader fabric")
    s.mods_dir.mkdir(exist_ok=True)


# ---------- lockfile ----------
def read_lock(s):
    p = s.dir / LOCK
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}, []
    return {k: ModEntry(**v) for k, v in data.get("mods", {}).items()}, data.get("manual", [])


def read_disabled(s):
    """{jar filename: its saved lock entry (a dict) or None for a manual jar} for the mods that were switched off (x.jar.disabled)."""
    try:
        raw = json.loads((s.dir / LOCK).read_text(encoding="utf-8", errors="replace")).get("disabled", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str)} if isinstance(raw, dict) else {}


def write_lock(s, entries, manual, disabled=None):
    """`disabled` (default: what the lockfile already holds, minus jars whose .disabled file is gone) keeps a switched-off mod's entry,
    so switching it on again needs no lookup."""
    p = s.dir / LOCK
    if disabled is None:
        disabled = {f: e for f, e in read_disabled(s).items() if (s.mods_dir / (f + ".disabled")).is_file()}
    data = {"schema": 1, "mc_version": s.version, "loader": s.loader,
            "mods": {k: asdict(v) for k, v in sorted(entries.items(), key=lambda kv: kv[1].slug)},
            "manual": sorted(manual), "disabled": disabled}
    write_json_atomic(p, data)


def sync(s):
    """Rebuild the lockfile from the jars actually in mods/. Returns (entries, manual filenames)."""
    require_modded(s)
    old, _ = read_lock(s)
    jars = {sha1(p): p for p in sorted(s.mods_dir.glob("*.jar"))}
    known_by_sha = {e.sha1: e for e in old.values()}
    for saved in read_disabled(s).values():                    # a mod just switched back on is known without asking anyone
        try:
            if saved:
                known_by_sha.setdefault(saved["sha1"], ModEntry(**saved))
        except (TypeError, KeyError):
            continue
    unknown = [h for h in jars if h not in known_by_sha]
    looked_up = {}
    if unknown:
        try:
            looked_up = http(f"{MODRINTH}/version_files", {"hashes": unknown, "algorithm": "sha1"})
        except (Fail, urllib.error.HTTPError):
            looked_up = {}
    projects = project_info({v["project_id"] for v in looked_up.values()})
    entries, manual = {}, []
    from . import curseforge
    cf_matches = {}
    cf_unresolved = [h for h in unknown if h not in looked_up]
    if cf_unresolved and curseforge.is_configured():
        try:
            fp_map = {curseforge.fingerprint_jar(jars[h]): h for h in cf_unresolved}
            cf_hits = curseforge.lookup_fingerprints(list(fp_map.keys()))
            for fp, match in cf_hits.items():
                if fp in fp_map:
                    cf_matches[fp_map[fp]] = match
        except Exception:
            cf_matches = {}

    for h, path in jars.items():
        if h in known_by_sha:
            e = known_by_sha[h]
            e.filename = path.name
            entries[e.project_id] = e
        elif h in looked_up:
            v = looked_up[h]
            p = projects.get(v["project_id"], {})
            pinned = old.get(v["project_id"]).pinned if v["project_id"] in old else False
            entries[v["project_id"]] = ModEntry(
                project_id=v["project_id"], slug=p.get("slug", v["project_id"]), title=p.get("title", path.stem),
                version_id=v["id"], version_number=v["version_number"], filename=path.name, sha1=h,
                client_side=p.get("client_side", "unknown"), server_side=p.get("server_side", "unknown"),
                pinned=pinned, source="modrinth")
        elif h in cf_matches:
            match = cf_matches[h]
            f_info = match.get("file", {})
            m_id = str(f_info.get("modId", match.get("id")))
            pinned = old.get(m_id).pinned if m_id in old else False
            entries[m_id] = ModEntry(
                project_id=m_id, slug=f"cf:{f_info.get('fileName', path.stem)}",
                title=f_info.get("displayName", path.stem),
                version_id=str(f_info.get("id", "")),
                version_number=str(f_info.get("displayName", "")),
                filename=path.name, sha1=h,
                pinned=pinned, source="curseforge")
        else:
            manual.append(path.name)
    write_lock(s, entries, manual)
    return entries, manual


def mod_ids(s, key):
    """The ids a mod calls itself (and what it provides), for a row of the mods table: `key` is a Modrinth slug, or a jar
    filename for a manually added mod. A mod names its config folder after its id, which is often not its Modrinth slug."""
    entries, _ = read_lock(s)
    filename = next((e.filename for e in entries.values() if e.slug == key), key if key.endswith(".jar") else None)
    path = s.mods_dir / filename if filename else None
    if not path or path.name != filename or not path.is_file():
        return []
    meta = modmeta.inspect(path, s.loader_info.markers)
    return [i for i in (meta.id, *(pid for pid, _ in meta.provides)) if i]


def project_info(ids):
    if not ids:
        return {}
    q = urllib.parse.quote(json.dumps(sorted(ids)))
    return {p["id"]: p for p in http(f"{MODRINTH}/projects?ids={q}")}


# ---------- queries ----------
def search(s, query, limit=15, source=None):
    require_modded(s)
    from . import curseforge
    if source == "curseforge" or query.startswith("cf:"):
        cf_query = query.removeprefix("cf:")
        hits = curseforge.search(cf_query, mc_version=s.version, loader=s.loader, limit=limit)
        return [{"title": h.get("name", ""), "slug": f"cf:{h.get('slug', h.get('id'))}",
                 "description": h.get("summary", ""),
                 "downloads": h.get("downloadCount", 0),
                 "client_side": "unknown",
                 "source": "curseforge"} for h in hits]

    info_ = s.loader_info
    facets = json.dumps([[f"versions:{s.version}"], [f"categories:{n}" for n in info_.modrinth],
                         ["server_side!=unsupported"], [f"project_type:{info_.project_type}"]])
    q = urllib.parse.urlencode({"query": query, "facets": facets, "limit": limit})
    hits = http(f"{MODRINTH}/search?{q}")["hits"]
    if source == "all" and curseforge.is_configured():
        cf_hits = curseforge.search(query, mc_version=s.version, loader=s.loader, limit=limit)
        hits += [{"title": h.get("name", ""), "slug": f"cf:{h.get('slug', h.get('id'))}",
                  "description": h.get("summary", ""),
                  "downloads": h.get("downloadCount", 0),
                  "client_side": "unknown",
                  "source": "curseforge"} for h in cf_hits]
    elif not hits and curseforge.is_configured():
        cf_hits = curseforge.search(query, mc_version=s.version, loader=s.loader, limit=limit)
        if cf_hits:
            hits = [{"title": h.get("name", ""), "slug": f"cf:{h.get('slug', h.get('id'))}",
                     "description": h.get("summary", ""),
                     "downloads": h.get("downloadCount", 0),
                     "client_side": "unknown",
                     "source": "curseforge"} for h in cf_hits]
    return hits


def compatible_versions(project, mc_version, loader):
    """Compatible builds for this Minecraft version and loader, releases first."""
    names = [loader] if isinstance(loader, str) else list(loader)
    params = urllib.parse.urlencode({"loaders": json.dumps(names), "game_versions": json.dumps([mc_version])})
    vs = http(f"{MODRINTH}/project/{urllib.parse.quote(project)}/version?{params}")
    releases = [v for v in vs if v.get("version_type") == "release"]
    others = [v for v in vs if v.get("version_type") != "release"]
    return releases + others


def latest_version(project, mc_version, loader):
    """Newest build for this Minecraft version. `loader` is one Modrinth loader name or a list of them."""
    return (compatible_versions(project, mc_version, loader) or [None])[0]


def jar_problems(s, jar_path, exclude=()):
    """Compatibility issues for a candidate jar against this server (Minecraft/Java/loader version and breaks), or [] if compatible."""
    from . import moddoctor
    meta = modmeta.inspect(jar_path, s.loader_info.markers)
    if meta.problem or not meta.kind:
        return []
    problems = []
    loader_ids = moddoctor.LOADER_IDS.get(s.loader, ())
    for need in moddoctor.active_needs(s, meta):
        if not need.required:
            continue
        if need.id == "minecraft" and modmeta.satisfies(s.version, need.range, need.style) is False:
            problems.append(f"needs Minecraft {need.range} (server runs {s.version})")
        elif need.id == "java" and modmeta.satisfies(str(s.inst.java_major), need.range, need.style) is False:
            problems.append(f"needs Java {need.range} (server runs Java {s.inst.java_major})")
        elif need.id in loader_ids and s.inst.loader_version and modmeta.satisfies(s.inst.loader_version, need.range, need.style) is False:
            problems.append(f"needs {s.loader_info.label} {need.range} (server runs {s.inst.loader_version})")
    if meta.breaks and s.mods_dir.is_dir():
        installed = moddoctor.scan(s, exclude=set(exclude) | {Path(jar_path).name})
        provided = {}
        for m in installed:
            for pid, ver in m.ids().items():
                provided.setdefault(pid, []).append((ver, m.file))
        for b in meta.breaks:
            for ver, jar in provided.get(b.id, []):
                if modmeta.satisfies(ver, b.range, b.style) is True:
                    problems.append(f"conflicts with {b.id} ({jar})")
    return problems


def primary_file(v):
    return next((f for f in v["files"] if f["primary"]), v["files"][0])


def updates_available(s):
    """{project_id: new Modrinth version} for unpinned mods with a newer build."""
    entries, _ = read_lock(s)
    if not entries:
        entries, _ = sync(s)
    # a jar somebody took out of mods/ by hand is not asked about (an update would bring it back)
    entries = {k: e for k, e in entries.items() if (s.mods_dir / e.filename).is_file()}
    hashes = [e.sha1 for e in entries.values() if not e.pinned]
    if not hashes:
        return {}
    latest = http(f"{MODRINTH}/version_files/update",
                  {"hashes": hashes, "algorithm": "sha1", "loaders": list(s.loader_info.modrinth),
                   "game_versions": [s.version]})
    by_sha = {e.sha1: e for e in entries.values()}
    return {by_sha[h].project_id: v for h, v in latest.items() if primary_file(v)["hashes"]["sha1"] != h}


# ---------- changes ----------
def fetch_version(v, folder):
    """Download one Modrinth version's main file into `folder` (hash-checked). The file name comes from the website and is
    refused unless it is a plain name. Returns the name."""
    f = primary_file(v)
    name = safe_filename(f["filename"], "mod file name")
    download(f["url"], Path(folder) / name, f["hashes"]["sha1"])
    return name


def install_version(s, v, title):
    name = fetch_version(v, s.mods_dir)
    ok(f"Installed {title} {v['version_number']}")
    return name


def add(s, names, _seen=None, notes=False, source=None):
    """Install mods (+ their required dependencies). `notes=True` (the CLI and dashboard) then has the local model read the
    page of each mod you asked for, if `mc llm start` was run; dependencies and starter mods are not read."""
    require_modded(s)
    if not names:
        die("Which mod? Find one with: mc mods search <words>")
    top = _seen is None
    if top:
        snapshot(s, "before adding " + ", ".join(names)[:60])
    requested = []
    seen = _seen if _seen is not None else set(read_lock(s)[0]) | set(sync(s)[0])
    from . import curseforge

    for name in names:
        is_cf = name.startswith("cf:") or source == "curseforge"
        cf_ident = name.removeprefix("cf:") if name.startswith("cf:") else name

        if is_cf:
            try:
                p = curseforge.get_mod(cf_ident)
                if not p:
                    warn(f"No CurseForge project '{cf_ident}'. Try: mc mods search cf:{cf_ident}")
                    continue
                cf_id_str = str(p["id"])
                cf_slug = p.get("slug", cf_id_str)
                title = p.get("name", cf_ident)
                if cf_id_str in seen or cf_slug in seen:
                    ok(f"{title} already installed.")
                    continue
                v = curseforge.latest_compatible_file(p["id"], s.version, s.loader)
                if not v:
                    warn(f"{title} has no compatible CurseForge build for Minecraft {s.version} on {s.loader_info.label}.")
                    continue
                curseforge.download_file(v, s.mods_dir, slug=cf_slug)
                ok(f"Installed {title} {v.get('displayName') or v.get('fileName')}")
                seen.add(cf_id_str)
                seen.add(cf_slug)
                requested.append({"title": title, "slug": f"cf:{cf_slug}"})
                deps = curseforge.file_required_dependencies(v)
                if deps:
                    info(f"  installing {len(deps)} required CurseForge dependenc{'y' if len(deps) == 1 else 'ies'}...")
                    add(s, [f"cf:{d}" for d in deps if str(d) not in seen], seen)
                continue
            except Fail as e:
                warn(f"CurseForge request for '{cf_ident}' failed: {e}")
                info(f"Checking Modrinth for '{cf_ident}' instead (no API key required)...")
                try:
                    p_mr = http(f"{MODRINTH}/project/{urllib.parse.quote(cf_ident)}")
                    if p_mr:
                        add(s, [cf_ident], seen)
                        continue
                except Exception:
                    pass
                continue

        try:
            p = http(f"{MODRINTH}/project/{urllib.parse.quote(name)}")
        except urllib.error.HTTPError:
            if curseforge.is_configured():
                cf_p = curseforge.get_mod(name)
                if cf_p:
                    info(f"'{name}' not on Modrinth; found on CurseForge ({cf_p.get('name')}). Installing...")
                    add(s, [f"cf:{cf_p.get('slug') or cf_p['id']}"], seen)
                    continue
            warn(f"No Modrinth project '{name}'. Try: mc mods search {name}")
            continue
        if p["id"] in seen:
            ok(f"{p['title']} already installed.")
            continue
        if p.get("server_side") == "unsupported":
            warn(f"{p['title']} is client-only; it does nothing on a server. Skipped.")
            continue
        v = latest_version(p["id"], s.version, s.loader_info.modrinth)
        if not v:
            warn(f"{p['title']} has no {s.label} build yet.")
            continue
        new_name = install_version(s, v, p["title"])
        probs = jar_problems(s, s.mods_dir / new_name)
        if probs:
            (s.mods_dir / new_name).unlink(missing_ok=True)
            chosen = None
            try:
                alts = [cand for cand in compatible_versions(p["id"], s.version, s.loader_info.modrinth)
                        if cand.get("id") != v.get("id")]
            except Exception:
                alts = []
            for cand in alts:
                cand_name = install_version(s, cand, p["title"])
                if not jar_problems(s, s.mods_dir / cand_name):
                    chosen = cand
                    break
                (s.mods_dir / cand_name).unlink(missing_ok=True)
            if chosen is None:
                warn(f"Skipped {p['title']}: {probs[0]}")
                continue
            v = chosen
        seen.add(p["id"])
        requested.append(p)
        if p.get("client_side") == "required":
            warn(f"{p['title']} must also be installed by every player.")
        deps = [d["project_id"] for d in (v.get("dependencies") or [])
                if d["dependency_type"] == "required" and d.get("project_id") and d["project_id"] not in seen]
        if deps:
            info(f"  installing {len(deps)} required dependenc{'y' if len(deps) == 1 else 'ies'}...")
            add(s, deps, seen)
    if top:
        sync(s)
        if notes and requested:
            from . import modnotes
            mr_items = [p for p in requested if not str(p.get("slug", "")).startswith("cf:") and "id" in p]
            if mr_items:
                modnotes.after_install([modnotes.item_from_project(p) for p in mr_items])


def find_entry(s, name):
    entries, manual = sync(s)
    for e in entries.values():
        if name in (e.slug, e.filename, e.project_id) or name.lower() == e.title.lower():
            return e, None
    for f in manual:
        if name in (f, f.removesuffix(".jar")):
            return None, f
    die(f"'{name}' is not installed. See: mc mods")


def add_jar(s, src):
    """Copy a mod/plugin .jar you downloaded yourself (CurseForge, GitHub, ...) into mods/ or plugins/. Never overwrites."""
    import os
    import shutil
    import zipfile
    from pathlib import Path
    require_modded(s)
    src = Path(os.path.expanduser(str(src))).resolve()
    if not src.is_file() or src.suffix.lower() != ".jar":
        die(f"{src.name}: pick a mod .jar file.")
    try:
        with zipfile.ZipFile(src) as z:
            names = set(z.namelist())
    except zipfile.BadZipFile:
        die(f"{src.name} isn't a valid jar.")
    info_ = s.loader_info
    if not names & set(info_.markers):
        die(f"{src.name} isn't a {info_.label} {'plugin' if info_.content == 'plugins' else 'mod'} "
            f"(no {' or '.join(info_.markers)} inside). On CurseForge pick the {info_.label} file for "
            f"Minecraft {s.inst.mc_version}.")
    dest = s.mods_dir / src.name
    if dest.exists():
        die(f"{src.name} is already in {info_.content}/ (mc never overwrites; remove it first).")
    s.mods_dir.mkdir(exist_ok=True)
    snapshot(s, "before adding " + src.name)
    platform.clone_file(src, dest)
    sync(s)
    ok(f"Added {src.name} (kept as a manual jar: mc can't auto-update it).")
    from . import moddoctor
    about = [f for f in moddoctor.check(s) if dest.name in (f.mod, f.need)]
    if moddoctor.problems(about):
        warn(f"{src.name} needs more before the server will start:")
    elif about:
        info(f"{src.name}: things to know")
    else:
        warn("A mod built for another Minecraft version can stop the server from starting; check its page says "
             f"{s.inst.mc_version}.")
    moddoctor.say(s, about)
    from . import modmeta, modnotes
    meta = modmeta.inspect(dest, s.loader_info.markers)
    modnotes.after_install([{"title": meta.title, "text": modnotes.page_text(meta.description)}])
    return dest.name


def remove(s, names):
    require_modded(s)
    if not names:
        die("Which mod? See installed ones with: mc mods")
    from . import moddoctor
    before = {moddoctor.key(f) for f in moddoctor.check(s)}
    snapshot(s, "before removing " + ", ".join(names)[:60])
    for name in names:
        e, manual_file = find_entry(s, name)
        filename = e.filename if e else manual_file
        kept = moddoctor.move_aside(s, filename, "removed with mc mods remove")      # nothing is deleted: it goes to backups/
        ok(f"Removed {e.title if e else filename}" + (f" (kept in backups/{s.name}/mods-removed/)" if kept else " (it was already gone)"))
    sync(s)
    broke = [f for f in moddoctor.check(s) if f.level == "error" and moddoctor.key(f) not in before]
    if broke:
        warn("That leaves other mods without something they need:")
        moddoctor.say(s, broke)


def update(s):
    require_modded(s)
    from . import moddoctor
    pending = updates_available(s)
    entries, _ = read_lock(s)
    if pending:
        snapshot(s, f"before updating {len(pending)} mod(s)")
    updated = 0
    seen = set(entries)
    new_deps = []
    for pid, v in pending.items():
        old = entries[pid]
        same_name = primary_file(v)["filename"] == old.filename
        backup_old = None
        if same_name and (s.mods_dir / old.filename).is_file():
            backup_old = s.mods_dir / (old.filename + ".mc-old")
            (s.mods_dir / old.filename).replace(backup_old)
        new_name = install_version(s, v, old.title)
        new_path = s.mods_dir / new_name
        probs = jar_problems(s, new_path, exclude={old.filename})
        if probs:
            new_path.unlink(missing_ok=True)
            if backup_old and backup_old.is_file():
                backup_old.replace(s.mods_dir / old.filename)
            warn(f"Skipped update for {old.title} ({v['version_number']}): {probs[0]}")
            continue
        if backup_old and backup_old.is_file():
            backup_old.unlink(missing_ok=True)
        elif new_name != old.filename:
            moddoctor.move_aside(s, old.filename, "replaced by an update")
        updated += 1
        for d in v.get("dependencies") or []:
            dpid = d.get("project_id")
            if d.get("dependency_type") == "required" and dpid and dpid not in seen and dpid not in new_deps:
                new_deps.append(dpid)
    if new_deps:
        info(f"  installing {len(new_deps)} new required dependenc{'y' if len(new_deps) == 1 else 'ies'}...")
        add(s, new_deps, seen)
    pinned = [e.title for e in entries.values() if e.pinned]
    sync(s)
    ok(f"'{s.name}': all mods up to date." if not updated else f"'{s.name}': updated {updated} mod(s).")
    if pinned:
        info(f"  pinned (not updated): {', '.join(pinned)}")
    return updated


def pin(s, name, pinned=True):
    e, manual_file = find_entry(s, name)
    if not e:
        die(f"{manual_file} isn't from Modrinth, so it's never auto-updated anyway.")
    entries, manual = read_lock(s)
    entries[e.project_id].pinned = pinned
    write_lock(s, entries, manual)
    ok(f"{e.title} {'pinned at ' + e.version_number if pinned else 'unpinned'}.")


# ---------- switching a mod off and on ----------
def disabled_files(s):
    """The jars that are switched off, as file names (x.jar.disabled)."""
    return sorted(p.name for p in s.mods_dir.glob("*.jar.disabled")) if s.mods_dir.is_dir() else []


def disable(s, name):
    """Switch a mod off without removing it: x.jar becomes x.jar.disabled, which no loader reads. The way to find which mod crashes a server."""
    require_modded(s)
    with s.op_lock("switching a mod off"):
        s.require_stopped("switch a mod off")
        e, manual_file = find_entry(s, name)
        filename = e.filename if e else manual_file
        src, dest = s.mods_dir / filename, s.mods_dir / (filename + ".disabled")
        if not src.is_file():
            die(f"{filename} is not in {s.mods_dir.name}/ any more.")
        if dest.exists():
            die(f"{dest.name} already exists; switch it on or remove it first.")
        snapshot(s, "before switching off " + filename)
        entries, manual = read_lock(s)
        src.rename(dest)
        if e:
            entries.pop(e.project_id, None)
        manual = [m for m in manual if m != filename]
        write_lock(s, entries, manual, {**read_disabled(s), filename: asdict(e) if e else None})
    ok(f"Switched off {e.title if e else filename}. Switch it back on: mc -s {s.name} mods enable {e.slug if e else filename}")
    from . import moddoctor
    broke = [f for f in moddoctor.check(s) if f.level == "error"]
    if broke:
        warn("With it off, other mods lack something they need:")
        moddoctor.say(s, broke)


def enable(s, name):
    """Switch a mod that was switched off back on."""
    require_modded(s)
    saved = read_disabled(s)
    with s.op_lock("switching a mod on"):
        s.require_stopped("switch a mod on")
        files = disabled_files(s)

        def names_of(f):
            jar = f.removesuffix(".disabled")
            e = saved.get(jar) or {}
            return {f, jar, jar.removesuffix(".jar"), e.get("slug"), (e.get("title") or "").lower() or None}
        found = [f for f in files if name in names_of(f) or name.lower() in names_of(f)]
        if not found:
            die(f"'{name}' is not switched off." + (f" Switched off: {', '.join(f.removesuffix('.jar.disabled') for f in files)}" if files else " Nothing is switched off."))
        src = s.mods_dir / found[0]
        dest = s.mods_dir / found[0].removesuffix(".disabled")
        if dest.exists():
            die(f"{dest.name} already exists in {s.mods_dir.name}/; remove one of the two first.")
        snapshot(s, "before switching on " + dest.name)
        src.rename(dest)
    sync(s)
    ok(f"Switched on {dest.name}.")


# ---------- copies of the mods folder, and rolling back ----------
SNAPSHOT_KEEP = 5
GOOD_DIR = "mods-good"


def good_path(s):
    return s.backups_dir / GOOD_DIR


def has_good(s):
    return (good_path(s) / "files").is_dir()


def mark_good(s):
    """Save a last-known-good copy of mods/ once a modded server starts cleanly. Never raises."""
    try:
        if not s.loader_info.content or not s.mods_dir.is_dir():
            return None
        current = _contents(s.mods_dir)
        if not current:
            return None
        dest = good_path(s)
        if (dest / "files").is_dir() and _contents(dest / "files") == current:
            return dest
        s.backups_dir.mkdir(parents=True, exist_ok=True)
        require_disk(s.backups_dir, need_gb(dir_size(s.mods_dir)), "save last-known-good mods")
        tmp = s.backups_dir / f".{GOOD_DIR}-tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        platform.clone_tree(s.mods_dir, tmp / "files")
        if (s.dir / LOCK).is_file():
            platform.clone_file(s.dir / LOCK, tmp / LOCK)
        write_json_atomic(tmp / "info.json", {"why": "last known good boot", "time": time.time()})
        old = s.backups_dir / f".{GOOD_DIR}-old"
        shutil.rmtree(old, ignore_errors=True)
        if dest.exists():
            dest.rename(old)
        tmp.rename(dest)
        shutil.rmtree(old, ignore_errors=True)
        return dest
    except Exception:                                            # noqa: BLE001 - a failed good-mark must never block a running server
        return None


def snapshots(s):
    """The saved copies of the mods folder, newest first (backups/<name>/mods-<time>/files)."""
    if not s.backups_dir.is_dir():
        return []
    return sorted((p for p in s.backups_dir.glob("mods-[0-9]*") if (p / "files").is_dir()), key=lambda p: p.name, reverse=True)


def _contents(folder):
    """What a mods folder holds, for telling two copies apart: file names and sizes."""
    return tuple(sorted((p.name, p.stat().st_size) for p in Path(folder).iterdir() if p.is_file())) if Path(folder).is_dir() else ()


def _snapshot_path(s):
    base = s.backups_dir / f"mods-{time.strftime('%Y%m%d-%H%M%S')}"
    dest, n = base, 1
    while dest.exists():
        n += 1
        dest = base.with_name(f"{base.name}-{n}")
    return dest


def _prune_snapshots(s):
    for old in snapshots(s)[SNAPSHOT_KEEP:]:
        shutil.rmtree(old, ignore_errors=True)


def snapshot(s, why):
    """Keep a copy of the mods folder (and the lockfile) before a change, so `mc mods rollback` can undo it. The newest five stay. Nothing
    to save, or the same as the last copy, or no room: it returns None and says so only when it was room that was missing. Never raises."""
    try:
        if not s.mods_dir.is_dir():
            return None
        current = _contents(s.mods_dir)
        if not current:
            return None
        snaps = snapshots(s)
        if snaps and _contents(snaps[0] / "files") == current:
            return None
        s.backups_dir.mkdir(parents=True, exist_ok=True)
        require_disk(s.backups_dir, need_gb(dir_size(s.mods_dir)), "keep a copy of the mods")
        dest = _snapshot_path(s)
        platform.clone_tree(s.mods_dir, dest / "files")
        if (s.dir / LOCK).is_file():
            platform.clone_file(s.dir / LOCK, dest / LOCK)
        write_json_atomic(dest / "info.json", {"why": why, "time": time.time()})
        _prune_snapshots(s)
        return dest
    except Exception as e:                                       # noqa: BLE001 - a missing copy must never stop the change itself
        warn(f"Couldn't keep a copy of the mods first ({e}). Going on without one.")
        return None


def snapshot_rows(s):
    """[(number, folder name, why, number of files)] newest first, the numbers `mc mods rollback N` takes."""
    rows = []
    for i, p in enumerate(snapshots(s), 1):
        try:
            why = json.loads((p / "info.json").read_text(encoding="utf-8", errors="replace")).get("why", "")
        except (OSError, ValueError):
            why = ""
        rows.append((i, p.name, why, sum(1 for f in (p / "files").iterdir() if f.is_file())))
    return rows


def rollback(s, which=None):
    """Put the mods folder back as it was in a saved copy (the newest, number N of `mc mods snapshots`, or 'good' for the last
    working boot). What it replaces is kept as a copy too, so a rollback can be undone with another one. The server must be stopped."""
    require_modded(s)
    if which == "good":
        target = good_path(s)
        if not (target / "files").is_dir():
            die("No last-known-good copy yet: one is saved automatically the next time the server starts cleanly.")
    else:
        snaps = snapshots(s)
        if not snaps:
            die("There is no saved copy of the mods yet. One is made before every mc mods add, remove and update.")
        if which is None:
            target = snaps[0]
        elif str(which).isdigit() and 0 < int(which) <= len(snaps):
            target = snaps[int(which) - 1]
        else:
            die(f"No copy number '{which}'. See: mc mods snapshots")
    with s.op_lock("rolling back the mods"):
        s.require_stopped("roll back its mods")
        if _contents(target / "files") == _contents(s.mods_dir):
            return info("The mods already are exactly as in that copy.")
        require_disk(s.dir, need_gb(dir_size(target / "files")), "put the mods back")
        s.backups_dir.mkdir(parents=True, exist_ok=True)
        aside = _snapshot_path(s)                                  # what is there now becomes a copy too (a rename: it needs no room)
        aside.mkdir()
        if s.mods_dir.exists():
            shutil.move(str(s.mods_dir), aside / "files")
        else:
            (aside / "files").mkdir()
        if (s.dir / LOCK).is_file():
            platform.clone_file(s.dir / LOCK, aside / LOCK)
        write_json_atomic(aside / "info.json", {"why": "before rolling back to " + target.name, "time": time.time()})
        platform.clone_tree(target / "files", s.mods_dir)
        if (target / LOCK).is_file():
            write_atomic(s.dir / LOCK, (target / LOCK).read_bytes())
        _prune_snapshots(s)
    ok(f"The mods of '{s.name}' are back as in {target.name}. Undo this with: mc -s {s.name} mods rollback")
    if not (target / LOCK).is_file():
        try:
            sync(s)
        except (Fail, urllib.error.URLError):
            pass


# ---------- presets ----------
PRESETS = {
    "performance": ("lithium", "ferrite-core", "modernfix", "krypton"),      # safe speed-ups; the chunk mods are mc tune's business
    "admin": ("spark", "luckperms"),                                         # a profiler and permissions
    "voice": ("simple-voice-chat",),                                         # proximity voice chat (players need it too)
}


def add_preset(s, name):
    """Install a named set of mods. Each is checked for a build for this Minecraft version and loader; one without is skipped with a word."""
    key = (name or "").lower()
    if key not in PRESETS:
        die(f"Presets: {', '.join(PRESETS)}")
    info(f"Preset '{key}': {', '.join(PRESETS[key])}")
    add(s, list(PRESETS[key]), notes=False)
