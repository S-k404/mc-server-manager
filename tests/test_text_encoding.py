"""Text files are UTF-8 whatever the machine's default text encoding is.

Python opens a text file in the locale's encoding unless it is told otherwise: UTF-8 on macOS and Linux, a legacy code page
(cp1252) on Windows. Code that names no encoding therefore reads and writes different bytes on the two. Two kinds of test keep
that honest:

* `test_every_text_read_and_write_names_its_encoding` parses the code and fails on any text-mode read or write that does not
  say `encoding=`, so a new one cannot slip in;
* the others run mc in a child Python whose default encoding is NOT UTF-8 (the C locale on macOS and Linux, cp1252 on Windows)
  and check what it did to files holding non-ASCII text, or bytes that are not UTF-8 at all (written earlier with the Windows
  default, or by hand in Latin-1).

Python's UTF-8 mode is deliberately not switched on for mc: it would also change how any subprocess output read with
`text=True` is decoded. Each call names its encoding instead.

This file is plain ASCII: the non-ASCII text in the cases is written as escapes.
"""
import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SOURCES = [*sorted((REPO / "mcctl").rglob("*.py")), REPO / "mc_agent.py", *sorted((REPO / "scripts").glob("*.py"))]

# `x.open(...)` where x is one of these is not opening a text file with Path.open's signature.
NOT_PATHS = {"os", "tarfile", "webbrowser", "zipfile", "gzip", "bz2", "lzma"}


# ---------- the guard ----------
def _mode(call, position):
    """The literal mode of an open() call: "r" when it gives none, None when it is not a literal."""
    node = call.args[position] if len(call.args) > position else next((k.value for k in call.keywords if k.arg == "mode"), None)
    if node is None:
        return "r"
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def unspecified(tree):
    """(line, what) for every text-mode read or write in `tree` that does not name its encoding."""
    return [(call.lineno, what) for call, what in unspecified_calls(tree)]


def unspecified_calls(tree):
    """(call node, what) for every text-mode read or write in `tree` that does not name its encoding."""
    found = []
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        func, names = call.func, {k.arg for k in call.keywords}
        if None in names:                                           # **kwargs: cannot tell
            continue
        if isinstance(func, ast.Attribute) and func.attr in ("read_text", "write_text"):
            encoding_at = 0 if func.attr == "read_text" else 1      # read_text(encoding, errors) / write_text(data, encoding, ...)
            if "encoding" not in names and len(call.args) <= encoding_at:
                found.append((call, f".{func.attr}()"))
            continue
        receiver = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else None
        if isinstance(func, ast.Name) and func.id == "open" or isinstance(func, ast.Attribute) and func.attr == "fdopen" \
                or receiver == "io" and func.attr == "open":
            mode_at, encoding_at = 1, 3                             # open(file, mode, buffering, encoding)
        elif isinstance(func, ast.Attribute) and func.attr == "open" and receiver not in NOT_PATHS:
            mode_at, encoding_at = 0, 2                             # Path.open(mode, buffering, encoding)
        else:
            continue
        mode = _mode(call, mode_at)
        if (mode is None or "b" not in mode) and "encoding" not in names and len(call.args) <= encoding_at:
            found.append((call, "open()"))
    return found


@pytest.mark.parametrize("code, flagged", [
    ("p.read_text()", True), ("p.read_text(errors='replace')", True),
    ("p.read_text(encoding='utf-8')", False), ("p.read_text('utf-8')", False),
    ("p.write_text(t)", True), ("p.write_text(t, encoding='utf-8')", False), ("p.write_text(t, 'utf-8')", False),
    ("open(p)", True), ("open(p, 'w')", True), ("open(p, 'rb')", False), ("open(p, 'a', encoding='utf-8')", False),
    ("p.open()", True), ("p.open('a')", True), ("p.open('rb')", False), ("p.open('r', encoding='utf-8')", False),
    ("os.fdopen(fd, 'a')", True), ("os.fdopen(fd, 'wb')", False), ("os.fdopen(fd, 'a', encoding='utf-8')", False),
    ("os.open(p, flags)", False), ("tarfile.open(p)", False),
])
def test_the_guard_knows_a_call_that_names_no_encoding(code, flagged):
    assert bool(unspecified(ast.parse(code))) is flagged


