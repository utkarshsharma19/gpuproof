"""Real GPU rental prices from the GetDeploying weekly dataset (CC BY 4.0).

Source: GetDeploying, GPU rental price history, https://getdeploying.com/gpus, CC BY 4.0
(https://creativecommons.org/licenses/by/4.0/). Advertised prices, USD per GPU-hour, weekly medians.
A snapshot ships in gpuproof/seed/market_prices.csv; `gpuproof fetch-prices` refreshes it.
"""
from __future__ import annotations

import csv
import io
import re
import urllib.request
from functools import lru_cache
from pathlib import Path

URL = "https://getdeploying.com/dataset/gpu-prices/weekly.csv"
SEED = Path(__file__).parent / "seed" / "market_prices.csv"
ATTRIBUTION = {"text": "GetDeploying, GPU rental price history, CC BY 4.0", "url": "https://getdeploying.com/gpus",
               "license": "https://creativecommons.org/licenses/by/4.0/",
               "note": "Advertised prices across cloud providers, not checked as rentable. Weekly medians, USD per GPU-hour."}
KEEP = ("ON_DEMAND", "SPOT")
FIELDS = ["gpu_slug", "date", "billing_type", "min_price", "max_price", "median_price", "provider_count", "offering_count"]


def slug_for(model: str) -> str | None:
    """'H100 SXM 80GB' -> 'nvidia-h100', 'RTX 4090 24GB' -> 'nvidia-rtx-4090', 'Tesla T4' -> 'nvidia-t4'."""
    m = model.upper().replace("NVIDIA", "").replace("TESLA", "").strip()
    table = [(r"RTX\s*6000\s*ADA", "nvidia-rtx-6000-ada"), (r"RTX\s*PRO\s*6000", "nvidia-rtx-pro-6000"),
             (r"RTX\s*A6000|\bA6000\b", "nvidia-a6000"), (r"RTX\s*(\d{4})\s*TI", r"nvidia-rtx-\1-ti"), (r"RTX\s*(\d{4})", r"nvidia-rtx-\1"),
             (r"\bGH200\b", "nvidia-gh200"), (r"\bGB200\b", "nvidia-gb200"), (r"\bH200\b", "nvidia-h200"), (r"\bH100\b", "nvidia-h100"),
             (r"\bB200\b", "nvidia-b200"), (r"\bA100\b", "nvidia-a100"), (r"\bA10G\b", "nvidia-a10g"), (r"\bA10\b", "nvidia-a10"),
             (r"\bL40S\b", "nvidia-l40s"), (r"\bL40\b", "nvidia-l40"), (r"\bL4\b", "nvidia-l4"), (r"\bT4\b", "nvidia-t4"),
             (r"\bV100\b", "nvidia-v100")]
    for pat, rep in table:
        mm = re.search(pat, m)
        if mm:
            return mm.expand(rep)
    return None


def fetch(dest: Path = SEED) -> int:
    req = urllib.request.Request(URL, headers={"User-Agent": "gpuproof-prototype"})
    raw = urllib.request.urlopen(req, timeout=60).read(5_000_000).decode()
    rows = [r for r in csv.DictReader(io.StringIO(raw)) if r.get("billing_type") in KEEP]
    if len(rows) < 100:
        raise ValueError(f"dataset looks wrong ({len(rows)} rows); keeping the old snapshot")
    write(rows, dest)
    load.cache_clear()
    return len(rows)


def write(rows, dest: Path = SEED) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})


@lru_cache(maxsize=1)
def load() -> dict[tuple[str, str], list[dict]]:
    out: dict[tuple[str, str], list[dict]] = {}
    if not SEED.exists():
        return out
    for r in csv.DictReader(open(SEED)):
        try:
            row = {"date": r["date"], "median": float(r["median_price"]), "min": float(r["min_price"]),
                   "max": float(r["max_price"]), "providers": int(r["provider_count"] or 0), "offers": int(r["offering_count"] or 0)}
        except ValueError:
            continue
        out.setdefault((r["gpu_slug"], r["billing_type"]), []).append(row)
    for v in out.values():
        v.sort(key=lambda x: x["date"])
    return out


def market(model: str, weeks: int = 26) -> dict | None:
    slug = slug_for(model)
    data = load()
    od = data.get((slug, "ON_DEMAND")) if slug else None
    if not od:
        return None
    spot = data.get((slug, "SPOT")) or []
    last = od[-1]
    prev = next((r for r in reversed(od[:-1]) if r["date"] <= _weeks_back(last["date"], 12)), od[0])
    return {"slug": slug, "as_of": last["date"], "on_demand": last, "spot": spot[-1] if spot else None,
            "change_12w_pct": round((last["median"] / prev["median"] - 1) * 100, 1) if prev["median"] else None,
            "series": od[-weeks:], "spot_series": spot[-weeks:], "source": ATTRIBUTION}


def _weeks_back(date: str, n: int) -> str:
    import datetime as dt
    return (dt.date.fromisoformat(date) - dt.timedelta(weeks=n)).isoformat()
