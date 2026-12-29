"""Ops, whitelist, chat, moderation, and EasyAuth passwords."""
import hashlib
import re
import urllib.error
import urllib.parse

from . import game
from .atomic import write_json_atomic
from .core import Fail, die, http, info, ok, parse_player_list, warn


def offline_uuid(name):
    """Same as Java's UUID.nameUUIDFromBytes("OfflinePlayer:" + name)."""
    b = bytearray(hashlib.md5(f"OfflinePlayer:{name}".encode()).digest())
    b[6] = (b[6] & 0x0F) | 0x30
    b[8] = (b[8] & 0x3F) | 0x80
    h = b.hex()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def _mojang(name):
    """(name, UUID) of the paid account with this name; raises HTTPError (404) when there is none."""
    url = f"https://api.mojang.com/users/profiles/minecraft/{urllib.parse.quote(name)}"
    d = http(url)
    if not isinstance(d, dict) or not d.get("id"):             # an empty 204 is how an unknown name used to be answered
        raise urllib.error.HTTPError(url, 404, "no such account", None, None)
    u = d["id"]
    return d.get("name") or name, f"{u[:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:]}"


def uuid_for(s, name):
    if s.prop("online-mode", "true") == "false":
        return name, offline_uuid(name)
    try:
        return _mojang(name)
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            die(f"'{name}' is not a Minecraft Java account (check spelling).")
        die(f"Mojang's account lookup refused the request (HTTP {e.code}); try again later.")


NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def valid_name(name):
    """A player name safe to put in a console command (no spaces, newlines or selectors like @a)."""
    if not NAME_RE.match(name or ""):
        die(f"'{name}' isn't a valid player name (letters, digits and _, up to 16).")
    return name


def clean_text(text):
    """Free text for chat/kick reasons: control characters (e.g. newlines) are dropped so it stays one command."""
    return CONTROL_RE.sub(" ", text).strip()


def _entries(s, file):
    """The dict entries of one of the server's JSON lists (a hand-edited file may hold anything)."""
    return [e for e in s.json_list(file) if isinstance(e, dict)]


# Player names are case-insensitive to people ("steve" is "Steve"), but an offline-mode UUID is made from the exact spelling,
# so two spellings are two different players to the server. Every lookup here compares lower-case; before a name goes to the
# server or into a list it is turned into the one spelling the server already knows.
_NAME_SOURCES = ("usercache.json", "whitelist.json", "ops.json", "banned-players.json")


def known_names(s):
    """{lower-case name: spelling} for every player the server has a record of. The user cache comes first: it holds the
    spelling the player really logged in with."""
    out = {}
    for file in _NAME_SOURCES:
        for e in _entries(s, file):
            n = e.get("name")
            if isinstance(n, str) and n:
                out.setdefault(n.lower(), n)
    return out


def canonical(s, name, online_names=()):
    """`name` in the spelling the server knows (an online player's, else a recorded one), or as typed if it is new."""
    name = valid_name(name)
    for n in online_names:
        if n.lower() == name.lower():
            return n
    return known_names(s).get(name.lower(), name)


def _same(a, b):
    return isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower()


def _edit_list(s, file, fn):
    write_json_atomic(s.dir / file, fn(_entries(s, file)))


def _offline_name(s, name):
    """The exact spelling a cracked player joined with (their offline UUID depends on the capitals), else `name`."""
    for e in _entries(s, "usercache.json"):
        n = e.get("name")
        if _same(n, name) and e.get("uuid") == offline_uuid(n):
            return n
    return name


def _paid_account(s, name):
    """(name, UUID) of the paid account with this name, or None: the server's user cache first, then Mojang (best effort)."""
    for e in _entries(s, "usercache.json"):
        n = e.get("name")
        if _same(n, name) and e.get("uuid") and e["uuid"] != offline_uuid(n):
            return n, e["uuid"]
    try:
        return _mojang(name)
    except (urllib.error.HTTPError, Fail, ValueError, KeyError, TypeError):
        return None


def _whitelist_entries(s, raw):
    """whitelist.json entries that let this player in.

    Offline mode: the cracked UUID (what a cracked login gets), plus the paid account's UUID when the name is one
    (EasyAuth lets paid players log in with their own account and keeps that UUID)."""
    if not cracked_allowed(s):
        name, uid = uuid_for(s, raw)
        return [{"uuid": uid, "name": name}]
    name = _offline_name(s, raw)
    out = [{"uuid": offline_uuid(name), "name": name}]
    paid = _paid_account(s, raw)
    if paid and paid[1] != out[0]["uuid"]:
        out.append({"uuid": paid[1], "name": paid[0]})
    return out