def test_every_text_read_and_write_names_its_encoding():
    bad = []
    for path in SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        bad += [f"{path.relative_to(REPO).as_posix()}:{line}: {what}" for line, what in unspecified(tree)]
    assert not bad, (f"{len(bad)} text read(s) or write(s) use the machine's default encoding; add encoding=\"utf-8\" "
                     "(and errors=\"replace\" when reading something a person or another program wrote). First few:\n" + "\n".join(bad[:10]))


# ---------- behaviour, in a Python whose default encoding is not UTF-8 ----------
# Written as plain ASCII source (the child reads it in the C locale): bytes and characters are escapes.
CHILD = r'''
import json, os, sys
sys.path.insert(0, os.environ["MC_REPO"])
from pathlib import Path

out = {"default_encoding": open(os.devnull).encoding}
HOME = Path(os.environ["MC_HOME"])


def case(fn):
    try:
        out[fn.__name__] = {"value": fn()}
    except BaseException as e:                 # a crash is the result being tested
        out[fn.__name__] = {"error": type(e).__name__ + ": " + str(e).encode("ascii", "backslashreplace").decode()}
    return fn


from mcctl import core


def server(name, props):
    d = HOME / "servers" / name
    d.mkdir(parents=True)
    (d / "instance.json").write_text(json.dumps({"name": name, "mc_version": "26.3", "loader": "fabric", "java_major": 25, "port": 25565}))
    (d / "server.properties").write_bytes(props)
    return core.Server(name)


def disk(s):
    return (s.dir / "server.properties").read_bytes().hex()


@case
def props_read_utf8():
    return server("a", b"motd=Caf\xc3\xa9 \xe2\x98\x83\ndifficulty=easy\n").props()


@case
def set_prop_leaves_other_lines_alone():
    s = server("b", b"motd=Caf\xc3\xa9\ndifficulty=easy\n")
    s.set_prop("difficulty", "hard")
    return disk(s)


@case
def set_prop_writes_utf8():
    s = server("c", b"difficulty=easy\n")
    s.set_prop("motd", "Caf\u00e9 \u4e16\u754c")
    return {"disk": disk(s), "read_back": s.prop("motd")}


@case
def props_read_legacy():
    return server("d", b"level-name=world\nmotd=Caf\xe9\n").props()


@case
def set_prop_keeps_legacy_bytes():
    s = server("e", b"motd=Caf\xe9\nlevel-name=world\nnote=\xc3\xa9 \x93quoted\x94\n")
    s.set_prop("level-name", "lobby")
    return disk(s)


@case
def set_prop_keeps_line_endings():
    lf, crlf, bare = server("f1", b"a=1\nb=2\n"), server("f2", b"a=1\r\nb=2\r\n"), server("f3", b"a=1\nb=2")
    for s in (lf, crlf):
        s.set_prop("b", "3")
        s.set_prop("c", "4")
    bare.set_prop("c", "4")
    return {"lf": disk(lf), "crlf": disk(crlf), "unterminated": disk(bare)}


@case
def voice_config_edit_keeps_legacy_bytes():
    p = HOME / "voicechat-server.properties"
    p.write_bytes(b"# voice \xe9\nport=24454\nvoice_host=\n")
    core.set_property(p, "voice_host", "203.0.113.5:24454")
    return p.read_bytes().hex()


@case
def event_log_survives_bytes_that_are_not_text():
    from mcctl import events
    events.path().write_bytes(b'{"ts": 1, "server": null, "kind": "a", "text": "one"}\n\x81\x8d\xe9\xff not json\n'
                              b'{"ts": 2, "server": null, "kind": "a", "text": "two"}\n')
    return [e["text"] for e in events.recent(10)]


@case
def metrics_log_survives_bytes_that_are_not_text():
    from mcctl import metrics
    metrics.path().write_bytes(b'{"ts": 100, "sys": {}, "servers": {}}\n\x81\x8d\xe9 broken\n{"ts": 200, "sys": {}, "servers": {}}\n')
    return [r["ts"] for r in metrics.load(1000, now=300)]


@case
def agent_log_is_utf8():
    from mcctl import agent
    agent.log("backed up Caf\u00e9 \u4e16\u754c")
    return agent.LOG_FILE.read_bytes().hex()


@case
def error_log_is_utf8():
    from mcctl import errlog
    errlog.record(ValueError("Caf\u00e9 \u4e16\u754c"), ["info"])
    return errlog.LOG.read_bytes().hex()


@case
def tunnel_env_file_reads_utf8():
    from mcctl import vpn
    vpn.ENV_FILE.parent.mkdir(exist_ok=True)
    vpn.ENV_FILE.write_bytes(b"WIREGUARD_PRIVATE_KEY=abc\nSERVER_NAMES=Caf\xc3\xa9\n")
    return {"configured": vpn.configured(), "values": vpn._env_values()}


print(json.dumps(out))
'''


