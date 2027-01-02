"""Browsing and editing a server's files safely (used by the dashboard's Files tab and `mc files`).

Rules: edits stay inside servers/<name>/ (symlinks that point outside are refused), only small text files are
editable, JSON must still parse, instance.json must still validate, the previous version of every edited file is kept in
backups/<name>/file-edits/, and files the running server rewrites itself can't be saved while it runs.
"""
import codecs
import contextlib
import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from . import config
from .atomic import write_atomic
from .core import die, file_lock, need_gb, ok, require_disk

MAX_EDIT_BYTES = 1024 * 1024
# The server rewrites these on its own (commands, shutdown), so edits made while it runs would be lost or clash.
SERVER_OWNED = {"server.properties", "ops.json", "whitelist.json", "banned-players.json", "banned-ips.json",
                "usercache.json"}
HIDDEN_NAMES = {".mc", ".mc-lock", ".mc-config.lock",    # mc's own state (exit codes, rcon lock, operation and settings locks)
                ".mcserve-run.json"}                        # ... and mcserve's run marker (see core.MCSERVE_MARKER)
LANGUAGES = {".json": "json", ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".xml": "xml", ".md": "markdown",
             ".sh": "bash", ".css": "css", ".js": "javascript"}


def resolve(s, path):
    """The real path of `path` if it is inside the server folder; otherwise a refusal."""
    root = s.dir.resolve()
    target = Path(path)
    target = (target if target.is_absolute() else root / target).resolve()
    if target != root and root not in target.parents:
        die("That path is outside the server folder.")
    return target


def relative(s, path):
    return str(Path(path).resolve().relative_to(s.dir.resolve()))


def language(path):
    return LANGUAGES.get(Path(path).suffix.lower())


def is_text(path):
    """True for a small file that looks like UTF-8 text."""
    p = Path(path)
    try:
        if not p.is_file() or p.stat().st_size > MAX_EDIT_BYTES:
            return False
        head = p.read_bytes()[:8192]
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)   # tolerates a character cut at the end
        return b"\x00" not in head
    except (OSError, UnicodeDecodeError):
        return False


def read_text(s, path):
    p = resolve(s, path)
    if not is_text(p):
        die(f"{p.name} isn't a small text file, so it can't be edited here "
            f"(limit {MAX_EDIT_BYTES // 1024} KB).")
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        die(f"Couldn't read {p.name}: {e}")


def validate(s, p, text):
    """Raise a user-facing error if saving `text` would break the file."""
    if p.name == "instance.json":
        try:
            data = json.loads(text)
        except ValueError as e:
            die(f"instance.json must be valid JSON: {e}")
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "instance.json"
            probe.write_text(json.dumps(data), encoding="utf-8")
            try:
                config.load(probe)
            except config.ConfigError as e:
                die(f"instance.json isn't valid: {e}")
    elif p.suffix.lower() == ".json":
        try:
            json.loads(text)
        except ValueError as e:
            die(f"{p.name} must be valid JSON (nothing saved): {e}")


def save_text(s, path, text):
    """Validate, keep the previous version, and write atomically. Returns 'restart' or 'saved'."""
    p = resolve(s, path)
    if any(part in HIDDEN_NAMES for part in p.relative_to(s.dir.resolve()).parts):
        die("That's mc's own state; it isn't edited here.")
    if p.name in SERVER_OWNED:
        if s.up():
            die(f"Stop '{s.name}' before saving {p.name}: the running server rewrites it, so your edit would be lost "
                "(settings and players have their own tabs that apply live).")
        s.refuse_if_port_answers()
    if p.exists() and not is_text(p):
        die(f"{p.name} isn't a small text file.")
    validate(s, p, text)
    # instance.json and server.properties are also changed by `mc set` and the agent (read, change, write under this lock): a save
    # made while one of them is mid-change must wait its turn, or one of the two edits is lost
    shared = p.parent == s.dir.resolve() and p.name in ("instance.json", "server.properties")
    try:
        with file_lock(s.dir / ".mc-config.lock", "saving a file", wait=5, label=f"'{s.name}'") if shared else contextlib.nullcontext():
            if p.exists():
                keep = s.backups_dir / "file-edits"
                keep.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")   # microseconds: two saves in a second keep both
                (keep / f"{stamp}-{relative(s, p).replace(os.sep, '__')}").write_bytes(p.read_bytes())
            write_atomic(p, text.encode("utf-8"))                     # temp file, fsync, rename: keeps the file's permissions
    except OSError as e:
        die(f"Couldn't save {p.name} (nothing was changed): {e}")
    ok(f"Saved {relative(s, p)} (previous version kept in backups/{s.name}/file-edits/)")
    return "restart" if s.up() else "saved"


def list_versions(s, path):
    """Earlier saved versions of a file, newest first."""
    keep = s.backups_dir / "file-edits"
    suffix = relative(s, resolve(s, path)).replace(os.sep, "__")
    return sorted(keep.glob(f"*-{suffix}"), reverse=True) if keep.exists() else []


def import_file(s, src, into):
    """Copy a file from anywhere into a folder of the server (never overwrites; names are kept)."""
    src = Path(os.path.expanduser(str(src))).resolve()
    if not src.is_file():
        die(f"{src} isn't a file.")
    folder = resolve(s, into)
    if not folder.is_dir():
        die("Pick a folder inside the server to copy into.")
    dest = folder / src.name
    if dest.exists():
        die(f"{relative(s, dest)} already exists; rename or remove it first (mc never overwrites silently).")
    require_disk(folder, need_gb(src.stat().st_size), f"copy {src.name} into the server")
    part = dest.with_name(dest.name + ".mc-part")
    try:
        shutil.copyfile(src, part)                   # streamed: a big file is never held in memory, and a failure leaves no half file
        part.replace(dest)
    except OSError as e:
        part.unlink(missing_ok=True)
        die(f"Couldn't copy {src.name}: {e}")
    ok(f"Copied {src.name} into {relative(s, folder) or '.'}/")
    return dest


def find_configs(s, slug, *aliases):
    """Text config files under config/ that belong to a mod, best first. Matched on its slug or any alias (its mod ids),
    ignoring - and _: a mod's config folder follows its id, not its Modrinth slug (simple-voice-chat keeps voicechat/)."""
    import re

    def squash(text):
        return re.sub(r"[^a-z0-9]", "", (text or "").lower())
    cfg = s.dir / "config"
    keys = {k for k in map(squash, (slug, *aliases)) if k}
    if not keys or not cfg.is_dir():
        return []
    hits = [p for p in cfg.rglob("*")
            if p.is_file() and any(k in squash(str(p.relative_to(cfg))) for k in keys) and is_text(p)]
    return sorted(hits, key=lambda p: (len(p.relative_to(cfg).parts), str(p)))
