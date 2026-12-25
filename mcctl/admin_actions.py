"""One list of admin actions (`mc do`): what each is called, what it needs, how it is checked and what it sends to the server.

Same idea as `settings_schema.py`: add an `Action` to ACTIONS and it appears in `mc do` with no other edit. Every typed value is
checked by `game.player/item/number` (or against a fixed choice, or cleaned of control characters) BEFORE a command is built, so
typed text can never become a second console command. Actions that exist in `game.py` call it instead of repeating its command strings.
"""
import re
from dataclasses import dataclass
from typing import Callable

from . import countdown, game, players
from .core import die, info

COUNT_RE = re.compile(r"count:\s*(\d+)")
TEXT_MAX = 200


@dataclass(frozen=True)
class Param:
    key: str
    kind: str                      # player | item | number | choice | text
    label: str
    low: float | None = None       # number: smallest / largest value
    high: float | None = None
    choices: tuple = ()            # choice: the allowed words
    default: object = None         # a parameter with a default may be left out
    help: str = ""


@dataclass(frozen=True)
class Action:
    key: str                       # what you type: mc do <key>
    label: str
    group: str
    run: Callable                  # run(server, values: dict) -> reply text or None
    params: tuple = ()
    needs_up: bool = True
    danger: str = ""               # not empty: this is asked (with --yes it is not) before the action runs


def _say(s, command):
    return game._send(s, command)


# ---------- the actions ----------
ACTIONS = (
    Action("day", "Make it day", "World", lambda s, v: game.set_time(s, "day")),
    Action("night", "Make it night", "World", lambda s, v: game.set_time(s, "night")),
    Action("clear", "Clear weather", "World", lambda s, v: game.set_weather(s, "clear")),
    Action("rain", "Make it rain", "World", lambda s, v: game.set_weather(s, "rain")),
    Action("thunder", "Make it thunder", "World", lambda s, v: game.set_weather(s, "thunder")),
    Action("save", "Save the world to disk now", "World", lambda s, v: game.save(s)),
    Action("freeze", "Freeze the game (time stops, mobs stop)", "World", lambda s, v: _say(s, "tick freeze")),
    Action("unfreeze", "Let the game run again", "World", lambda s, v: _say(s, "tick unfreeze")),

    Action("heal", "Heal a player", "Players", lambda s, v: _say(s, f"effect give {v['player']} minecraft:instant_health 1 10"),
           (Param("player", "player", "Player"),)),
    Action("feed", "Fill a player's hunger", "Players", lambda s, v: _say(s, f"effect give {v['player']} minecraft:saturation 1 20"),
           (Param("player", "player", "Player"),)),
    Action("gamemode", "Change a player's game mode", "Players", lambda s, v: game.gamemode(s, v["mode"], v["player"]),
           (Param("mode", "choice", "Mode", choices=game.MODES), Param("player", "player", "Player"))),
    Action("tp", "Teleport a player to another player", "Players", lambda s, v: game.teleport(s, v["player"], (v["target"],)),
           (Param("player", "player", "Player to move"), Param("target", "player", "Move them to"))),
    Action("give", "Give a player items", "Players", lambda s, v: game.give(s, v["player"], v["item"], v["count"]),
           (Param("player", "player", "Player"), Param("item", "item", "Item (e.g. diamond)"),
            Param("count", "number", "Count", 1, 6400, default=1))),
    Action("where", "Where is a player", "Players", lambda s, v: _where(s, v["player"]), (Param("player", "player", "Player"),)),
    Action("clear-inventory", "Empty a player's inventory", "Players", lambda s, v: _say(s, f"clear {v['player']}"),
           (Param("player", "player", "Player"),), danger="This empties the whole inventory of that player. It cannot be undone."),

    Action("count-entities", "Count every entity that is not a player (a lag hunt)", "Lag", lambda s, v: _count(s)),
    Action("clear-items", "Remove every dropped item", "Lag", lambda s, v: _say(s, "kill @e[type=minecraft:item]"),
           danger="This removes every item lying on the ground in every loaded chunk."),

    Action("broadcast", "Tell everybody something", "Server", lambda s, v: players.say(s, v["text"]), (Param("text", "text", "Message"),)),
    Action("restart-in", "Restart after a countdown that warns the players", "Server",
           lambda s, v: countdown.schedule(s, "restart", int(v["seconds"])),
           (Param("seconds", "number", "Seconds", 5, 3600, default=60),), needs_up=False),
)
BY_KEY = {a.key: a for a in ACTIONS}
GROUPS = tuple(dict.fromkeys(a.group for a in ACTIONS))


def _where(s, name):
    spot = game.where(s, name)
    if not spot:
        die(f"{name} is not online.")
    line = f"{name} is at {spot['x']:.0f}, {spot['y']:.0f}, {spot['z']:.0f} in the {spot['dimension']}."
    info(line)
    return line


def _count(s):
    reply = s.run("execute if entity @e[type=!minecraft:player]")
    m = COUNT_RE.search(reply)
    line = f"{int(m.group(1)):,} entities besides players." if m else "No entities besides players."
    info(line)
    return line


# ---------- checking what was typed ----------
def clean(param, raw):
    """The checked value for one parameter, or Fail with a sentence."""
    if param.kind == "player":
        return game.player(raw)
    if param.kind == "item":
        return game.item(raw)
    if param.kind == "number":
        return game.number(raw, param.label, param.low, param.high, integer=True)
    if param.kind == "choice":
        word = str(raw).lower()
        if word not in param.choices:
            die(f"{param.label} must be one of: {', '.join(param.choices)}.")
        return word
    text = players.clean_text(str(raw))
    if not text or len(text) > TEXT_MAX:
        die(f"{param.label} must be 1 to {TEXT_MAX} characters.")
    return text


def values_for(action, given):
    """{param key: checked value} from the positional words typed, using each default for a parameter left out. Too many words, or a
    required one missing, is a Fail that shows the usage."""
    given = list(given)
    if len(given) > len(action.params):
        die(f"Too many words. Usage: {usage(action)}")
    out = {}
    for i, p in enumerate(action.params):
        if i < len(given):
            out[p.key] = clean(p, given[i])
        elif p.default is not None:
            out[p.key] = p.default
        else:
            die(f"{p.label} is missing. Usage: {usage(action)}")
    return out


def usage(action):
    """mc do give PLAYER ITEM [COUNT]: a word in capitals is needed, one in brackets may be left out."""
    return "mc do " + " ".join([action.key] + [f"[{p.key.upper()}]" if p.default is not None else p.key.upper() for p in action.params])


def run(s, key, given=()):
    """Check the words, then do the action on a running server (unless it doesn't need one). Returns its reply text."""
    action = BY_KEY.get(key)
    if action is None:
        die(f"No action '{key}'. See them all: mc do")
    values = values_for(action, given)
    if action.needs_up:
        s.require_up()
    return action.run(s, values)
