"""Poll GPU counters from an sFlow-RT collector (e.g. the one in a FlowMind deployment).

    python scripts/pull_sflow_rt.py --url http://localhost:8008 --minutes 60 --every 30 > gpu_sflow.jsonl

Read-only: it only GETs metrics. Upload the output file on the GPUProof "My GPUs" page.
Needs host-sflow (hsflowd) with the NVML module on the GPU host, sending to sFlow-RT.
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone

import httpx

METRICS = "nvml_device_count,nvml_temperature,nvml_gpu_utilization,nvml_power,nvml_ecc_errors"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8008")
    p.add_argument("--agent", default="ALL")
    p.add_argument("--minutes", type=float, default=60)
    p.add_argument("--every", type=float, default=30)
    a = p.parse_args()
    end = time.time() + a.minutes * 60
    with httpx.Client(base_url=a.url.rstrip("/"), timeout=10) as c:
        while time.time() < end:
            try:
                r = c.get(f"/metric/{a.agent}/{METRICS}/json")
                r.raise_for_status()
                print(json.dumps({"time": datetime.now(timezone.utc).isoformat(), "metrics": r.json()}), flush=True)
            except httpx.HTTPError as e:
                print(f"poll failed: {e}", file=sys.stderr)
            time.sleep(a.every)


if __name__ == "__main__":
    main()
