"""Merge parsed logs into GPU records (the format the health agent reads).

One record per GPU key found. Telemetry from one file and Xid events from another
are joined when they name the same GPU, or when there is only one GPU.
Anything no log measured is listed in not_measured and set to 0, never guessed.
"""
from __future__ import annotations

import hashlib
import statistics
from collections import OrderedDict, defaultdict

from .model import IngestError, ParseResult

DAY_FIELDS_FROM = {
    "temp_avg": "temp_c", "temp_max": "temp_c", "power_avg": "power_w", "util": "util_pct",
    "thr_thermal_min": "thr_thermal", "thr_power_min": "thr_power", "ecc_corr": "ecc_corr_total",
    "ecc_uncorr": "ecc_uncorr_total", "remapped_rows": "remapped_rows_total",
    "pcie_width": "pcie_width", "pcie_replays": "pcie_replay_total",
}


def _interval_min(times) -> float:
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:]) if b > a]
    return statistics.median(gaps) / 60 if gaps else 1.0


def _delta(xs):
    return int(max(xs) - min(xs)) if len(xs) > 1 else 0


def build_records(results: list[ParseResult], *, owner_ref: str, meta: dict) -> list[dict]:
    samples = defaultdict(list)
    events = defaultdict(list)
    names: dict[str, str] = {}
    formats = sorted({r.fmt for r in results})
    for r in results:
        for s in r.samples:
            samples[s.gpu].append(s)
        for e in r.events:
            events[e.gpu].append(e)
        names.update(r.names)
    if not samples:
        raise IngestError("Need at least one telemetry log (nvidia-smi CSV, DCGM, sFlow or JSON lines). "
                          "An Xid log alone has no metrics.")
    # Events from a log that named the GPU differently (e.g. PCI id vs uuid) go to the only GPU.
    if len(samples) == 1:
        only = next(iter(samples))
        for k in list(events):
            if k != only:
                events[only].extend(events.pop(k))

    records = []
    for gpu, ss in samples.items():
        ss.sort(key=lambda s: s.t)
        step = _interval_min([s.t for s in ss])
        by_day: OrderedDict[str, list] = OrderedDict()
        for s in ss:
            by_day.setdefault(s.t.date().isoformat(), []).append(s)
        days_keys = list(by_day)[-7:]
        seen = {k for s in ss for k in s.metrics}
        days = []
        for i, date in enumerate(days_keys, 1):
            rows = by_day[date]
            col = lambda k: [s.metrics[k] for s in rows if k in s.metrics]
            temps, power, util, width = col("temp_c"), col("power_w"), col("util_pct"), col("pcie_width")
            days.append({
                "d": i, "date": date, "samples": len(rows),
                "temp_avg": round(statistics.mean(temps), 1) if temps else 0.0,
                "temp_max": round(max(temps), 1) if temps else 0.0,
                "power_avg": round(statistics.mean(power)) if power else 0,
                "util": round(statistics.mean(util)) if util else 0,
                "thr_thermal_min": round(sum(col("thr_thermal")) * step),
                "thr_power_min": round(sum(col("thr_power")) * step),
                "ecc_corr": _delta(col("ecc_corr_total")),
                "ecc_uncorr": _delta(col("ecc_uncorr_total")),
                "remapped_rows": _delta(col("remapped_rows_total")),
                "pcie_width": int(min(width)) if width else 16,
                "pcie_replays": _delta(col("pcie_replay_total")),
            })
        not_measured = sorted({f for f, m in DAY_FIELDS_FROM.items() if m not in seen})
        day_index = {d: i for i, d in enumerate(days_keys, 1)}
        evs = []
        for e in sorted(events.get(gpu, []), key=lambda e: e.t):
            d = day_index.get(e.t.date().isoformat())
            if d:
                evs.append({"id": f"E{len(evs) + 1}", "day": d, "msg": "NVRM: " + e.msg})
        gid = "real-" + hashlib.sha256((owner_ref + gpu).encode()).hexdigest()[:8]  # raw ids never stored
        power_limits = [s.metrics["power_limit_w"] for s in ss if "power_limit_w" in s.metrics]
        records.append({
            "id": gid, "model": names.get(gpu, "Unknown NVIDIA GPU")[:80],
            "age_months": int(meta["age_months"]), "power_on_hours": int(meta["power_on_hours"]),
            "sla_id": meta["sla_id"], "sla_text": meta["sla_text"], "days": days, "events": evs,
            "listing": {"buy_usd": int(meta["buy_usd"]), "rent_per_hr": float(meta["rent_per_hr"]),
                        "owner": owner_ref, "region": meta["region"]},
            "synthetic": False, "source": "+".join(formats),
            "collected": {"from": ss[0].t.isoformat(), "to": ss[-1].t.isoformat(), "samples": len(ss),
                          "interval_min": round(step, 2),
                          "power_limit_w": max(power_limits) if power_limits else None},
            "not_measured": not_measured,
            "warnings": sorted({w for r in results for w in r.warnings})[:10],
        })
    return records
