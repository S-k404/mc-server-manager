"""What Windows Task Scheduler runs for the background agent (`mc agent install`).

Task Scheduler starts a program in a system folder with nothing that mc.cmd sets, and mcctl is not installed in .venv (it runs from
its folder). This sets the same MC_HOME and PYTHONPATH as mc.cmd, so the agent and every process it starts (the server runner,
countdowns) find mcctl and your servers, and loops when the agent reloads after mcctl code changes.
"""
import json
import os
import runpy
import sys
from pathlib import Path

home = str(Path(__file__).resolve().parent)
os.environ["MC_HOME"] = home
os.environ["PYTHONPATH"] = home
if home not in sys.path:
    sys.path.insert(0, home)
state_file = Path(home) / ".mc-agent.json"

while True:
    sys.argv[1:] = ["agent", "run"]
    try:
        runpy.run_module("mcctl", run_name="__main__", alter_sys=True)
        break
    except SystemExit as exc:
        try:
            reloaded = exc.code in (0, None) and json.loads(state_file.read_text(encoding="utf-8")).get("reloaded") is True
        except (OSError, ValueError):
            reloaded = False
        if not reloaded:
            raise
        for name in [m for m in list(sys.modules) if m == "mcctl" or m.startswith("mcctl.")]:
            sys.modules.pop(name, None)
