"""Simulated 30-day price history per GPU. SIMULATED, not real market data.

Each series starts near the owner's asking price and drifts toward a
health-adjusted fair price, so risky and failing GPUs trade lower once their
report is out. Deterministic per GPU id.
"""
from __future__ import annotations

import hashlib
import random

DAYS = 30
HEALTH_FACTOR = {"healthy": 1.0, "watch": 0.9, "risky": 0.7, "failing": 0.4, None: 1.0}


def _rng(gpu_id: str, mode: str) -> random.Random:
    return random.Random(int(hashlib.sha256(f"{gpu_id}:{mode}".encode()).hexdigest()[:16], 16))


def price_series(g: dict, verdict: str | None, mode: str = "rent") -> list[float]:
    ask = g["listing"]["rent_per_hr"] if mode == "rent" else g["listing"]["buy_usd"]
    fair = ask * HEALTH_FACTOR.get(verdict, 1.0)
    rng = _rng(g["id"], mode)
    p = ask * rng.uniform(0.95, 1.05)
    out = []
    for day in range(DAYS):
        pull = 0.12 * (fair - p)  # mean reversion toward fair price
        p = max(p + pull + p * rng.gauss(0, 0.018), ask * 0.15)
        out.append(round(p, 2) if mode == "rent" else round(p))
    return out


def stats(series: list[float]) -> dict:
    first, last = series[0], series[-1]
    return {"open": first, "last": last, "high": max(series), "low": min(series),
            "change_pct": round(100 * (last - first) / first, 2) if first else 0.0}