def _edit_whitelist(s, add, names):
    """Write whitelist.json ourselves, then have a running server reload it.

    The server's own `whitelist add` looks names up at Mojang, so on an offline-mode server it either says the player
    doesn't exist or saves a paid account's UUID that a cracked login never matches: the player stays locked out."""
    new = {raw: _whitelist_entries(s, raw) for raw in names} if add else {}
    gone = {n.lower() for n in names}
    ids = {offline_uuid(_offline_name(s, n)) for n in names} | {e["uuid"] for es in new.values() for e in es}
    listed = {raw: any(_same(e.get("name"), raw) or e.get("uuid") == offline_uuid(_offline_name(s, raw))
                       for e in _entries(s, "whitelist.json")) for raw in names}

    def change(entries):
        # entries for these names are replaced (whatever the capitals), which also mends ones saved under the wrong UUID
        keep = [e for e in entries if not (isinstance(e.get("name"), str) and e["name"].lower() in gone)
                and e.get("uuid") not in ids]
        return keep + [e for es in new.values() for e in es]
    _edit_list(s, "whitelist.json", change)
    for raw in names:
        if add:
            ok(f"Added {new[raw][0]['name']} to the whitelist")
        elif listed[raw]:
            ok(f"Removed {raw} from the whitelist")
        else:
            info(f"{raw} is not on the whitelist")
    if s.up():
        s.run_and_show("whitelist reload")


def whitelist_problems(s):
    """Names in whitelist.json that a cracked login can't match (offline mode only): only a paid-account UUID is saved."""
    if not cracked_allowed(s):
        return []
    groups = {}
    for e in _entries(s, "whitelist.json"):
        if isinstance(e.get("name"), str) and e["name"]:
            groups.setdefault(e["name"].lower(), []).append(e)
    return sorted((es[0]["name"] for es in groups.values()
                   if not any(e.get("uuid") == offline_uuid(e["name"]) for e in es)), key=str.lower)


def _apply(s, kind, add, names):
    if not names:
        die("Give at least one player name.")
    for raw in names:
        valid_name(raw)                             # every name is checked before the first one is applied
    if kind == "whitelist" and (cracked_allowed(s) or not s.accepting()):
        return _edit_whitelist(s, add, names)
    for raw in names:
        name = canonical(s, raw)
        if name != raw:
            info(f"  Using {name} (that is how the server spells {raw}).")
        if s.accepting():
            verb = {("op", True): "op", ("op", False): "deop",
                    ("whitelist", True): "whitelist add", ("whitelist", False): "whitelist remove"}[(kind, add)]
            s.run_and_show(f"{verb} {name}")
            continue
        name, uid = uuid_for(s, name)
        entry = {"uuid": uid, "name": name, "level": 4, "bypassesPlayerLimit": False}
        found = []

        def change(entries):
            # the same player under another spelling (or the same UUID) is replaced, never listed twice
            keep = []
            for e in entries:
                (found if _same(e.get("name"), name) or e.get("uuid") == uid else keep).append(e)
            return keep + ([entry] if add else [])
        _edit_list(s, "ops.json", change)
        if add:
            ok(f"{'Updated' if found else 'Added'} {name} in ops.json")
        elif found:
            ok(f"Removed {name} from ops.json")
        else:
            info(f"{name} is not in ops.json")


def op(s, names): _apply(s, "op", True, names)
def deop(s, names): _apply(s, "op", False, names)
def whitelist_add(s, names): _apply(s, "whitelist", True, names)
def whitelist_remove(s, names): _apply(s, "whitelist", False, names)


def whitelist_enabled(s, on):
    from .settings_schema import apply
    apply(s, "white-list", "true" if on else "false")
    s.set_prop("enforce-whitelist", "true" if on else "false")


def online(s):
    if not s.accepting() and not s.up():
        return []
    parsed = parse_player_list(s.run("list"))
    return parsed[1] if parsed else []


