#!/usr/bin/env bash
# One-command development environment for Aether (Linux/macOS).
#
#   ./scripts/dev.sh              API + simulator, no broker needed
#   ./scripts/dev.sh --no-sim     API only
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$ROOT/.venv/bin/python"
PORT="${PORT:-8000}"
RUN_SIM=1

for arg in "$@"; do
  case "$arg" in
    --no-sim) RUN_SIM=0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ ! -x "$PYTHON" ]; then
  echo "Creating virtualenv..."
  python3 -m venv "$ROOT/.venv"
  "$PYTHON" -m pip install --upgrade pip --quiet
  "$PYTHON" -m pip install -r "$ROOT/requirements-dev.txt"
fi

export PYTHONPATH="$ROOT/backend"
cd "$ROOT"

echo "Seeding rules and demo history..."
"$PYTHON" -m aether.cli seed --history-minutes 60

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

"$PYTHON" -m aether.cli serve --port "$PORT" &
pids+=($!)

if [ "$RUN_SIM" -eq 1 ]; then
  sleep 2
  "$PYTHON" -m aether.cli simulate --http --api-url "http://127.0.0.1:$PORT" --interval 2 &
  pids+=($!)
fi

echo
echo "Dashboard : http://127.0.0.1:$PORT/"
echo "API docs  : http://127.0.0.1:$PORT/docs"
echo "Ctrl-C to stop."
wait
