"""Unexpected errors (bugs, not "that name is taken"): a short message on screen, the full traceback in logs/mc-errors.log.

The log rotates at 1 MB (mc-errors.log.1 to .3 are older ones). Secrets are removed with redact.redact, and only the command
words are logged, never its arguments (a password can be one). `MC_DEBUG=1` shows the traceback on screen as well.
"""
import sys
import time
import traceback

from .atomic import append_log
from .core import ROOT
from .redact import redact

LOG = ROOT / "logs" / "mc-errors.log"
MAX_BYTES = 1_000_000
KEEP = 3


def record(exc, argv=()):
    """Append the traceback of `exc` to the error log and return the log's path. Never raises (an error handler that fails
    would hide the real error)."""
    words = " ".join(list(argv)[:2]) + (" ..." if len(argv) > 2 else "")
    text = (f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} | mc {words} | python {sys.version.split()[0]} | {sys.platform}\n"
            + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) + "\n")
    append_log(LOG, redact(text), MAX_BYTES, KEEP)
    return LOG
