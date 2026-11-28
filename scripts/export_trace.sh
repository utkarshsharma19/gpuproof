#!/usr/bin/env bash
# Bundle the real Ember trace and spend for submission. Mock traces are excluded.
set -euo pipefail
cd "$(dirname "$0")/.."
out="gpuproof_trace_$(date +%Y%m%d_%H%M).tar.gz"
tar -czf "$out" traces/trace.jsonl traces/spend.json
echo "wrote $out"