@pytest.fixture(scope="module")
def child(tmp_path_factory):
    """What the child Python reported, per case. Skips if this machine will not give it a non-UTF-8 default."""
    env = {**os.environ, "MC_HOME": str(tmp_path_factory.mktemp("mc-encoding-home")), "MC_REPO": str(REPO),
           "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "C", "LANG": "C"}       # LC_ALL is ignored on Windows: cp1252 there
    env.pop("PYTHONIOENCODING", None)
    assert CHILD.isascii()      # on Linux the child decodes its command line in the C locale, so a non-ASCII character in `-c` cannot start
    done = subprocess.run([sys.executable, "-c", CHILD], env=env, capture_output=True, timeout=180)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")[-3000:]
    out = json.loads(done.stdout)
    if out.pop("default_encoding").lower().replace("-", "").replace("_", "") == "utf8":
        pytest.skip("this machine would not give the child a default encoding other than UTF-8")
    return out


def result(child, name):
    got = child[name]
    if "error" in got:
        pytest.fail(got["error"])
    return got["value"]


def on_disk(child, name, key=None):
    value = result(child, name)
    return bytes.fromhex(value[key] if key else value)


def test_server_properties_with_non_ascii_text_is_read_as_utf8(child):
    assert result(child, "props_read_utf8") == {"motd": "Café ☃", "difficulty": "easy"}


def test_changing_one_setting_leaves_every_other_line_alone(child):
    assert on_disk(child, "set_prop_leaves_other_lines_alone") == b"motd=Caf\xc3\xa9\ndifficulty=hard\n"


def test_a_setting_with_non_ascii_text_is_saved_as_utf8(child):
    got = result(child, "set_prop_writes_utf8")
    assert bytes.fromhex(got["disk"]) == b"difficulty=easy\nmotd=Caf\xc3\xa9 \xe4\xb8\x96\xe7\x95\x8c\n"
    assert got["read_back"] == "Café 世界"


def test_a_server_properties_that_is_not_utf8_still_reads(child):
    assert result(child, "props_read_legacy") == {"level-name": "world", "motd": "Café"}


def test_a_server_properties_that_is_not_utf8_keeps_its_bytes_when_one_setting_changes(child):
    assert on_disk(child, "set_prop_keeps_legacy_bytes") == b"motd=Caf\xe9\nlevel-name=lobby\nnote=\xc3\xa9 \x93quoted\x94\n"


def test_changing_a_setting_keeps_the_files_line_endings(child):
    got = result(child, "set_prop_keeps_line_endings")
    assert bytes.fromhex(got["lf"]) == b"a=1\nb=3\nc=4\n"
    assert bytes.fromhex(got["crlf"]) == b"a=1\r\nb=3\r\nc=4\r\n"
    assert bytes.fromhex(got["unterminated"]) == b"a=1\nb=2\nc=4\n"


def test_the_voice_chat_config_keeps_its_bytes_when_one_line_changes(child):
    assert on_disk(child, "voice_config_edit_keeps_legacy_bytes") == b"# voice \xe9\nport=24454\nvoice_host=203.0.113.5:24454\n"


def test_the_event_log_survives_bytes_that_are_not_text(child):
    assert result(child, "event_log_survives_bytes_that_are_not_text") == ["one", "two"]


def test_the_metrics_log_survives_bytes_that_are_not_text(child):
    assert result(child, "metrics_log_survives_bytes_that_are_not_text") == [100, 200]


def test_the_agent_log_is_utf8(child):
    assert on_disk(child, "agent_log_is_utf8").rstrip(b"\r\n").endswith(b"backed up Caf\xc3\xa9 \xe4\xb8\x96\xe7\x95\x8c")   # CRLF on Windows


def test_the_error_log_is_utf8_and_recording_an_error_cannot_fail_on_its_text(child):
    assert "Café 世界".encode() in on_disk(child, "error_log_is_utf8")


def test_the_tunnel_env_file_is_read_as_utf8(child):
    assert result(child, "tunnel_env_file_reads_utf8") == {
        "configured": True, "values": {"WIREGUARD_PRIVATE_KEY": "abc", "SERVER_NAMES": "Café"}}
