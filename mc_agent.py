"""What Windows Task Scheduler runs for the background agent (`mc agent install`).

Task Scheduler starts a program in a system folder with nothing that mc.cmd sets, and mcctl is not installed in .venv (it runs from
its folder). This sets the same MC_HOME and PYTHONPATH as mc.cmd, so the agent and every process it starts (the server runner,
countdowns) find mcctl and your servers.
"""
import os
import runpy
import sys
from pathlib import Path

home = str(Path(__file__).resolve().parent)
os.environ["MC_HOME"] = home
os.environ["PYTHONPATH"] = home
sys.argv[1:] = ["agent", "run"]
runpy.run_module("mcctl", run_name="__main__", alter_sys=True)
