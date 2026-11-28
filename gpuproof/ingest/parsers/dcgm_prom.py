"""DCGM exporter metrics (Prometheus text format), scraped repeatedly into one file.

Each scrape starts with a '# TIME <iso>' line (scripts/collect_dcgm.sh writes it),
or each sample line carries a Prometheus millisecond timestamp.
"""
from __future__ import annotations

import re

from ..model import XID_TEXT, Event, ParseResult, Sample
from ..registry import register
from .common import parse_time

FIELDS = {
    "DCGM_FI_DEV_GPU_TEMP": "temp_c",
    "DCGM_FI_DEV_POWER_USAGE": "power_w",
    "DCGM_FI_DEV_GPU_UTIL": "util_pct",
    "DCGM_FI_DEV_ECC_SBE_VOL_TOTAL": "ecc_corr_total",
    "DCGM_FI_DEV_ECC_DBE_VOL_TOTAL": "ecc_uncorr_total",
    "DCGM_FI_DEV_PCIE_REPLAY_COUNTER": "pcie_replay_total",
    "DCGM_FI_DEV_CORRECTABLE_REMAPPED_ROWS": "remapped_rows_total",
    "DCGM_FI_DEV_UNCORRECTABLE_REMAPPED_ROWS": "remapped_rows_total",
}
LINE = re.compile(r'^(DCGM_FI_[A-Z0-9_]+)\{([^}]*)\}\s+([-\d.eE+]+)(?:\s+(\d+))?\s*$')
LABEL = re.compile(r'(\w+)="([^"]*)"')
# Clock event reason bits (NVML): 0x4 sw power cap, 0x20 sw thermal, 0x40 hw thermal.
THERMAL_BITS, POWER_BITS = 0x20 | 0x40, 0x4


@register
class DcgmPrometheus:
    name = "dcgm-exporter"
    description = "DCGM exporter /metrics scrapes (Prometheus text), with '# TIME' markers or timestamps"

    def sniff(self, head: str) -> float:
        return 0.95 if "DCGM_FI_DEV_" in head else 0.0

    def parse(self, text: str) -> ParseResult:
        res = ParseResult(self.name)
        now = None
        acc: dict[tuple, Sample] = {}
        last_xid: dict[str, float] = {}
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("# TIME"):
                now = parse_time(line[6:].strip())
                continue
            m = LINE.match(line)
            if not m:
                continue
            field, labels, value, ts = m.groups()
            lab = dict(LABEL.findall(labels))
            t = parse_time(ts) if ts else now
            if t is None:
                continue
            gpu = lab.get("UUID") or lab.get("gpu") or "0"
            if lab.get("modelName"):
                res.names[gpu] = lab["modelName"]
            v = float(value)
            s = acc.setdefault((gpu, t), Sample(gpu, t, {}))
            if field in FIELDS:
                k = FIELDS[field]
                s.metrics[k] = s.metrics.get(k, 0.0) + v if k == "remapped_rows_total" else v
            elif field in ("DCGM_FI_DEV_CLOCK_THROTTLE_REASONS", "DCGM_FI_DEV_CLOCKS_EVENT_REASONS"):
                bits = int(v)
                s.metrics["thr_thermal"] = 1.0 if bits & THERMAL_BITS else 0.0
                s.metrics["thr_power"] = 1.0 if bits & POWER_BITS else 0.0
            elif field == "DCGM_FI_DEV_XID_ERRORS" and v > 0 and last_xid.get(gpu) != v:
                xid = int(v)
                res.events.append(Event(gpu, t, xid, f"Xid {xid}: {XID_TEXT.get(xid, 'GPU error')}"))
                last_xid[gpu] = v
        res.samples = sorted(acc.values(), key=lambda s: s.t)
        return res
