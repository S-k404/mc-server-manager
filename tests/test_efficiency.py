"""The dashboard stays near-idle: history is read from the end of the file, a crash is explained once per run, and a tab redraws
only what changed. Each test checks the saving AND that the answer is the same as before."""
import asyncio
import json
import time

import pytest

from mcctl import events, metrics, resources, servers
from mcctl.tui import app as tui
from test_tui import ready


# ===================================================================== metrics.recent
def write_rows(rows, junk_at=None):
    with open(metrics.path(), "w") as f:
        for i, r in enumerate(rows):
            f.write(("{ cut off\n" if junk_at == i else "") + json.dumps(r) + "\n")


def rows_every(seconds, count, now):
    return [{"ts": now - (count - i) * seconds, "sys": {"cpu": float(i % 50), "ram": 50.0, "net": 1.0}, "servers": {}} for i in range(count)]


@pytest.mark.parametrize("window", [10, 100, 1000, 3000, 10**9])
@pytest.mark.parametrize("chunk", [64, 500, 262_144])
def test_recent_gives_the_same_rows_as_reading_the_whole_file(window, chunk):
    now = 1_000_000.0
    write_rows(rows_every(30, 200, now))
    assert metrics.recent(window, now, chunk=chunk) == metrics.load(window, now)


def test_recent_copes_with_an_unreadable_row_a_missing_file_and_a_window_with_nothing_in_it():
    now = 1_000_000.0
    assert metrics.recent(3600, now) == []                                  # no file yet
    write_rows(rows_every(30, 100, now), junk_at=40)                        # a half-written row in the middle
    assert metrics.recent(10**9, now, chunk=100) == metrics.load(10**9, now) and len(metrics.recent(10**9, now)) == 100
    assert metrics.recent(60, now + 10**6) == []                            # everything is older than the window
    metrics.path().write_text("")
    assert metrics.recent(3600, now) == []


def test_recent_reads_the_end_of_a_big_file_not_all_of_it(monkeypatch):
    now = time.time()
    write_rows(rows_every(30, 40_000, now))                                 # two weeks and a bit of rows
    size = metrics.path().stat().st_size
    seen = {"bytes": 0}
    real_open = open

    class Counting:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            self.f.__enter__()
            return self

        def __exit__(self, *a):
            return self.f.__exit__(*a)

        def seek(self, *a):
            return self.f.seek(*a)

        def read(self, n=-1):
            data = self.f.read(n)
            seen["bytes"] += len(data)
            return data
    monkeypatch.setattr(metrics, "open", lambda *a, **k: Counting(real_open(*a, **k)), raising=False)
    rows = metrics.recent(3600, now)
    monkeypatch.undo()
    assert len(rows) == 120 and rows == metrics.load(3600, now)
    assert size > 3_000_000 and seen["bytes"] < 400_000                     # an hour of a multi-MB file costs a few hundred KB at most


def test_series_without_rows_gives_the_same_graph_as_before(monkeypatch):
    now = time.time()
    write_rows(rows_every(30, 3000, now))
    assert metrics.series("sys", "cpu", 3600, points=30, now=now) == \
        metrics.series("sys", "cpu", 3600, points=30, now=now, rows=metrics.load(3600, now))


# ===================================================================== crash summaries
def crashed(make_server, log_lines=2000):
    s = make_server("pytest-crash", desired="running")
    s.state_dir.mkdir()
    (s.state_dir / "exit").write_text("1")
    (s.state_dir / "started").write_text(str(time.time() - 600))
    (s.dir / "logs").mkdir()
    (s.dir / "logs" / "latest.log").write_text("[12:00:00] [Server thread/INFO]: fine\n" * log_lines
                                              + "[12:00:01] [Server thread/ERROR]: java.lang.OutOfMemoryError: Java heap space\n")
    return s


@pytest.fixture
def counted(monkeypatch):
    calls = []
    real = servers._crash_summary
    monkeypatch.setattr(servers, "_crash_summary", lambda s: calls.append(s.name) or real(s))
    servers._crash_cache.clear()
    return calls