def roster(s):
    """Everyone the server knows about: {name: {online, op, whitelisted, banned, last_left}}."""
    def lowered(file):
        return {e["name"].lower() for e in _entries(s, file) if isinstance(e.get("name"), str)}
    on_names = online(s)
    on = {n.lower() for n in on_names}
    ops, wl, banned = lowered("ops.json"), lowered("whitelist.json"), lowered("banned-players.json")
    last_left = {}
    if s.log_path.exists():
        for line in game.tail_text(s.log_path).splitlines():
            m = game.JOIN_LEAVE_RE.match(line)
            if m and m.group(3) == "left":
                last_left[m.group(2).lower()] = m.group(1)
    spelling = {}                                    # one row per player, whatever case each list spelled the name in
    for n in on_names:
        spelling.setdefault(n.lower(), n)
    for k, n in known_names(s).items():
        spelling.setdefault(k, n)
    return {n: {"online": k in on, "op": k in ops, "whitelisted": k in wl, "banned": k in banned,
                "last_left": last_left.get(k)}
            for k, n in sorted(spelling.items())}


def say(s, message):
    s.require_up()
    s.run_and_show(f"say {clean_text(message)}")


def kick(s, name, reason=""):
    valid_name(name)                                # before anything is sent to the console
    s.require_up()
    s.run_and_show(f"kick {canonical(s, name)} {clean_text(reason)}".strip())


def ban(s, name, reason="", duration=None):
    """Ban a player (for `duration` such as '3d' when given). Works while the server is stopped; see moderation.py."""
    from . import moderation
    moderation.ban(s, name, duration, reason)


def unban(s, name):
    from . import moderation
    moderation.unban(s, name)


def _need_easyauth(s):
    if not s.has_mod("easyauth"):
        die(f"'{s.name}' doesn't use EasyAuth logins (add it with: mc mods add easyauth).")
    s.require_up()


PASSWORD_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{1,128}$")


def password_reset(s, name):
    valid_name(name)                                # before anything reaches the console
    _need_easyauth(s)
    name = canonical(s, name)
    s.run_and_show(f"auth remove {name}")
    info(f"  {name} can now set a new password with /register <pw> <pw>")


def password_set(s, name, password):
    valid_name(name)
    if not PASSWORD_RE.match(password or ""):
        die("A password can't be empty or hold spaces or line breaks (a line break would be a second console command).")
    _need_easyauth(s)
    name = canonical(s, name)
    s.run_and_show(f"auth update {name} {password}")


# ---------- cracked (offline) accounts ----------
def cracked_allowed(s):
    return s.prop("online-mode", "true") == "false"


def set_cracked(s, on, insecure=False, migrate=True, dry_run=False):
    """Let non-Mojang ("cracked") accounts join, or lock the server back to paid accounts.

    Offline mode lets anyone type any name, including an op's, so turning it on also installs EasyAuth (password
    logins). On a vanilla server that can't run mods it's refused unless `insecure` is set explicitly.

    Switching modes gives every player a new UUID, so their saved data (inventory, stats, advancements, ops/whitelist
    entries) is moved to it (see uuidmigrate). That needs the server stopped; `migrate=False` skips it, `dry_run=True`
    only shows what would move.
    """
    from . import mods, settings_schema, uuidmigrate
    changing = on != (s.prop("online-mode", "true") == "false")             # is the mode really about to change?
    if dry_run:
        moves = uuidmigrate.plan(s, to_offline=on) if changing else None
        for line in (uuidmigrate.describe(moves) if moves else ["Nothing to move: no player data would change IDs."]):
            info(line)
        return
    with s.op_lock("changing cracked-account mode"):
        if on and not s.loader_info.login_mods and not insecure:
            die(f"This is a {s.loader_info.label} server, so it can't run a login mod: with cracked accounts allowed anyone could join "
                "as an op. Use a Fabric server (mc create NAME --loader fabric), or force it knowingly with --insecure.")
        moves = uuidmigrate.plan(s, to_offline=on) if migrate and changing else None
        if moves and s.up():
            die(f"Stop '{s.name}' first: switching accounts moves the players' saved data to their new IDs, which must not "
                f"happen under a running server. Run: mc -s {s.name} stop   (preview: mc -s {s.name} cracked "
                f"{'on' if on else 'off'} --dry-run)")
        if on:
            if s.loader_info.login_mods and not s.has_mod("easyauth"):
                mods.add(s, ["easyauth"])
            if s.loader_info.login_mods and not s.has_mod("skinrestorer"):
                try:
                    mods.add(s, ["skinrestorer"])   # nice to have: cracked players get their real skin
                except Exception as e:
                    warn(f"Couldn't add SkinRestorer ({e}); skins are optional.")
        if moves:
            for line in uuidmigrate.describe(moves):
                info(line)
            uuidmigrate.apply(s, moves)
        elif changing and migrate:
            info("No saved player data to move.")
        if on:
            settings_schema.apply(s, "online-mode", "false")
            s.set_prop("enforce-secure-profile", "false")
            if not s.prop("white-list") == "true":
                warn("Whitelist is off: anyone with the address can register an account. Turn it on: mc whitelist on")
            info("Cracked players must /register <password> <password> the first time, then /login <password>.")
        else:
            settings_schema.apply(s, "online-mode", "true")
            s.set_prop("enforce-secure-profile", "true")
            warn("Only paid Minecraft accounts can join now; existing cracked players are locked out.")
        if s.up():
            info(f"Restart to apply: mc -s {s.name} restart")


