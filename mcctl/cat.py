"""Cats: an occasional ASCII cat with a small caption, after a command, in the empty corners of the menu bar popover and (as a
one-liner) at the end of a notification. Silence them with `mc cat off`, the Menu bar page's Cats switch, or MC_NO_CAT=1.

A cat is three independent choices, so there are thousands of them and they still make sense together:
  avatar   the drawing (AVATARS), made from the classic ASCII-cat families: the pointed-ear head /\\_/\\ with ( o.o ) eyes and a > ^ <
           chin, the boxy |\\---/| head, the =( o.o )= whiskers, the walking cat, the loaf, and some dressed-up ones (wizard, king, pirate ...)
  emotion  the eyes, mouth, a little aura (zzZ, !, <3 ...) and a colour (EMOTIONS), each with its own captions
  caption  what it says; only captions that suit the emotion, and that fit beside the avatar
Where a cat appears picks the emotions (WHERE: a stopped server gets a sleepy one, a crashed one a sad one ...); a command picks them
too (COMMAND_MOODS: `mc backup` gets a proud one). `mc cat` shows one, `mc cat all` is a gallery, `mc cat sleepy` / `mc cat pirate` pick.
"""
import functools
import os
import random
import sys
from typing import NamedTuple

from .core import save_setting, setting

MAX_WIDTH = 40            # a cat is never wider than this (the popover is narrow)
CHANCE = 0.18             # of the everyday commands that end with a cat


# ---------- avatars ----------
# Slots: {a} the aura (top right), {L} {R} the eyes, {m} the mouth, {t} the caption. Three or four lines, no square brackets (Rich markup).
AVATARS = {
    "classic":  (" /\\_/\\ {a}", "( {L}.{R} )  {t}", " > {m} <"),
    "boxy":     (" |\\---/| {a}", " | {L}_{R} |  {t}", "  \\_{m}_/"),
    "whiskers": ("  /\\_/\\ {a}", " =( {L}.{R} )=  {t}", "   > {m} <"),
    "wave":     (" /\\_/\\  / {a}", "( {L}.{R} )/   {t}", " > {m} <"),
    "loaf":     (" /\\_/\\ {a}", "( {L}.{R} )  {t}", " (_____)"),
    "paws":     ("  /\\_/\\ {a}", " ( {L}.{R} )  {t}", "  > {m} <", " /|   |\\"),
    "sitting":  ("  /\\_/\\ {a}", " ( {L}.{R} )  {t}", " (  {m}  )", "  (\")_(\")"),
    "walker":   ("  |\\__/,|   (`\\ {a}", "  |{L} {R}  |.--.) )", "  ( {m}   )     /", " (((^_(((/(((_/  {t}"),
    "wizard":    ("   /\\ {a}", "  /__\\", " ( {L}.{R} )  {t}", "  > {m} <"),
    "king":     ("  \\|/ {a}", " /\\_/\\", "( {L}.{R} )  {t}", " > {m} <"),
    "pirate":   (" _/^\\_ {a}", "( #.{R} )  {t}", " > {m} <"),
    "creeper":  (" /\\__/\\ {a}", " |{L}  {R}|  {t}", " | ## |", " |#  #|"),
    "box":      (" /\\_/\\ {a}", "( {L}.{R} )  {t}", " |=====|", " |_____|"),
    "fish":     (" /\\_/\\ {a}", "( {L}.{R} )  {t}", " > {m} < ><>"),
    "gamer":    (" (o)/\\_/\\(o) {a}", "  ( {L}.{R} )  {t}", "   > {m} <"),
    "curled":   ("   /\\_/\\ {a}", "  ( {L}.{R} )  {t}", " (  {m}  )__)", "  (___(___)"),
    "peeking":  ("  /\\_/\\ {a}", " ( {L}.{R} )  {t}", " =|={m}=|="),
    "partyhat": ("   /| {a}", "  /_|_/\\", " ( {L}.{R} )  {t}", "  > {m} <"),
    "detective": ("  _===_ {a}", "  /\\_/\\", " ( {L}.{R} )o {t}", "  > {m} <"),
    "coffee":   ("  /\\_/\\ {a}", " ( {L}.{R} )c(_) {t}", "  > {m} <"),
}


