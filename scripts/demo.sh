#!/usr/bin/env bash
# Runs the scripted demonstration once, then opens the dashboard on this machine only.
set -euo pipefail
cd "$(dirname "$0")/.."
HOME_DIR=${1:-demo-home}
if [ ! -f "$HOME_DIR/state.db" ]; then
  echo "Running 14 small projects with real Git merges and real tests. This takes one to two minutes."
  .venv/bin/sharewave demo --out "$HOME_DIR" > "$HOME_DIR.json"
fi
exec .venv/bin/sharewave --home "$HOME_DIR" serve
