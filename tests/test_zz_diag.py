"""TEMPORARY: what icacls and os.replace do to a file's access list on the Windows runner. Removed once understood."""
import os
import subprocess
import sys

import pytest

from mcctl import atomic, core, platform


def ic(*args):
    r = subprocess.run(["icacls", *map(str, args)], capture_output=True, text=True)
    return f"$ icacls {' '.join(map(str, args))}   rc={r.returncode}\n{r.stdout.strip()}{r.stderr.strip()}"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
@pytest.mark.parametrize("where", ["tmp_path", "home"])
def test_diag(tmp_path, where):
    base = tmp_path if where == "tmp_path" else core.ROOT
    log = [f"where={where} base={base}", ic(base)]
    f = base / "diag-plain.txt"
    f.write_text("x")
    log += ["fresh file:", ic(f), "sid=" + repr(platform._windows_sid())]
    log += ["make_private -> " + repr(platform.make_private(f)), ic(f)]
    os.chmod(f, 0o600)
    log += ["after chmod:", ic(f)]
    g = base / "diag-moved.txt"
    os.replace(f, g)
    log += ["after replace:", ic(g)]
    h = base / "diag-atomic.json"
    atomic.write_atomic(h, b"{}", mode=0o600)
    log += ["write_atomic(mode=0o600):", ic(h)]
    for p in (g, h):
        p.unlink()
    assert False, "\n".join(log)
