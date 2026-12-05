#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# build_abc.sh  -  Build a PORTABLE Berkeley ABC binary for the submission.
#
# ABC is open source (https://github.com/berkeley-abc/abc).  We build it
# STATICALLY (LDFLAGS=-static): the result has NO libc/libstdc++ dependency
# ("ldd -> not a dynamic executable"), so it runs on the RHEL8 eval machine
# (and any Linux kernel >= 3.2) regardless of that box's glibc version.  This
# means it can be built on ANY Linux dev box (e.g. WSL Ubuntu) -- you do NOT
# need access to the evaluation machine to produce a working binary.
#
# The engine auto-detects the binary at  cada1043/bin/abc  (see
# cada1043/src/abc_io.py::_abc_path) or via the  CADA_ABC  env var.  With no
# binary present the engine stays fully offline on the pure-Python path
# (per-signal proofs still use bundled python-sat; only the fast whole-design
# cec / optimization ranking need abc).
#
# Usage:   bash scripts/build_abc.sh
# ---------------------------------------------------------------------------
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="$HERE/../cada1043/bin"
BUILD="${ABC_BUILD_DIR:-$HOME/abc-build}"

if [ ! -d "$BUILD/.git" ] && [ ! -f "$BUILD/Makefile" ]; then
  git clone --depth 1 https://github.com/berkeley-abc/abc.git "$BUILD"
fi

cd "$BUILD"
make clean >/dev/null 2>&1 || true
# ABC_USE_NO_READLINE drops readline; LDFLAGS=-static makes the binary portable.
make -j"$(nproc)" ABC_USE_NO_READLINE=1 LDFLAGS="-static" abc

# verify it is actually static (no glibc dependency) before shipping it
if ldd abc 2>&1 | grep -qv "not a dynamic executable"; then
  echo "WARNING: abc is NOT statically linked -- it may fail on the eval glibc."
fi
strip abc || true                       # ~161M -> ~23M, still works & static

mkdir -p "$DEST"
cp -f abc "$DEST/abc"
chmod +x "$DEST/abc"

echo
echo "Installed $DEST/abc"
file "$DEST/abc" | sed 's/^/  /'
"$DEST/abc" -q "version"
echo "ABC ready. The engine uses it automatically (abc_io._abc_path)."