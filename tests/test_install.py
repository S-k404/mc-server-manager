"""install.sh picks a Python only if it is new enough, links `mc` where it is told and checks that what it built works.
It runs for real against stub programs."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="install.sh targets POSIX sh/symlinks; Windows uses install.ps1")

SCRIPT = Path(__file__).resolve().parent.parent / "install.sh"
TOOLS = ("sh", "dirname", "ln", "mkdir", "echo", "mktemp", "tail", "rm", "sed", "cat")      # what the script needs from the system; nothing else is on PATH


@pytest.fixture
def box(tmp_path):
    """A folder holding a copy of install.sh and a fake `mc`, a PATH with only stubs and the few tools it needs, and a log of uv's arguments."""
    repo, stubs = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    stubs.mkdir()
    shutil.copy(SCRIPT, repo / "install.sh")
    (repo / "mc").write_text("#!/bin/sh\n")
    for tool in TOOLS:
        if found := shutil.which(tool):
            (stubs / tool).symlink_to(found)

    def python(name, new_enough):
        stub = stubs / name                                   # answers `-c 'sys.exit(sys.version_info < (3, 12))'` like the real thing
        stub.write_text(f"#!/bin/sh\nexit {0 if new_enough else 1}\n")
        stub.chmod(0o755)
        return stub

    uv = stubs / "uv"
    uv.write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path}/uv-args"\nexit $([ "$1" = tool ] && cat "{tmp_path}/lint-rc" 2>/dev/null || echo 0)\n')
    uv.chmod(0o755)

    def venv(tool, rc=0, says="fine"):
        """A stand-in for .venv/bin/<tool>: records how it was called, prints `says` and exits with `rc`."""
        (repo / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
        stub = repo / ".venv" / "bin" / tool
        stub.write_text(f'#!/bin/sh\necho "{tool} $@" >> "{tmp_path}/venv-calls"\necho "{says}"\nexit {rc}\n')
        stub.chmod(0o755)

    def run(*flags, smoke=False):
        """Runs the script. The quick checks are off unless `smoke` (the first tests are about the Python choice and the link)."""
        env = {"PATH": str(stubs), "HOME": str(tmp_path / "home"), "MC_BIN_DIR": str(tmp_path / "links"), "TMPDIR": str(tmp_path)}
        if not smoke:
            env["MC_SKIP_SMOKE"] = "1"
        done = subprocess.run(["sh", str(repo / "install.sh"), *flags], capture_output=True, text=True, env=env)
        args = (tmp_path / "uv-args").read_text().strip() if (tmp_path / "uv-args").exists() else None
        return done, args

    def calls():
        f = tmp_path / "venv-calls"
        return f.read_text().splitlines() if f.exists() else []

    return type("Box", (), {"python": staticmethod(python), "run": staticmethod(run), "venv": staticmethod(venv), "calls": staticmethod(calls),
                            "stubs": stubs, "links": tmp_path / "links", "repo": repo, "tmp": tmp_path})


def test_the_newest_python_that_is_new_enough_is_used(box):
    box.python("python3.14", True)
    box.python("python3.13", True)
    box.python("python3", True)
    done, args = box.run()
    assert done.returncode == 0, done.stderr
    assert args == f"sync --python {box.stubs / 'python3.14'}"


def test_a_python_that_is_too_old_is_skipped(box):
    box.python("python3.14", False)          # (a stub that says "older than 3.12")
    box.python("python3.12", True)
    box.python("python3", False)
    assert box.run()[1] == f"sync --python {box.stubs / 'python3.12'}"


def test_with_only_an_old_python_uv_is_left_to_fetch_one(box):
    box.python("python3", False)             # macOS's own 3.9: pinning it would make `uv sync` fail
    done, args = box.run()
    assert done.returncode == 0, done.stderr
    assert args == "sync"


def test_with_no_python_at_all_uv_is_left_to_fetch_one(box):
    assert box.run()[1] == "sync"


def test_mc_is_linked_where_it_is_told_and_tmux_is_warned_about(box):
    done, _ = box.run()
    link = box.links / "mc"
    assert link.is_symlink() and os.readlink(link) == str(box.repo / "mc")
    assert "tmux is required" in done.stderr                 # no tmux among the stubs
    assert f"mc installed in {box.links}" in done.stdout


# ===================================================================== the quick checks after the install
@pytest.fixture
def built(box):
    """A box where uv "built" a venv whose python and pytest work, and the repo has its core test file."""
    (box.repo / "tests").mkdir()
    (box.repo / "tests" / "test_core.py").write_text("")
    box.venv("python")
    box.venv("pytest")
    return box


def test_a_working_install_runs_both_quick_checks_and_then_links_mc(built):
    done, _ = built.run(smoke=True)
    assert done.returncode == 0, done.stderr
    assert built.calls() == ["python -m mcctl --help", "pytest -q -x -p no:cacheprovider tests/test_core.py"]
    assert "ok: mc starts" in done.stdout and "ok: core tests pass" in done.stdout
    assert (built.links / "mc").is_symlink()


def test_mc_not_starting_fails_the_script_says_why_and_links_nothing(built):
    built.venv("python", rc=1, says="ModuleNotFoundError: No module named 'typer'")
    done, _ = built.run(smoke=True)
    assert done.returncode == 1
    assert "FAILED: mc starts" in done.stderr and "No module named 'typer'" in done.stderr
    assert "python -m mcctl --help" in done.stderr                         # how to see it again
    assert built.calls() == ["python -m mcctl --help"]                     # it stopped there: the tests did not run
    assert not (built.links / "mc").exists() and "mc installed" not in done.stdout


def test_a_failing_core_test_fails_the_script_and_links_nothing(built):
    built.venv("pytest", rc=1, says="FAILED tests/test_core.py::test_something - assert 1 == 2")
    done, _ = built.run(smoke=True)
    assert done.returncode == 1
    assert "FAILED: core tests pass" in done.stderr and "test_something" in done.stderr
    assert not (built.links / "mc").exists() and "mc installed" not in done.stdout


def test_only_the_end_of_a_long_failure_is_shown_but_all_of_it_is_kept(built):
    built.venv("pytest", rc=1, says="\n".join(f"line {i}" for i in range(100)))
    done, _ = built.run(smoke=True)
    assert "line 99" in done.stderr and "line 10\n" not in done.stderr
    kept = [p for p in built.tmp.iterdir() if p.name.startswith("mc-install.")]
    assert len(kept) == 1 and "line 0" in kept[0].read_text()


def test_the_quick_checks_can_be_skipped(built):
    built.venv("python", rc=1)
    done, _ = built.run()                                                  # (the fixture's default is "skip")
    assert done.returncode == 0 and built.calls() == []


def test_without_pytest_the_install_still_works_but_says_the_tests_did_not_run(built):
    (built.repo / ".venv" / "bin" / "pytest").unlink()
    done, _ = built.run(smoke=True)
    assert done.returncode == 0 and "core tests were not run" in done.stderr
    assert built.calls() == ["python -m mcctl --help"]


def test_lint_runs_ruff_through_uv(built):
    done, args = built.run("--lint", smoke=True)
    assert done.returncode == 0 and args.splitlines()[-1] == "tool run ruff check --isolated --select F,E9 mcctl tests"
    assert "ok: ruff finds no unused or undefined names" in done.stdout


def test_a_lint_finding_fails_the_script_and_links_nothing(built):
    (built.tmp / "lint-rc").write_text("1")
    done, _ = built.run("--lint", smoke=True)
    assert done.returncode == 1 and "FAILED: ruff finds no unused or undefined names" in done.stderr
    assert not (built.links / "mc").exists()


def test_without_the_lint_flag_ruff_is_not_run(built):
    _, args = built.run(smoke=True)
    assert "ruff" not in args


def test_full_tests_runs_the_whole_suite_and_a_failure_fails_the_script(built):
    done, _ = built.run("--full-tests", smoke=True)
    assert done.returncode == 0 and built.calls()[-1] == "pytest -q -p no:cacheprovider"
    built.venv("pytest", rc=1, says="1 failed, 900 passed")
    done, _ = built.run("--full-tests", smoke=True)
    assert done.returncode == 1 and "1 failed, 900 passed" in done.stderr


def test_help_and_unknown_options(box):
    done, _ = box.run("--help")
    assert done.returncode == 0 and "--full-tests" in done.stdout and "MC_SKIP_SMOKE" in done.stdout and "set -e" not in done.stdout
    assert box.calls() == [] and not box.links.exists()                    # --help installs nothing
    done, args = box.run("--bogus")
    assert done.returncode == 2 and "unknown option --bogus" in done.stderr and args is None