def test_a_crash_is_explained_once_per_run_not_once_per_refresh(make_server, counted):
    s = crashed(make_server)
    first = servers.crash_summary(s)
    for _ in range(50):                                                    # the dashboard asks every second
        assert servers.crash_summary(s) == first
    assert counted == [s.name] and "OutOfMemoryError" in first["headline"] and first["suspects"] == []


def test_the_explanation_is_worked_out_again_when_anything_it_rests_on_changes(make_server, counted):
    s = crashed(make_server)
    servers.crash_summary(s)
    with open(s.dir / "logs" / "latest.log", "a") as f:                     # the log grew
        f.write("[12:00:02] [Server thread/ERROR]: Caused by: java.lang.StackOverflowError\n")
    again = servers.crash_summary(s)
    assert len(counted) == 2 and "StackOverflowError" in again["headline"]
    (s.dir / "crash-reports").mkdir()                                       # a crash report appeared
    (s.dir / "crash-reports" / "crash-1.txt").write_text("Description: Exception ticking world\n")
    assert "Exception ticking world" in servers.crash_summary(s)["headline"] and len(counted) == 3
    (s.state_dir / "started").write_text(str(time.time()))                  # a new run
    servers.crash_summary(s)
    assert len(counted) == 4
    (s.state_dir / "exit").write_text("137")                                # ... that ended differently
    servers.crash_summary(s)
    assert len(counted) == 5


def test_a_caller_changing_the_answer_cannot_change_what_the_next_caller_sees(make_server, counted):
    s = crashed(make_server)
    servers.crash_summary(s)["headline"] = "scribbled over"
    assert servers.crash_summary(s)["headline"] != "scribbled over"


def test_only_the_end_of_a_huge_log_is_read(make_server, counted, monkeypatch):
    s = crashed(make_server, log_lines=1)
    log = s.dir / "logs" / "latest.log"
    with open(log, "w") as f:
        f.write("[11:00:00] [Server thread/ERROR]: Exception at the very start, long ago\n")
        f.write("[11:00:01] [Server thread/INFO]: filler filler filler filler filler filler\n" * 40_000)      # about 2.6 MB
        f.write("[12:00:01] [Server thread/ERROR]: Exception ticking world: the real one\n")
    real_read_text = type(log).read_text

    def read_text(self, *a, **k):
        if self == log:
            pytest.fail("read the whole log")
        return real_read_text(self, *a, **k)
    monkeypatch.setattr(type(log), "read_text", read_text)
    summary = servers.crash_summary(s)
    assert "the real one" in summary["headline"] and not any("very start" in line for line in summary["tail"])


# ===================================================================== the world is not walked by the agent
def test_the_agents_samples_never_measure_a_world_but_the_dashboards_still_do(make_server, monkeypatch):
    s = make_server()
    (s.world_dir).mkdir()
    (s.world_dir / "level.dat").write_bytes(b"x" * 2000)
    measured = []
    monkeypatch.setattr(resources.Sampler, "_measure_world", lambda self, srv: measured.append(srv.name) or 1.5)
    sampler = resources.Sampler()
    row = metrics.row(sampler, [s])
    assert measured == [] and row["servers"][s.name]["cpu"] == 0.0         # the history row has no world size, so none was measured
    assert sampler.server(s).world_mb == 1.5 and measured == [s.name]
    assert not sampler.server(s, world=False).world_mb and measured == [s.name]      # asked not to: no walk, no size


# ===================================================================== panes redraw only what changed
def run_dash(make_server_names, body):
    async def go():
        app = tui.Dashboard(target=make_server_names[0].name)
        async with app.run_test(size=(150, 60)) as pilot:
            await ready(app, pilot)
            await body(app, pilot)
    asyncio.run(go())


