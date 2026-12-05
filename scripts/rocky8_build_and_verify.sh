#!/usr/bin/env bash
# Build the contest executable in a RHEL8-compatible container and verify it
# in a separate clean Rocky/Alma 8 runtime container.
#
# Usage:
#   scripts/rocky8_build_and_verify.sh [alpha|beta|final]
#
# Requirements on the host:
#   docker or podman, with permission to run containers.
#
# The script intentionally does not require host Python.  It installs build
# tools inside the builder container, writes cada1043/dist/cada1043_<stage>,
# then copies only that executable plus config/testcases into a clean runtime
# container to catch missing Python deps, SSL/cert issues, bundled ABC path
# issues, and stdout protocol regressions.

set -euo pipefail

STAGE="${1:-alpha}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${CADA_ROCKY8_IMAGE:-rockylinux:8}"
ENGINE="${CADA_CONTAINER_ENGINE:-}"
if [[ -z "$ENGINE" ]]; then
    if command -v docker >/dev/null 2>&1; then
        ENGINE=docker
    elif command -v podman >/dev/null 2>&1; then
        ENGINE=podman
    else
        echo "ERROR: neither docker nor podman is installed on PATH" >&2
        exit 2
    fi
fi

BIN="cada1043_${STAGE}"
if [[ ! -x "$ROOT/cada1043/bin/abc" ]]; then
    echo "ERROR: bundled ABC binary is missing at cada1043/bin/abc" >&2
    exit 2
fi

echo "[1/3] Build ${BIN} in ${IMAGE}"
"$ENGINE" run --rm \
    -v "$ROOT":/work \
    -w /work \
    "$IMAGE" \
    bash -lc "
        set -euo pipefail
        dnf -y install python39 python39-pip binutils file findutils >/dev/null
        python3.9 -m pip install --quiet --upgrade pip
        python3.9 -m pip install --quiet 'pyinstaller>=6,<7' PyYAML
        cd cada1043
        rm -rf build dist ${BIN}.spec
        PYTHON=python3.9 CADA_BUILD_INSTALL_DEPS=0 bash ./build.sh ${STAGE}
        file dist/${BIN}
        if ldd dist/${BIN} 2>&1 | grep -q 'GLIBC_2\.3[0-9]'; then
            echo 'ERROR: binary references glibc newer than RHEL8' >&2
            ldd dist/${BIN} >&2 || true
            exit 3
        fi
    "

echo "[2/3] Clean runtime smoke in ${IMAGE}"
"$ENGINE" run --rm \
    -v "$ROOT":/work:ro \
    -w /tmp \
    "$IMAGE" \
    bash -lc "
        set -euo pipefail
        mkdir -p /tmp/cada_eval
        trap 'echo === cada_eval failure dump ===; ls -l /tmp/cada_eval || true; for f in /tmp/cada_eval/*.out /tmp/cada_eval/*.err /tmp/cada_eval/*.csv; do test -f \"\$f\" && { echo === \"\$f\" ===; cat \"\$f\"; }; done' ERR
        cp /work/cada1043/dist/${BIN} /tmp/cada_eval/${BIN}
        chmod +x /tmp/cada_eval/${BIN}
        cat > /tmp/cada_eval/config.yaml <<'YAML'
provider: \"openai\"
openai:
  api_key: \"<YOUR_OPENAI_API_KEY>\"
  model: \"gpt-4o-mini\"
anthropic:
  api_key: \"<YOUR_ANTHROPIC_API_KEY>\"
  model: \"claude-haiku-4-5\"
generation:
  temperature: 0.2
  max_output_tokens: 1024
agent:
  mode: \"router_first\"
YAML
        cat > /tmp/cada_eval/smoke.in <<'EOF'
This is the beginning of a new testcase. The case name is smoke_pkg.
Load /work/testcases/cases/test01/test01.v.
What is the total number of gates in the design?
EOF
        cd /tmp/cada_eval
        ./${BIN} -config config.yaml < smoke.in > smoke.out
        grep -q '#RESPONSE 1' /tmp/cada_eval/smoke.out
        grep -q '#END 3' /tmp/cada_eval/smoke.out
        test -f /tmp/cada_eval/smoke_pkg.log

        cat > /tmp/cada_eval/opt.in <<'EOF'
This is the beginning of a new testcase. The case name is smoke_opt.
Load /work/testcases/cases/test28/test28.v.
Reconstruct the entire netlist using only AND and NOT gates while preserving functional equivalence.
Minimize the maximum logic depth of the design, ensuring the netlist remains AND and NOT only. Make sure nothing changes functionally. The cost function is the maximum logic depth of the final design; smaller is better.
EOF
        CADA_OPT_EVENTS_PATH=/tmp/cada_eval/opt_events.csv \
            ./${BIN} -config config.yaml < opt.in > opt.out
        grep -q '#END 4' /tmp/cada_eval/opt.out
        test -s /tmp/cada_eval/opt_events.csv
    "

echo "[3/3] Fault fallback smoke (dead local API, no external API spend)"
"$ENGINE" run --rm \
    -v "$ROOT":/work:ro \
    -w /tmp \
    "$IMAGE" \
    bash -lc "
        set -euo pipefail
        mkdir -p /tmp/cada_fault
        trap 'echo === cada_fault failure dump ===; ls -l /tmp/cada_fault || true; for f in /tmp/cada_fault/*.out /tmp/cada_fault/*.err; do test -f \"\$f\" && { echo === \"\$f\" ===; cat \"\$f\"; }; done' ERR
        cp /work/cada1043/dist/${BIN} /tmp/cada_fault/${BIN}
        chmod +x /tmp/cada_fault/${BIN}
        cat > /tmp/cada_fault/config.yaml <<'YAML'
provider: \"openai\"
openai:
  api_key: \"dummy-key-for-fault-smoke\"
  model: \"gpt-4o-mini\"
anthropic:
  api_key: \"dummy-key-for-fault-smoke\"
  model: \"claude-haiku-4-5\"
generation:
  temperature: 0.2
  max_output_tokens: 1024
agent:
  mode: \"llm_first\"
YAML
        cat > /tmp/cada_fault/fault.in <<'EOF'
This is the beginning of a new testcase. The case name is smoke_fault.
Load /work/testcases/cases/test01/test01.v.
What is the total number of gates in the design?
EOF
        CADA_API_BASE=http://127.0.0.1:9 \
            bash -lc 'cd /tmp/cada_fault && ./${BIN} -config config.yaml < fault.in > fault.out'
        grep -q '#END 3' /tmp/cada_fault/fault.out
    "

echo "Rocky8 build and clean runtime verification passed for cada1043/dist/${BIN}"
