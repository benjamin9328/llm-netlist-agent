#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# run.sh  -  Convenience runner for ONE testcase, mimicking how the contest
#            harness drives the program (prompt.txt -> stdin).
#
# Usage:
#   ./run.sh <case_dir> [config]
#   e.g.  ./run.sh ../testcases/cases/test32  config.yaml
#
# It runs from inside <case_dir>'s parent so that the relative paths in the
# prompt (e.g. "testcase/test32/test32.v") resolve, then prints stdout and
# leaves <case>.log + <case>_out.v in the working directory.
# ---------------------------------------------------------------------------
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CASE_DIR="$(cd "$1" && pwd)"
CONFIG="${2:-$DIR/config.yaml}"
WORK="$(dirname "$CASE_DIR")"

cd "$WORK"
exec python3 "$DIR/src/main.py" -config "$CONFIG" < "$CASE_DIR/prompt.txt"
