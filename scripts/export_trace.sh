#!/usr/bin/env bash
# Bundle the real Ember trace, spend, eval results and report for submission. Mock traces are excluded.
set -euo pipefail
cd "$(dirname "$0")/.."
out="gpuproof_ember_trace_$(date +%Y%m%d_%H%M).tar.gz"
tar -czf "$out" traces/trace.jsonl traces/spend.json eval/results_app.json eval/results_app_before_fix.json eval/verdicts_ember.jsonl.gz eval/results_messy_heldout.json eval/results_messy_first.json eval/results_messy_tuned.json docs/EMBER_REPORT.md
echo "wrote $out"
