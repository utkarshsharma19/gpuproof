#!/usr/bin/env bash
# Live Ember scan of 20 random GPUs, for demos (about 30 s, about $0.01).
cd "$(dirname "$0")/.."
GPUPROOF_LIVE=1 GPUPROOF_AI_MAX_WAIT=90 exec .venv/bin/python -m gpuproof.cli scan --live --sample "${1:-20}" --workers 6
