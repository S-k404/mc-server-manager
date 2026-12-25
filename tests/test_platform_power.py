"""`platform.power_notes()`: why this Mac may run a server slower than it could. `pmset` and the battery are faked; nothing is changed."""
import subprocess
from types import SimpleNamespace

import pytest

from mcctl import platform

NORMAL = "System-wide power settings:\nCurrently in use:\n standby 1\n powernap 1\n displaysleep 2\n lowpowermode 0\n womp 1\n"
LOW = NORMAL.replace("lowpowermode 0", "lowpowermode 1")
CALM = ("Note: No thermal warning level has been recorded\nNote: No performance warning level has been recorded\n"
        "Note: No CPU power status has been recorded\n")                            # what an Apple Silicon Mac says when all is well
HOT = "CPU_Scheduler_Limit \t= 100\nCPU_Available_CPUs \t= 8\nCPU_Speed_Limit \t= 70\n"


@pytest.fixture
def mac(monkeypatch):
    """A Mac: `mac.pmset` / `mac.therm` are what the two commands print (or an exception to raise), `mac.battery` what psutil reports."""
    m = SimpleNamespace(pmset=NORMAL, therm=CALM, battery=SimpleNamespace(percent=80, power_plugged=True), calls=[])

    def run(cmd, **kwargs):
        m.calls.append(cmd)
        answer = m.therm if cmd[:3] == ["pmset", "-g", "therm"] else m.pmset
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(stdout=answer, stderr="", returncode=0)
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(platform.subprocess, "run", run)

    def battery():
        if isinstance(m.battery, Exception):
            raise m.battery
        return m.battery
    monkeypatch.setattr(platform.psutil, "sensors_battery", battery)
    return m


def test_a_calm_mac_on_the_charger_says_nothing(mac):
    assert platform.power_notes() == []


def test_low_power_mode_is_named_and_says_where_to_turn_it_off(mac):
    mac.pmset = LOW
    [note] = platform.power_notes()
    assert "Low Power Mode is on" in note and "System Settings" in note


def test_the_high_power_choice_is_not_low_power_mode(mac):
    for value, expected in (("0", 0), ("1", 1), ("2", 0)):                            # powermode: automatic, low, high
        platform._ttl_cache.clear()
        mac.pmset = NORMAL.replace(" lowpowermode 0\n", f" powermode {value}\n")
        assert len(platform.power_notes()) == expected, value


def test_a_cpu_that_macos_slowed_is_reported_with_how_much(mac):
    mac.therm = HOT
    [note] = platform.power_notes()
    assert "70%" in note and "hot" in note
    platform._ttl_cache.clear()
    mac.therm = HOT.replace("= 70", "= 100")
    assert platform.power_notes() == []                                               # full speed is not a problem


def test_being_on_battery_is_reported_only_when_it_is_known(mac):
    mac.battery = SimpleNamespace(percent=50, power_plugged=False)
    [note] = platform.power_notes()
    assert "battery" in note and "plug it in" in note
    for quiet in (None, SimpleNamespace(percent=50, power_plugged=None), SimpleNamespace(percent=50, power_plugged=True)):
        platform._ttl_cache.clear()
        mac.battery = quiet                                                           # a desktop Mac has no battery at all
        assert platform.power_notes() == []


def test_everything_that_is_wrong_is_said_in_order(mac):
    mac.pmset, mac.therm, mac.battery = LOW, HOT, SimpleNamespace(percent=9, power_plugged=False)
    notes = platform.power_notes()
    assert len(notes) == 3 and "Low Power Mode" in notes[0] and "70%" in notes[1] and "battery" in notes[2]
    assert all(n.isascii() and n.endswith(".") for n in notes)


@pytest.mark.parametrize("trouble", [FileNotFoundError("pmset"), PermissionError("no"), subprocess.TimeoutExpired("pmset", 5),
                                     subprocess.SubprocessError("odd")])
def test_a_command_that_is_missing_or_hangs_says_nothing_and_does_not_raise(mac, trouble):
    mac.pmset = mac.therm = trouble
    assert platform.power_notes() == []


def test_a_broken_battery_reading_does_not_hide_the_other_notes(mac):
    mac.pmset, mac.battery = LOW, RuntimeError("no battery service")
    notes = platform.power_notes()
    assert len(notes) == 1 and "Low Power Mode" in notes[0]


@pytest.mark.parametrize("junk", ["", "garbage", "lowpowermode\n", "lowpowermode x\n", "CPU_Speed_Limit = \n", "\x00\xff"])
def test_output_it_cannot_read_says_nothing(mac, junk):
    mac.pmset = mac.therm = junk
    assert platform.power_notes() == []


def test_it_only_reads(mac):
    mac.pmset = LOW
    platform.power_notes()
    assert mac.calls == [["pmset", "-g"], ["pmset", "-g", "therm"]]                  # no `-a`, no `sudo`, nothing that sets


def test_the_answer_is_kept_for_a_while(mac):
    platform.power_notes()
    platform.power_notes()
    assert len(mac.calls) == 2                                                        # two commands, once


def test_other_systems_get_no_notes_and_run_nothing(monkeypatch):
    called = []
    monkeypatch.setattr(platform, "IS_MAC", False)
    monkeypatch.setattr(platform.subprocess, "run", lambda *a, **k: called.append(a))
    monkeypatch.setattr(platform.psutil, "sensors_battery", lambda: SimpleNamespace(power_plugged=False))
    assert platform.power_notes() == [] and called == []
