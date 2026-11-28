"""nvidia-smi --query-gpu=... --format=csv (scripts/collect_gpu.sh)."""
from __future__ import annotations

import csv
import io
import re

from ..model import ParseResult, Sample
from ..registry import register
from .common import num, parse_time

COLUMNS = {
    "temperature.gpu": "temp_c",
    "power.draw": "power_w",
    "power.limit": "power_limit_w",
    "utilization.gpu": "util_pct",
    "ecc.errors.corrected.volatile.total": "ecc_corr_total",
    "ecc.errors.uncorrected.volatile.total": "ecc_uncorr_total",
    "pcie.link.width.current": "pcie_width",
}
THERMAL = ("clocks_throttle_reasons.hw_thermal_slowdown", "clocks_throttle_reasons.sw_thermal_slowdown",
           "clocks_event_reasons.hw_thermal_slowdown", "clocks_event_reasons.sw_thermal_slowdown")
POWER = ("clocks_throttle_reasons.sw_power_cap", "clocks_event_reasons.sw_power_cap")


def _key(h: str) -> str:
    return re.sub(r"\s*\[.*?\]\s*", "", h).strip().lower()


@register
class NvidiaSmiCsv:
    name = "nvidia-smi-csv"
    description = "nvidia-smi --query-gpu=... --format=csv, one row per GPU per sample"

    def sniff(self, head: str) -> float:
        first = head.splitlines()[0].lower() if head.strip() else ""
        return 0.95 if "timestamp" in first and "temperature.gpu" in first else 0.0

    def parse(self, text: str) -> ParseResult:
        res = ParseResult(self.name)
        rows = csv.reader(io.StringIO(text), skipinitialspace=True)
        header = [_key(h) for h in next(rows)]
        for i, r in enumerate(rows):
            if len(r) != len(header) or r[0].lower().startswith("timestamp"):
                continue
            row = dict(zip(header, r))
            t = parse_time(row.get("timestamp"))
            if t is None:
                res.warnings.append(f"row {i + 2}: bad timestamp")
                continue
            gpu = (row.get("uuid") or row.get("pci.bus_id") or row.get("index") or "0").strip()
            if row.get("name"):
                res.names[gpu] = row["name"].strip()
            m = {}
            for col, metric in COLUMNS.items():
                v = num(row.get(col))
                if v is not None:
                    m[metric] = v
            for cols, metric in ((THERMAL, "thr_thermal"), (POWER, "thr_power")):
                vals = [row[c].strip().lower() for c in cols if c in row]
                if vals:
                    m[metric] = 1.0 if "active" in vals else 0.0
            res.samples.append(Sample(gpu, t, m))
        return res