def tell(s, name, message):
    """Private message to one online player."""
    s.require_up()
    text = clean_text(message)
    if not text:
        die("Type a message to send.")
    s.run_and_show(f"tell {valid_name(name)} {text}")


def banned(s):
    """[{'name', 'reason', 'created', 'source'}] from banned-players.json."""
    return [{"name": e.get("name", "?"), "reason": e.get("reason", ""), "created": e.get("created", ""),
             "source": e.get("source", "")} for e in _entries(s, "banned-players.json")]


def whitelist_online(s):
    """Whitelist everyone who is online right now (handy for letting the friends who are already in stay in)."""
    names = online(s)
    if not names:
        return warn("Nobody is online.")
    whitelist_add(s, names)


def find_uuid(s, name):
    """A player's UUID without any network call: from the server's own user cache, else the offline-mode UUID."""
    for e in _entries(s, "usercache.json"):
        if _same(e.get("name"), name) and e.get("uuid"):
            return e["uuid"]
    return offline_uuid(name) if s.prop("online-mode", "true") == "false" else None


def details(s, name):
    """Everything the server knows about one player (works while stopped; position/online need it running)."""
    on_names = online(s)
    name = canonical(s, name, on_names)
    uuid = find_uuid(s, name)
    ban = next((b for b in banned(s) if _same(b["name"], name)), None)
    on = any(_same(n, name) for n in on_names)
    out = {"name": name, "uuid": uuid, "online": on,
           "op": any(_same(e.get("name"), name) for e in _entries(s, "ops.json")),
           "whitelisted": any(_same(e.get("name"), name) for e in _entries(s, "whitelist.json")),
           "ban": ban, "stats": game.player_stats(s, uuid) if uuid else None, "position": None, "last_seen": None}
    if s.log_path.exists():
        for line in game.tail_text(s.log_path).splitlines():
            m = game.JOIN_LEAVE_RE.match(line)
            if m and m.group(3) == "left" and _same(m.group(2), name):
                out["last_seen"] = m.group(1)
    if on:
        try:
            out["position"] = game.where(s, name)
        except Exception:
            pass
    return out


def format_details(d):
    st = d["stats"]
    lines = [d["name"] + ("  (online)" if d["online"] else ""),
             f"UUID {d['uuid'] or 'unknown (online-mode accounts need to have joined once)'}",
             "Roles: " + (", ".join(x for x, on in (("operator", d["op"]), ("whitelisted", d["whitelisted"]),
                                                    ("BANNED", bool(d["ban"]))) if on) or "none")]
    if d["ban"]:
        lines.append(f"Ban reason: {d['ban']['reason'] or '(none given)'}  |  by {d['ban']['source'] or '?'}  |  {d['ban']['created'] or ''}".rstrip())
    if st:
        lines += ["", f"Playtime      {game.format_stat('playtime', st['playtime'])}",
                  f"Deaths        {st['deaths']}", f"Mobs killed   {st['mobs']}",
                  f"Walked        {game.format_stat('walked', st['walked'])}", f"Jumps         {st['jumps']:,}",
                  f"Advancements  {st['advancements']}"]
    else:
        lines.append("\nNo stats yet.")
    if d["position"]:
        pos = d["position"]
        lines.append(f"\nNow at {pos['x']:.0f}, {pos['y']:.0f}, {pos['z']:.0f} ({pos['dimension']})")
    elif d["last_seen"]:
        lines.append(f"\nLast left the game at {d['last_seen']}")
    return "\n".join(lines)
