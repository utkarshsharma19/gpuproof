#!/usr/bin/env bash
# Collect real GPU telemetry with nvidia-smi, one sample per INTERVAL seconds.
# Works on your own machine or a free Colab/Kaggle GPU. Read-only: it changes nothing.
#
#   bash collect_gpu.sh [minutes=120] [interval_seconds=60] [out=gpu_telemetry.csv]
#
# In Colab: upload this file, then run  !bash collect_gpu.sh 120 30
# Upload the CSV on the GPUProof "My GPUs" page. Only upload data from a GPU you have the right to share.
set -euo pipefail
MINUTES=${1:-120}; INTERVAL=${2:-60}; OUT=${3:-gpu_telemetry.csv}

WANT="timestamp,name,uuid,temperature.gpu,power.draw,power.limit,utilization.gpu,\
clocks_throttle_reasons.hw_thermal_slowdown,clocks_throttle_reasons.sw_thermal_slowdown,\
clocks_throttle_reasons.sw_power_cap,ecc.errors.corrected.volatile.total,\
ecc.errors.uncorrected.volatile.total,pcie.link.width.current,pcie.link.width.max"

# Keep only the fields this driver supports.
FIELDS=""
for f in ${WANT//,/ }; do
  if nvidia-smi --query-gpu="$f" --format=csv,noheader >/dev/null 2>&1; then
    FIELDS="${FIELDS:+$FIELDS,}$f"
  else
    echo "skipping unsupported field: $f" >&2
  fi
done

SAMPLES=$(( MINUTES * 60 / INTERVAL ))
echo "collecting $SAMPLES samples every ${INTERVAL}s into $OUT" >&2
nvidia-smi --query-gpu="$FIELDS" --format=csv > "$OUT"
for ((i = 1; i < SAMPLES; i++)); do
  sleep "$INTERVAL"
  nvidia-smi --query-gpu="$FIELDS" --format=csv,noheader >> "$OUT"
done
echo "done: $OUT" >&2