def test_the_overview_reads_the_event_log_only_when_it_changed(make_server, monkeypatch):
    s = make_server("pytest-a")
    events.add("pytest-a", "info", "first")

    async def body(app, pilot):
        app.action_tab("overview")
        await pilot.pause(0.4)
        pane = app.pane("overview")
        reads = []
        real = events.recent
        monkeypatch.setattr(events, "recent", lambda *a, **k: reads.append(1) or real(*a, **k))
        pane._events_sig = None
        for _ in range(5):
            pane.refresh_events(s)
        assert len(reads) == 1                                              # four looks at an unchanged file cost nothing
        events.add("pytest-a", "info", "second")
        pane.refresh_events(s)
        assert len(reads) == 2
        pane.refresh_events(s)
        assert len(reads) == 2
    run_dash([s], body)


def test_the_fleet_and_resources_tables_are_rewritten_only_when_a_row_changed(make_server, monkeypatch):
    a, b = make_server("pytest-a"), make_server("pytest-b", port=25570)

    async def body(app, pilot):
        app.action_tab("overview")
        await pilot.pause(0.5)
        snap = app.snapshot
        for tab, table_id, update in (("overview", "#ov-fleet", lambda: app.pane("overview").refresh_fleet(snap)),
                                      ("resources", "#res-servers", lambda: app.pane("resources").update_stats(snap))):
            app.action_tab(tab)
            await pilot.pause(0.4)
            table = app.pane(tab).query_one(table_id)
            clears = []
            real_clear = type(table).clear
            monkeypatch.setattr(type(table), "clear", lambda self, *a, **k: clears.append(1) or real_clear(self, *a, **k))
            update()                                                        # may or may not redraw the first time
            before = len(clears)
            for _ in range(4):
                update()
            assert len(clears) == before, tab                               # identical rows: no rewrite, so no flicker or cursor jump
            assert table.row_count == 2
            monkeypatch.undo()
    run_dash([a, b], body)


def test_the_graphs_of_one_refresh_share_one_read_of_the_history(make_server, monkeypatch):
    s = make_server("pytest-a")
    now = time.time()
    write_rows(rows_every(30, 500, now))

    async def body(app, pilot):
        app.action_tab("resources")
        await pilot.pause(0.4)
        pane = app.pane("resources")
        pane.range = "1h"
        pane._hist = None
        reads = []
        real = metrics.recent
        monkeypatch.setattr(metrics, "recent", lambda *a, **k: reads.append(1) or real(*a, **k))
        snap = app.snapshot
        values = [pane.history(snap, "sys", key) for key in ("cpu", "ram", "net")] + \
                 [pane.history(snap, "server", key, "pytest-a") for key in ("cpu", "ram", "mspt")]
        assert len(reads) == 1 and all(isinstance(v, list) for v in values)       # six graphs, one read
        pane.history(snap, "sys", "cpu")
        assert len(reads) == 1                                                    # and none for the next 15 seconds
        later = time.monotonic() + 16
        monkeypatch.setattr("mcctl.tui.panes.time.monotonic", lambda: later)
        pane.history(snap, "sys", "cpu")
        assert len(reads) == 2                                                    # a fresh read once the 15 seconds are up
    run_dash([s], body)


def test_a_full_refresh_loop_stays_correct_with_all_the_caching(make_server):
    """The same screens, driven for a few ticks with a crashed server, a big metrics file and a changing event log."""
    a = make_server("pytest-a")
    c = crashed(make_server)
    write_rows(rows_every(30, 3000, time.time()))

    async def body(app, pilot):
        for tab in ("overview", "resources"):
            app.action_tab(tab)
            await pilot.pause(0.3)
            for n in range(4):
                before = app.snapshot
                app.refresh_stats()
                for _ in range(300):
                    await asyncio.sleep(0.02)
                    if app.snapshot is not before:
                        break
                events.add("pytest-a", "info", f"tick {tab} {n}")
        snap = app.snapshot
        assert snap.servers["pytest-crash"].state == "crashed" and "OutOfMemoryError" in snap.crash["pytest-crash"]
        assert app.is_running
    run_dash([a, c], body)
