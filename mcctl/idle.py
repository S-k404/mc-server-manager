"""Stop a server nobody has been on for a while, so a laptop left alone doesn't run its battery flat.

Off unless the server's `idle_stop` (minutes) is set: `mc set idle_stop 30`. The agent calls `check` on every pass for a running server.
While the player list is empty it counts; when the count reaches `idle_stop` it starts an ordinary stop countdown (`countdown.py`: the
dashboard shows it with a Cancel button, anyone who joins meanwhile is warned in chat, `mc cancel` stops it). If somebody joins during
that minute the agent calls its own stop off and starts counting again. A server that can't say who is on (still starting, hung) is never
counted as empty, and a restart or a stop somebody else asked for is left alone. A server that is pre-generating its world
(`mc pregen`) is working, so it is never stopped for being empty.
"""
import time

from . import countdown, events, pregen
from .core import parse_player_list

WARNING = 60        # seconds between "nobody has been on for N minutes" and the stop itself (two agent passes to notice a joiner)


def nobody_on(s):
    """True or False; None when the server can't say (starting, hung, or the reply wasn't a player list)."""
    if not s.accepting():
        return None
    parsed = parse_player_list(s.run("list"))
    return None if parsed is None else not parsed[1]


def check(s, st, now=None):
    """One agent step for a running server; `st` is its slice of the agent's state. Returns what it just started doing ('' if nothing)."""
    now = now or time.time()
    limit = s.inst.idle_stop * 60
    plan = countdown.pending(s)
    mine = bool(plan) and plan["id"] == st.get("idle_plan")
    if not mine:
        st.pop("idle_plan", None)

    if not limit:                                           # off (or switched off while our own countdown was running)
        st.pop("empty_since", None)
        if mine:
            countdown.cancel(s, say=False)
            st.pop("idle_plan", None)
            events.add(s.name, "info", "stop for an empty server called off: idle stop is off")
        return ""
    if plan and not mine:                                   # a restart or stop somebody else asked for is already on its way
        st.pop("empty_since", None)
        return ""

    if pregen.running(s, now):                                 # a pre-generation is at work: the server isn't idle, whoever is on
        st.pop("empty_since", None)
        if mine:
            countdown.cancel(s, say=True)
            st.pop("idle_plan", None)
            events.add(s.name, "info", "stop for an empty server called off: a pre-generation is running")
        return ""

    run = s.started_at()
    if st.get("idle_run") != run:                           # a new run of the server (or the first look at it): count from now
        st["idle_run"] = run
        st.pop("empty_since", None)

    empty = nobody_on(s)
    if empty is None:                                       # can't tell: never stop a server on a guess
        st.pop("empty_since", None)
        return ""
    if not empty:
        st.pop("empty_since", None)
        if mine:
            countdown.cancel(s, say=True)
            st.pop("idle_plan", None)
            events.add(s.name, "info", "stop for an empty server called off: a player joined")
        return ""

    since = st.setdefault("empty_since", now)
    if mine or now - since < limit:
        return ""
    plan = countdown.schedule(s, "stop", WARNING)
    st["idle_plan"] = plan["id"]
    minutes = s.inst.idle_stop
    said = f"nobody has been on for {minutes} minute{'s' if minutes != 1 else ''}: stopping to save battery"
    events.add(s.name, "info", said)
    return said