# ---------- emotions ----------
class Emotion(NamedTuple):
    left: str
    right: str
    mouth: str
    aura: str
    color: str                  # a Rich colour
    captions: tuple


# What a cat says. No square brackets (Rich would read them as markup), no quotes or backslashes (notifications go through AppleScript),
# at most 30 characters.
EMOTIONS = {
    "calm": Emotion("o", "o", "^", "", "cyan", (
        "all quiet on the server", "no creepers detected", "tps looks fine from here", "watching the chunks load",
        "guarding the spawn", "purring at 20 tps", "nothing to see here", "sitting on the crafting table",
        "monitoring the redstone", "the world is peaceful", "i am the server admin now",
        "keeping an eye on the nether", "ssss... just kidding", "supervising from the roof", "the farms are fine")),
    "happy": Emotion("^", "^", "^", "", "green", (
        "good block, human", "nice build!", "diamonds! (for me)", "pet me, then play", "great world, human",
        "proud of this server", "fresh fish for everyone", "high five (paw)", "all farms are growing",
        "players welcome", "meow! come join", "you are doing great", "best server ever", "i love this chunk")),
    "sleepy": Emotion("-", "-", "^", "zzZ", "blue", (
        "zzz... (the world is saving)", "server napping", "dreaming of diamonds", "do not wake the creeper",
        "waiting for someone to start", "sleeping in a bed (finally)", "recharging the redstone",
        "snoozing in the end", "wake me when it is morning", "offline. purring softly", "the world rests",
        "tucked in at spawn", "five more minutes")),
    "bored": Emotion("-", "-", "_", "...", "white", (
        "nothing is happening", "is anybody coming?", "counting the ticks", "staring at the spawn",
        "waiting for a player", "tick. tock. tick.", "so empty in here", "i have chewed every cable",
        "refreshing the console", "even the zombies left")),
    "alert": Emotion("O", "O", "^", "!", "yellow", (
        "i heard something in the logs", "sniffing the event log", "a creeper? no? ok", "chasing a redstone dot",
        "checking the console again", "watching the tick time", "something moved in the nether", "the logs tell all",
        "reading the crash report", "paws on the keyboard", "i did not push the creeper", "i did not touch the tnt",
        "that was not me", "was that a zombie?")),
    "curious": Emotion("o", "O", "^", "?", "bright_cyan", (
        "what does this button do?", "is that a new mod?", "sniff sniff. what is that", "poking at the config",
        "can i open this chest?", "who added this block?", "what is in the nether?", "hmm. a new chunk?",
        "is this the secret room?", "i must investigate")),
    "surprised": Emotion("O", "O", "o", "!?", "bright_yellow", (
        "wait, what?", "where did that come from?", "a player appeared!", "that was fast", "who turned on the lights?",
        "tps spike?! oh. ok", "did the world just move?", "whoa. a creeper!", "a new record!", "that was loud")),
    "scared": Emotion("o", "o", "o", ";;", "purple", (
        "is that a creeper?", "hiss! something is behind me", "do not look at the log", "i heard a ssss",
        "hiding under the workbench", "please do not run the tnt", "the end is scary", "keep the lights on",
        "it is dark in here", "not the phantoms")),
    "worried": Emotion("o", "o", "~", ";", "dark_orange", (
        "that log looks bad", "should we back up?", "memory is getting full", "i hope the mods agree",
        "it was fine a minute ago", "please check the doctor", "something feels off", "have you tried a backup?",
        "are the mods up to date?", "mc doctor might know")),
    "sad": Emotion("T", "T", "n", "sob", "bright_blue", (
        "the server went away", "it crashed. i am sad", "who will feed me now?", "the world is quiet and sad",
        "i miss the players", "try mc fix? please?", "someone hug the server", "i lost my diamond",
        "mc doctor can help", "it was a good world")),
    "hurt": Emotion(">", "<", "o", "ow", "bright_red", (
        "ow. that was my tail", "bonk. i fell in lava", "not the anvil again", "the creeper got me",
        "ouch. a bad tick", "who dropped the anvil?", "stubbed a paw on bedrock", "ow ow ow", "that crash hurt")),
    "dizzy": Emotion("@", "@", "~", "*", "magenta", (
        "the world is spinning", "too many ticks at once", "chunks everywhere", "i rolled down the stairs",
        "everything is beeping", "whoa, reboot?", "tick tick tick tick", "where is the spawn?", "my head is lagging")),
    "dead": Emotion("x", "x", "_", "RIP", "bright_black", (
        "respawning... please wait", "you died. cat edition", "gg. out of lives", "rip. back soon",
        "game over (for now)", "nine lives, zero left", "ctrl+z the server?", "waiting at the respawn",
        "the server is down. so am i")),
    "grumpy": Emotion(">", "<", "~", "", "red", (
        "who put lava there", "i hate creepers", "no, i will not move", "feed me. now.", "this is my chunk",
        "lag? not my fault", "i knocked it off the table", "do not touch my fish", "your base needs more cats",
        "ugh. phantoms.", "i said no tnt")),
    "angry": Emotion("#", "#", "o", "grr", "dark_red", (
        "who broke the farm?", "grr. who is griefing?", "hss. keep out", "mine. all mine.", "stop the lag machine",
        "no creepers allowed", "no more phantoms", "who stole my fish?", "that was my bed")),
    "silly": Emotion("^", "~", "p", "", "magenta", (
        "i did not push the creeper", "caught a fish. dropped it", "pushing items off the table", "chasing the cursor",
        "sat on the keyboard", "i sorted the chests (badly)", "meow.exe has stopped", "tamed. by the player. ha.",
        "knocking items off shelves", "i found the secret room", "creeper? more like cat toy",
        "nine lives, zero respawns", "ender pearl? mine now", "this box is mine", "if it fits, i sits (in a boat)",
        "bonk. (the villager)", "i am not stuck. i live here", "stop mining my floor")),
    "wink": Emotion("^", "-", "^", "", "bright_magenta", (
        "psst. a secret room", "i saw nothing", "you did not see me", "between us cats", "wink wink, nice build",
        "i know where it is", "hint: dig down", "trust me", "i have a plan")),
    "love": Emotion("^", "^", "w", "<3", "hot_pink", (
        "i love this server", "best humans ever", "purr purr", "thank you for the fish", "everyone is welcome",
        "love this world", "pets for everyone", "you are my favorite", "stay a while")),
    "cool": Emotion("8", "8", "^", "", "turquoise2", (
        "ping is low. as always", "too cool for lag", "sunglasses on. tps fine", "smooth ticks only",
        "cool cats keep backups", "nothing can crash me", "stay cool, stay online", "cats and chill")),
    "proud": Emotion("^", "^", "v", "", "green3", (
        "backed up and ready", "all checks green", "i fixed it. mostly me", "everything is in order",
        "good job, team", "uptime looks great", "i organised the chests", "my server, my rules", "nicely done")),
    "smug": Emotion("~", "~", "v", "hm", "gold3", (
        "told you it was fine", "i knew the backup worked", "called it", "tps? perfect, as usual",
        "i never doubted the redstone", "obviously i was right", "heh. easy.", "nailed it")),
    "excited": Emotion("*", "*", "D", "!!", "gold1", (
        "we are online!", "players incoming!", "time to build!", "new world, new fish", "start the adventure!",
        "so many blocks!", "zoomies in the lobby", "lets go! (and fish)", "the server is awake!")),
    "party": Emotion("^", "^", "D", "*~*", "orchid", (
        "party at spawn!", "fireworks for everyone", "cake for the server", "the world is up! yay",
        "dance party in the nether", "confetti time", "happy birthday, world", "a feast of fish")),
    "hungry": Emotion("0", "0", "p", "nom", "orange1", (
        "feed me. then play", "any fish in the chest?", "nom. is that a fish?", "snack break at spawn",
        "i smell salmon", "the cod looks tasty", "chicken? chicken please", "empty bowl. empty hopes")),
    "shy": Emotion(".", ".", "_", "//", "plum1", (
        "oh. hello there", "i was not looking", "hiding behind the chest", "do not look at me",
        "pretend i am a block", "just passing through", "sorry. i am shy", "this is my quiet corner")),
}
MOODS = tuple(EMOTIONS)


