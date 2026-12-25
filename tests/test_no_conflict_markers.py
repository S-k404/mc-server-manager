"""A merge that was committed with its conflict markers still in the files (it happened once, in the project log) fails here."""
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MARKERS = ("<" * 7 + " ", ">" * 7 + " ")           # built from pieces so this file does not match itself


def tracked_text_files():
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True)
    if out.returncode != 0:                           # not a git checkout (an unpacked archive): scan the usual places
        return [p for pat in ("*.py", "*.md", "*.sh", "*.toml") for p in REPO.rglob(pat) if ".venv" not in p.parts]
    return [REPO / f for f in out.stdout.splitlines() if f.endswith((".py", ".md", ".sh", ".toml", ".json", ".txt", ".yml"))]


def test_no_file_holds_a_merge_conflict_marker():
    bad = []
    for path in tracked_text_files():
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        bad += [f"{path.relative_to(REPO)}:{n}" for n, line in enumerate(lines, 1) if line.startswith(MARKERS)]
    assert bad == [], "unresolved merge conflict markers: " + ", ".join(bad)
