"""sFlow GPU counters from host-sflow's NVML module.

Two inputs:
  1. `sflowtool` text output (startDatagram / startSample blocks with nvml_* lines).
  2. Snapshots polled from sFlow-RT's REST API by scripts/pull_sflow_rt.py, one JSON
     object per line: {"time": "...", "metrics": [<sFlow-RT /metric/ALL/ALL/json rows>]}.
     This is the same sFlow-RT collector a FlowMind deployment already runs.

Limits, stated honestly:
- sFlow NVML counters are per host, summed over all GPUs in it, not per card.
- ECC errors come as one total; we store it as corrected and mark uncorrected not measured.
- Counter names follow host-sflow's NVML structure. Check them against your own output;
  the alias table below accepts both sflowtool and sFlow-RT spellings.
"""
from __future__ import annotations

import json
import re

from ..model import ParseResult, Sample
from ..registry import register
from .common import parse_time

# direct gauges
GAUGES = {
    "nvml_temperature_C": "temp_c", "nvml_temperature": "temp_c",
    "nvml_gpu_utilization": "util_pct",          # sFlow-RT computed %
    "nvml_power": "power_w",                     # sFlow-RT computed W
    "nvml_ecc_errors": "ecc_corr_total",
}
# raw counters we turn into rates
GPU_MS, ENERGY_MJ, DEVICES = "nvml_gpu_mS", "nvml_energy_mJ", "nvml_device_count"


def _derive(samples: list[Sample], raw: dict[int, dict]) -> None:
    """Turn cumulative gpu time / energy into utilization % and watts between samples."""
    prev = {}
    for i, s in enumerate(samples):
        r = raw.get(i, {})
        p = prev.get(s.gpu)
        if p and "util_pct" not in s.metrics and GPU_MS in r and GPU_MS in p[1]:
            dt_ms = (s.t - p[0]).total_seconds() * 1000
            n = max(r.get(DEVICES, 1), 1)
            if dt_ms > 0:
                s.metrics["util_pct"] = round(min(100.0, 100 * (r[GPU_MS] - p[1][GPU_MS]) / (dt_ms * n)), 1)
        if p and "power_w" not in s.metrics and ENERGY_MJ in r and ENERGY_MJ in p[1]:
            dt_s = (s.t - p[0]).total_seconds()
            if dt_s > 0:
                s.metrics["power_w"] = round((r[ENERGY_MJ] - p[1][ENERGY_MJ]) / 1000 / dt_s, 1)
        if r:
            prev[s.gpu] = (s.t, r)


@register
class SFlow:
    name = "sflow"
    description = "host-sflow NVML GPU counters via sflowtool text or sFlow-RT REST snapshots"

    def sniff(self, head: str) -> float:
        if "nvml_" not in head:
            return 0.0
        return 0.95 if ("startDatagram" in head or '"metricName"' in head) else 0.6

    def parse(self, text: str) -> ParseResult:
        res = ParseResult(self.name)
        if '"metricName"' in text[:8192]:
            self._parse_rt(text, res)
        else:
            self._parse_sflowtool(text, res)
        res.warnings.append("sFlow NVML counters are per host (all GPUs summed), not per card.")
        return res

    def _add(self, res, raw_store, agent, t, vals):
        m = {GAUGES[k]: float(v) for k, v in vals.items() if k in GAUGES}
        raw = {k: float(v) for k, v in vals.items() if k in (GPU_MS, ENERGY_MJ, DEVICES)}
        if not m and not raw:
            return
        n = int(vals.get(DEVICES, 1) or 1)
        res.names.setdefault(agent, f"NVIDIA GPU host ({n} device{'s' if n != 1 else ''}, sFlow)")
        raw_store[len(res.samples)] = raw
        res.samples.append(Sample(agent, t, m))

    def _parse_sflowtool(self, text, res):
        raw_store, agent, t, vals = {}, "sflow-agent", None, {}
        for line in text.splitlines():
            parts = line.strip().split(" ", 1)
            if len(parts) != 2:
                if line.strip() == "endSample" and t and vals:
                    self._add(res, raw_store, agent, t, vals)
                    vals = {}
                continue
            k, v = parts
            if k == "unixSecondsUTC":
                t = parse_time(v)
            elif k == "agent":
                agent = v.strip()
            elif k == "startSample":
                vals = {}
            elif k.startswith("nvml_") and re.fullmatch(r"-?[\d.]+", v.strip()):
                vals[k] = float(v)
        if t and vals:
            self._add(res, raw_store, agent, t, vals)
        _derive(res.samples, raw_store)

    def _parse_rt(self, text, res):
        raw_store = {}
        for line in text.splitlines():
            try:
                snap = json.loads(line)
            except ValueError:
                continue
            t = parse_time(snap.get("time"))
            if t is None:
                continue
            by_agent: dict[str, dict] = {}
            for row in snap.get("metrics", []):
                name = str(row.get("metricName", ""))
                if name.startswith("nvml_") and isinstance(row.get("metricValue"), (int, float)):
                    by_agent.setdefault(str(row.get("agent", "sflow-agent")), {})[name] = row["metricValue"]
            for agent, vals in by_agent.items():
                self._add(res, raw_store, agent, t, vals)
        _derive(res.samples, raw_store)