# ---------- drawing ----------
def render(avatar, mood, caption):
    """The art of one cat: an avatar wearing an emotion and saying a caption."""
    e = EMOTIONS[mood]
    text = "\n".join(AVATARS[avatar])
    for slot, value in (("{L}", e.left), ("{R}", e.right), ("{m}", e.mouth), ("{a}", e.aura), ("{t}", caption)):
        text = text.replace(slot, value)
    return "\n".join(line.rstrip() for line in text.splitlines())


@functools.lru_cache(maxsize=None)
def fitting(avatar, mood):
    """The captions of a mood that fit beside an avatar (the walker has little room)."""
    return tuple(c for c in EMOTIONS[mood].captions if max(map(len, render(avatar, mood, c).splitlines())) <= MAX_WIDTH)


def total(moods=None):
    """How many different cats those moods can make (all of them when None)."""
    return sum(len(fitting(a, m)) for m in (moods or MOODS) for a in AVATARS)


def everything(moods=None):
    """Every cat of those moods: (art, rich colour, mood), lazily."""
    for m in (moods or MOODS):
        for a in AVATARS:
            for c in fitting(a, m):
                yield render(a, m, c), EMOTIONS[m].color, m


def choose(moods, luck):
    """(avatar, mood, caption) for a number in [0, 1): spread over the moods, then the avatars, then the captions. The same luck always
    gives the same cat, and every cat of those moods can come up."""
    x = min(max(float(luck), 0.0), 0.9999999999)
    x *= len(moods)
    i = int(x)
    x = (x - i) * len(AVATARS)
    j = int(x)
    captions = fitting(tuple(AVATARS)[j], moods[i])
    return tuple(AVATARS)[j], moods[i], captions[int((x - j) * len(captions))]


