#!/usr/bin/env bash
# Start the AMOLED X viewer backend + simulator.
#
# Credentials are sourced at launch from the running cso-operator-app pod and
# stay in this process's environment -- they are never written into this repo.
# Override by exporting X_API_KEY / X_API_SECRET / X_ACCESS_TOKEN /
# X_ACCESS_TOKEN_SECRET yourself before running.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${XVIEWER_PORT:-8091}"

if [[ -z "${X_API_KEY:-}" ]]; then
  echo "sourcing X credentials from the cso-operator-app pod..."
  while IFS='=' read -r k v; do
    [[ -n "$k" ]] && export "$k=$v"
  done < <(kubectl exec deploy/cso-operator-app -- env 2>/dev/null | grep -E '^X_(API|ACCESS)' || true)
fi

if [[ -z "${X_API_KEY:-}" ]]; then
  echo "ERROR: no X credentials found (pod unreachable and none exported)." >&2
  exit 1
fi

cd "$ROOT"
[[ -x .venv/bin/python ]] || { echo "ERROR: .venv missing -- see README.md" >&2; exit 1; }

echo "AMOLED X viewer -> http://127.0.0.1:${PORT}"
exec env XVIEWER_PORT="$PORT" .venv/bin/python backend/app.py
