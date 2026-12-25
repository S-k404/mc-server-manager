"""`mc chat`: the chat of a server, on its own. Read it live, send as an admin, search the old logs (also the gzipped ones).

Chat is what the server logs as `<Name> text`; joins and leaves are shown with it. Nothing typed by a person reaches the console as
text to be parsed: a message is put into a JSON text component (`tellraw`), so quotes and backslashes in it stay text.
"""
import gzip
import json
import re
import time
import zlib
from datetime import date, datetime

from . import game, players
from .core import die

ADMIN_PREFIX = "[Admin] "
MAX_MESSAGE = 256
GZ_MAX = 200 * 1024 * 1024            # characters read from one packed log: a damaged file must not fill the memory
NAME_TEXT_RE = re.compile(r"^<(\w{1,16})> (.*)$")
GZ_DATE_RE = re.compile(r"^(\d{4})-(\d\d)-(\d\d)-\d+\.log\.gz$")
LINE_RE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] \[[^\]]+\]: (.*)$")


def _known(s):
    return {e["name"] for e in s.json_list("usercache.json") if isinstance(e, dict) and "name" in e}


def _chat_parts(text):
    """(name, message) of a chat line's text, else None. A '[Not Secure] ' prefix is dropped."""
    m = NAME_TEXT_RE.match(text.replace("[Not Secure] ", "", 1))
    return (m.group(1), m.group(2)) if m else None


def recent(s, n=20):
    """[(time, kind, text)] for the last n chat, join and leave lines of the current log (oldest first)."""
    if not s.log_path.exists():
        return []
    known = _known(s)
    rows = [game.classify(line, known) for line in game.tail_text(s.log_path).splitlines()]
    return [r for r in rows if r and r[1] in ("chat", "join", "leave")][-n:]


def send(s, text):
    """Say something in the game as an admin, without going through `say`: a tellraw whose text is JSON-quoted. Returns the line sent."""
    text = players.clean_text(text)
    if not text:
        die("Type a message to send.")
    if len(text) > MAX_MESSAGE:
        die(f"A chat message is {MAX_MESSAGE} characters at most.")
    s.require_up()
    component = json.dumps({"text": ADMIN_PREFIX + text, "color": "gold"})
    s.run("tellraw @a " + component)
    return ADMIN_PREFIX + text


def follow(s, emit, stop=lambda: False, poll=0.5, sleep=time.sleep):
    """Call emit(time, kind, text) for every new chat, join or leave line of the current log until stop() says so. Follows a log that is
    replaced (a restart starts a new latest.log)."""
    known = _known(s)
    pos, ino = None, None
    while not stop():
        try:
            st = s.log_path.stat()
        except OSError:
            sleep(poll)
            continue
        if ino != st.st_ino or (pos is not None and st.st_size < pos):
            pos = 0 if ino is not None else st.st_size          # a new file is read from its start; the first look starts at the end
            ino = st.st_ino
        if st.st_size > pos:
            with open(s.log_path, "rb") as f:
                f.seek(pos)
                data = f.read(1 << 20)
            end = data.rfind(b"\n") + 1
            for line in data[:end].decode(errors="replace").splitlines():
                row = game.classify(line, known)
                if row and row[1] in ("chat", "join", "leave"):
                    emit(*row)
            pos += end
        sleep(poll)


# ---------- searching the old logs ----------
def parse_since(text):
    """'2d', '12h', '30m', '1w' -> seconds."""
    m = re.fullmatch(r"(\d+)\s*([mhdw])", str(text).strip().lower())
    if not m:
        die("Use a time like 30m, 12h, 2d or 1w.")
    return int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}[m.group(2)]


def _lines_of(path):
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
            read = 0
            for line in f:
                read += len(line)
                if read > GZ_MAX:
                    return
                yield line.rstrip("\n")
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                yield line.rstrip("\n")


def log_files(s):
    """[(day, path)] for logs/*.log.gz (dated by their names) and the current latest.log (dated by when it was last written), oldest first."""
    out = []
    folder = s.dir / "logs"
    if folder.is_dir():
        for p in folder.glob("*.log.gz"):
            m = GZ_DATE_RE.match(p.name)
            if m:
                out.append((date(int(m.group(1)), int(m.group(2)), int(m.group(3))), p))
    if s.log_path.exists():
        out.append((date.fromtimestamp(s.log_path.stat().st_mtime), s.log_path))
    return sorted(out, key=lambda x: (x[0], x[1].name))


def search(s, word, since=None, limit=200, now=None):
    """[(datetime, name, message)] of chat lines holding `word` (any capitals), oldest first, at most `limit` (the newest ones)."""
    word = (word or "").strip().lower()
    if not word:
        die("What should I look for? mc chat --search WORD")
    now = now or time.time()
    cutoff = now - parse_since(since) if since else None
    found = []
    for day, path in log_files(s):
        if cutoff is not None and datetime.combine(day, datetime.max.time()).timestamp() < cutoff:
            continue                                                 # this whole day is older than the window
        try:
            for line in _lines_of(path):
                m = LINE_RE.match(line)
                parts = _chat_parts(m.group(2)) if m else None
                if not parts or word not in parts[1].lower() and word not in parts[0].lower():
                    continue
                when = datetime.combine(day, datetime.strptime(m.group(1), "%H:%M:%S").time())
                if cutoff is None or when.timestamp() >= cutoff:
                    found.append((when, parts[0], parts[1]))
        except (OSError, EOFError, gzip.BadGzipFile, zlib.error):
            continue                                                 # a damaged or half-written log is skipped, the rest still counts
    return sorted(found, key=lambda r: r[0])[-limit:]