def cat_of(moods, luck):
    """(art, rich colour) of the cat that `luck` picks among those moods."""
    avatar, mood, caption = choose(tuple(moods), luck)
    return render(avatar, mood, caption), EMOTIONS[mood].color


# where the popover puts a cat, and which moods fit there
WHERE = {"stopped": ("sleepy", "bored", "calm", "shy"),
         "starting": ("curious", "excited", "alert", "surprised", "hungry"),
         "crashed": ("sad", "hurt", "dizzy", "dead", "scared", "worried"),
         "quiet": ("calm", "happy", "proud", "cool", "smug", "wink", "hungry", "love"),
         "log": ("calm", "alert", "curious", "surprised", "worried", "silly"),
         "free": MOODS}

# what a command's cat feels (the commands that end with a cat at all are these)
_START = ("excited", "happy", "proud", "party", "curious")
_STOP = ("sleepy", "bored", "calm", "shy")
COMMAND_MOODS = {"start": _START, "up": _START, "stop": _STOP, "down": _STOP,
                 "restart": ("dizzy", "worried", "curious", "alert", "excited"),
                 "status": ("calm", "happy", "cool", "proud", "smug"),
                 "servers": ("calm", "curious", "happy", "hungry"), "ls": ("calm", "curious", "happy", "hungry"),
                 "backup": ("proud", "smug", "cool", "happy", "love"),
                 "doctor": ("curious", "alert", "worried", "surprised", "proud"),
                 "vpn": ("alert", "cool", "curious", "smug", "wink"),
                 "game": ("silly", "excited", "wink", "party", "hungry"),
                 "menubar": ("cool", "happy", "curious", "wink", "calm"),
                 "fix": ("proud", "cool", "happy", "calm", "smug"),
                 "health": ("calm", "happy", "proud", "cool"),
                 "res": ("cool", "calm", "curious", "alert"),
                 "mods": ("curious", "excited", "happy", "cool"),
                 "share": ("wink", "happy", "love", "party"),
                 "tune": ("cool", "proud", "smug", "excited"),
                 "commands": ("curious", "wink", "silly", "happy"),
                 "help": ("calm", "wink", "curious", "happy"),
                 "pregen": ("sleepy", "proud", "excited", "alert"),
                 "world": ("proud", "curious", "happy", "love"),
                 "speedtest": ("cool", "excited", "alert", "curious"),
                 "cat": ("happy", "love", "silly", "party", "wink")}


