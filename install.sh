#!/bin/sh
# (Re)creates the private Python environment for mc and links `mc` onto PATH (macOS or Linux).
# MC_BIN_DIR=<folder> chooses where the `mc` link goes (default: Homebrew's bin on a Mac, otherwise ~/.local/bin).
#
# After the environment is built, two quick checks prove it works: `mc --help` starts, and tests/test_core.py passes.
# If either fails the script says which one, prints the end of its output and exits 1 (nothing is linked onto PATH).
#   ./install.sh --full-tests   also run the whole test suite (a few minutes)
#   ./install.sh --lint         also run ruff (unused names, undefined names, syntax errors) over mcctl/ and tests/
#   MC_SKIP_SMOKE=1 ./install.sh   skip the two quick checks
set -e
cd "$(dirname "$0")"
FULL=""
LINT=""
for arg in "$@"; do
  case "$arg" in
    --full-tests) FULL=1 ;;
    --lint) LINT=1 ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install.sh: unknown option $arg (try --help)" >&2; exit 2 ;;
  esac
done
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
if [ ! -x "$UV" ]; then
  echo "Installing uv..." >&2
  curl -LsSf https://astral.sh/uv/install.sh | sh
  UV="$HOME/.local/bin/uv"
fi
# Use a Python from this machine only if it is 3.12 or newer. An older one (macOS ships 3.9) would make `uv sync` fail,
# so with none that new, uv fetches one itself.
PY=""
for candidate in python3.14 python3.13 python3.12 python3; do
  found="$(command -v "$candidate" 2>/dev/null || true)"
  if [ -n "$found" ] && "$found" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
    PY="$found"
    break
  fi
done
"$UV" sync ${PY:+--python "$PY"}

# check "what it proves" command args...  runs the command quietly; on failure shows the end of its output and stops the install.
check() {
  what="$1"
  shift
  out="$(mktemp "${TMPDIR:-/tmp}/mc-install.XXXXXX")"
  if "$@" >"$out" 2>&1; then
    rm -f "$out"
    echo "ok: $what"
  else
    echo "FAILED: $what" >&2
    tail -n 20 "$out" >&2
    echo "The whole output is in $out. To see it again, run: $*" >&2
    exit 1
  fi
}
if [ -z "${MC_SKIP_SMOKE:-}" ]; then
  check "mc starts (python -m mcctl --help)" .venv/bin/python -m mcctl --help
  if [ -x .venv/bin/pytest ] && [ -f tests/test_core.py ]; then
    check "core tests pass (tests/test_core.py)" .venv/bin/pytest -q -x -p no:cacheprovider tests/test_core.py
  else
    echo "note: pytest or tests/test_core.py is missing, so the core tests were not run." >&2
  fi
fi
if [ -n "$LINT" ]; then
  check "ruff finds no unused or undefined names (mcctl, tests)" "$UV" tool run ruff check --isolated --select F,E9 mcctl tests
fi
if [ -n "$FULL" ]; then
  check "the whole test suite passes" .venv/bin/pytest -q -p no:cacheprovider
fi
BIN="${MC_BIN_DIR:-}"
if [ -z "$BIN" ]; then
  if [ -d /opt/homebrew/bin ]; then BIN=/opt/homebrew/bin; else BIN="$HOME/.local/bin"; fi
fi
mkdir -p "$BIN"
ln -sf "$PWD/mc" "$BIN/mc"
command -v tmux >/dev/null 2>&1 || echo "WARNING: tmux is required to run servers (apt install tmux / brew install tmux)." >&2
echo "mc installed in $BIN. Run: mc"
