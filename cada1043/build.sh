#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# build.sh  -  Package the agent into a single self-contained executable
#              named  cada1043_alpha  (Q5: PyInstaller is acceptable; Q15:
#              bundled third-party binaries such as ABC are allowed).
#
# Produces ./dist/cada1043_alpha .  Copy that next to config.yaml on the TSRI
# machine; it needs no Python installed there.
#
# Rename the suffix per contest stage:  alpha -> beta -> final.
# ---------------------------------------------------------------------------
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGE="${1:-alpha}"
NAME="cada1043_${STAGE}"

cd "$DIR"
PY="${PYTHON:-python3}"

if [[ "${CADA_BUILD_INSTALL_DEPS:-1}" == "1" ]]; then
    "$PY" -m pip install --quiet pyinstaller || true
    # pyslang = industrial Verilog fallback, bundled when available.  Native
    # TSRI runs use the faster contest-specific hand parser by default.
    "$PY" -m pip install --quiet pyslang || echo "WARN: pyslang not installed; binary will use the hand parser"
    # python-sat = bundled SAT solver -> the functional analysis answers become
    # formal SAT proofs instead of high-vector simulation.
    "$PY" -m pip install --quiet python-sat || echo "WARN: python-sat not installed; proofs fall back to simulation"
fi

if ! "$PY" -m PyInstaller --version >/dev/null 2>&1; then
    echo "ERROR: PyInstaller is not installed for $PY" >&2
    exit 2
fi

# collect compiled extensions so the bundled binary can use them
SLANG_OPT=""
if "$PY" -c "import pyslang" 2>/dev/null; then
    SLANG_OPT="--collect-all pyslang"
fi
PYSAT_OPT=""
if "$PY" -c "import pysat" 2>/dev/null; then
    PYSAT_OPT="--collect-all pysat"
fi
ABC_OPT=""
if [[ -x bin/abc ]]; then
    ABC_OPT="--add-binary bin/abc:bin"
fi

"$PY" -m PyInstaller --onefile \
              --name "$NAME" \
              --paths src \
              --hidden-import config \
              --hidden-import llm_client \
              --hidden-import agent \
              --hidden-import router \
              --hidden-import tools \
              --hidden-import netlist \
              --hidden-import verilog_reader \
              --hidden-import verilog_reader_slang \
              --hidden-import verilog_writer \
              --hidden-import analysis \
              --hidden-import funceq \
              --hidden-import transforms \
              --hidden-import optimize \
              $ABC_OPT \
              $SLANG_OPT \
              $PYSAT_OPT \
              src/main.py

echo
echo "Built dist/${NAME}"
echo "Run as:  ./dist/${NAME} -config config.yaml"