def pick(where, luck):
    """The art of one cat for a place of the popover (`WHERE`); the same luck always gives the same cat."""
    return cat_of(WHERE[where], luck)[0]


# ---------- one-line cats, for the end of a notification ----------
TINY_FACES = ("({L}.{R})", "={L}.{R}=", "(={L}.{R}=)", "({L}{m}{R})", "/{L}.{R}/", "(~{L}.{R}~)", "(<{L}.{R}>)", "(={L}{m}{R}=)")


def tiny(moods=None, rng=random):
    """A one-line cat with a caption, like "=^.^= i did not push the creeper". `moods`: one mood, several, or None for any."""
    if isinstance(moods, str):
        moods = (moods,)
    mood = rng.choice(tuple(moods or MOODS))
    e = EMOTIONS[mood]
    face = rng.choice(TINY_FACES).replace("{L}", e.left).replace("{R}", e.right).replace("{m}", e.mouth)
    return f"{face} {rng.choice(e.captions)}"


# ---------- showing ----------
def wanted():
    """Cats are allowed at all (`mc cat off` and MC_NO_CAT=1 switch them off). The menu bar icon asks this one."""
    return bool(setting("cats", True)) and not os.environ.get("MC_NO_CAT")


def enabled():
    return wanted() and sys.stdout.isatty()


def show_art(console, art, color):
    console.print(f"[{color}]{art}[/]", markup=True, highlight=False)


def show(console, moods=None, avatar=None, rng=random):
    """Print one random cat (of those moods, in that avatar). Returns its (avatar, mood)."""
    moods = tuple(moods or MOODS)
    mood = rng.choice(moods)
    name = avatar or rng.choice(tuple(AVATARS))
    show_art(console, render(name, mood, rng.choice(fitting(name, mood))), EMOTIONS[mood].color)
    return name, mood


def gallery(console):
    """Every avatar once, then every emotion once (not the thousands of combinations)."""
    for name in AVATARS:
        console.print(name, style="dim", markup=False)
        show_art(console, render(name, "calm", fitting(name, "calm")[0]), EMOTIONS["calm"].color)
        console.print()
    for mood in MOODS:
        console.print(mood, style="dim", markup=False)
        show_art(console, render("classic", mood, EMOTIONS[mood].captions[0]), EMOTIONS[mood].color)
        console.print()
    console.print(f"{total()} different cats: {len(AVATARS)} avatars, {len(MOODS)} moods, and what each mood says.")


def maybe(console, command=None):
    """Occasionally print a cat that feels like the command, but never after an error and never into a pipe."""
    chance = float(setting("cat_chance", CHANCE))
    if sys.exc_info()[0] is None and enabled() and random.random() < chance:
        console.print()
        show(console, COMMAND_MOODS.get(command))


def set_enabled(on):
    save_setting("cats", on)


def set_chance(chance):
    save_setting("cat_chance", float(chance))
