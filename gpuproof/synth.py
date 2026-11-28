"""Synthetic GPU fleet with injected faults. Seeded and reproducible.

Every record has synthetic: true. The `truth` field is for scoring only and is
never sent to the model (see render_for_model).

Fault rules (the same rubric the agent prompt uses):
  bus      Xid 79 "fallen off the bus" event                         -> failing
  memory   ecc_uncorr > 0 or remapped_rows > 0                        -> risky
           ecc_uncorr total >= 10 or remapped_rows >= 8               -> failing
           ecc_corr > 50 on a day, no uncorrectable                   -> watch
  thermal  temp_max >= 92 or thr_thermal_min >= 60 on a day           -> risky
           temp_max 87..91.9 or thr_thermal_min 10..59                -> watch
  pcie     pcie_width < 16 on a day                                   -> risky
           pcie_replays >= 50 on a day                                -> watch
  power    thr_power_min >= 30 on a day                               -> watch
  wear     power_on_hours >= 20000                                    -> watch
  sla_age  age_months > warranty months                               -> watch
"""
from __future__ import annotations

import json
import random
from pathlib import Path

MODELS = {
    # name: (new buy price USD, rent $/hr when new, typical power W, power cap W)
    "H100 SXM 80GB": (24000, 2.60, 560, 700),
    "A100 SXM 80GB": (11000, 1.40, 330, 400),
    "A100 PCIe 40GB": (7000, 0.95, 210, 250),
    "L40S 48GB": (8000, 0.95, 290, 350),
    "RTX 6000 Ada 48GB": (6800, 0.80, 250, 300),
    "RTX 4090 24GB": (1800, 0.40, 360, 450),
    "A10 24GB": (2400, 0.35, 125, 150),
}

SLAS = {
    "ENT-36": (36, "SLA Enterprise 36: warranty 36 months from first use. Seller keeps the card below 90 C "
                   "and repairs or replaces it if it develops uncorrectable memory errors or drops off the bus "
                   "while in warranty. Uptime target 99.5%."),
    "STD-24": (24, "SLA Standard 24: warranty 24 months from first use. Card is sold as working with no known "
                   "memory or bus faults. Seller keeps operating temperature below 88 C. Uptime target 99%."),
    "BASIC-12": (12, "SLA Basic 12: warranty 12 months from first use. Card is sold as is after the warranty "
                     "ends. No temperature promise. Uptime target 98%."),
}

REGIONS = ["TX", "CA", "WA", "VA", "NY", "IL", "GA", "AZ", "OR", "NC"]

DAY_FIELDS = ["temp_avg", "temp_max", "power_avg", "util", "thr_thermal_min", "thr_power_min",
              "ecc_corr", "ecc_uncorr", "remapped_rows", "pcie_width", "pcie_replays"]

# (fault, verdict) mix. Healthy is about 62% of the fleet.
FAULT_MIX = [
    (("none", "healthy"), 62),
    (("thermal", "watch"), 5), (("thermal", "risky"), 3),
    (("memory", "watch"), 3), (("memory", "risky"), 3), (("memory", "failing"), 2),
    (("bus", "failing"), 3),
    (("pcie", "watch"), 3), (("pcie", "risky"), 2),
    (("power", "watch"), 4),
    (("wear", "watch"), 5),
    (("sla_age", "watch"), 5),
]


def _pick(rng: random.Random, mix):
    total = sum(w for _, w in mix)
    x = rng.uniform(0, total)
    for item, w in mix:
        x -= w
        if x <= 0:
            return item
    return mix[-1][0]


def _healthy_days(rng: random.Random, typ_power: float, cap: float) -> list[dict]:
    base_t = rng.uniform(55, 70)
    days = []
    for d in range(1, 8):
        util = round(rng.uniform(35, 92))
        t_avg = round(base_t + util * 0.08 + rng.uniform(-2, 2), 1)
        days.append({
            "d": d,
            "temp_avg": t_avg,
            "temp_max": round(min(t_avg + rng.uniform(6, 12), 83.0), 1),
            "power_avg": round(min(typ_power * (0.55 + util / 200) + rng.uniform(-15, 15), cap * 0.92)),
            "util": util,
            "thr_thermal_min": rng.choice([0, 0, 0, 0, 1, 2]),
            "thr_power_min": rng.choice([0, 0, 0, 1, 2, 3]),
            "ecc_corr": rng.choice([0, 0, 0, 1, 2, 3, 5]),
            "ecc_uncorr": 0,
            "remapped_rows": 0,
            "pcie_width": 16,
            "pcie_replays": rng.choice([0, 0, 0, 1, 2, 3]),
        })
    return days


def _inject(rng: random.Random, fault: str, verdict: str, g: dict, cap: float) -> None:
    days, events = g["days"], g["events"]
    start = rng.randint(2, 6)  # fault shows up from this day on
    warranty = SLAS[g["sla_id"]][0]

    def ev(day: int, msg: str):
        events.append({"id": f"E{len(events) + 1}", "day": day, "msg": msg})

    if fault == "thermal":
        for d in days[start - 1:]:
            if verdict == "risky":
                d["temp_max"] = round(rng.uniform(93, 99), 1)
                d["temp_avg"] = round(rng.uniform(80, 86), 1)
                d["thr_thermal_min"] = rng.randint(60, 240)
            else:
                d["temp_max"] = round(rng.uniform(87.5, 91.5), 1)
                d["temp_avg"] = round(rng.uniform(74, 79), 1)
                d["thr_thermal_min"] = rng.randint(12, 45)
        if verdict == "risky":
            ev(start, "GPU slowdown: thermal limit reached (HW slowdown active)")
    elif fault == "memory":
        if verdict == "watch":
            for d in days[start - 1:]:
                d["ecc_corr"] = rng.randint(60, 400)
        else:
            rows = 0
            for i, d in enumerate(days[start - 1:]):
                d["ecc_corr"] = rng.randint(30, 300)
                if verdict == "risky":
                    d["ecc_uncorr"] = 1 if i == 0 else 0
                    rows = 1 if i == 0 else min(rows + rng.choice([0, 1]), 3)
                else:
                    d["ecc_uncorr"] = rng.randint(2, 6)
                    rows += rng.randint(2, 5)
                d["remapped_rows"] = rows
            if verdict == "failing":
                total = sum(d["ecc_uncorr"] for d in days)
                if total < 10:
                    days[-1]["ecc_uncorr"] += 10 - total
                if days[-1]["remapped_rows"] < 8:
                    days[-1]["remapped_rows"] = 8 + rng.randint(0, 6)
            ev(start, "NVRM: Xid 48, A double bit ECC error was detected")
            ev(start, "NVRM: Xid 63, Row remapping event recorded")
    elif fault == "bus":
        day = rng.randint(2, 7)
        ev(day, "NVRM: Xid 79, GPU has fallen off the bus")
        days[day - 1]["util"] = rng.randint(0, 15)
    elif fault == "pcie":
        for d in days[start - 1:]:
            if verdict == "risky":
                d["pcie_width"] = rng.choice([8, 8, 4])
                d["pcie_replays"] = rng.randint(20, 300)
            else:
                d["pcie_replays"] = rng.randint(55, 400)
    elif fault == "power":
        for d in days[start - 1:]:
            d["thr_power_min"] = rng.randint(35, 180)
            d["power_avg"] = round(cap * rng.uniform(0.95, 0.99))
    elif fault == "wear":
        # Only a 36-month card can log 20k+ hours inside warranty.
        g["sla_id"], g["sla_text"] = "ENT-36", SLAS["ENT-36"][1]
        g["age_months"] = rng.randint(30, 36)
        g["power_on_hours"] = rng.randint(20500, min(g["age_months"] * 725, 26000))
    elif fault == "sla_age":
        g["age_months"] = warranty + rng.randint(3, 30)
        g["power_on_hours"] = min(g["power_on_hours"], 17000)


def make_gpu(i: int, rng: random.Random, *, model: str | None = None, fault_verdict: tuple | None = None,
             sla_id: str | None = None, gid: str | None = None, owner: str | None = None,
             region: str | None = None) -> dict:
    """One synthetic GPU. Overrides are applied after the random draws, so the default fleet
    for a given seed never changes when overrides are used elsewhere."""
    m0 = rng.choice(list(MODELS))
    s0 = rng.choice(list(SLAS))
    fv0 = _pick(rng, FAULT_MIX)
    model, sla_id = model or m0, sla_id or s0
    fault, verdict = fault_verdict or fv0
    price_new, rent_new, typ_power, cap = MODELS[model]
    warranty, sla_text = SLAS[sla_id]

    age = rng.randint(2, warranty)  # healthy GPUs stay inside warranty
    poh = min(int(age * 730 * rng.uniform(0.3, 0.8)), 17000)
    g = {
        "id": gid or f"gpu-{i:05d}", "model": model, "age_months": age, "power_on_hours": poh,
        "sla_id": sla_id, "sla_text": sla_text,
        "days": _healthy_days(rng, typ_power, cap), "events": [],
        "listing": {}, "synthetic": True,
        "truth": {"fault": fault, "verdict": verdict, "category": None if fault == "none" else fault},
    }
    _inject(rng, fault, verdict, g, cap)

    # Owner's asking price depends only on model and age, never on hidden truth.
    depr = max(0.35, 1 - g["age_months"] * 0.012)
    g["listing"] = {
        "buy_usd": int(round(price_new * depr * rng.uniform(0.92, 1.08), -1)),
        "rent_per_hr": round(rent_new * (0.6 + 0.4 * depr) * rng.uniform(0.9, 1.1), 2),
        "owner": f"owner-{rng.randint(1, 180):03d}",
        "region": rng.choice(REGIONS),
    }
    if owner:
        g["listing"]["owner"] = owner
    if region:
        g["listing"]["region"] = region
    return g


def generate(n: int = 2000, seed: int = 7) -> list[dict]:
    rng = random.Random(seed)
    return [make_gpu(i, rng) for i in range(1, n + 1)]


def write_fleet(path: Path, fleet: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for g in fleet:
            f.write(json.dumps(g) + "\n")


def load_fleet(path: Path) -> list[dict]:
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def render_for_model(g: dict) -> str:
    """Compact text for the model. Never includes `truth`."""
    lines = [
        f"GPU {g['id']} | model {g['model']} | age_months {g['age_months']} | "
        f"power_on_hours {g['power_on_hours']}",
        f"SLA {g['sla_id']}: {g['sla_text']}",
        "Daily telemetry (ref as dN.field):",
        "d | " + " ".join(DAY_FIELDS),
    ]
    for d in g["days"]:
        lines.append(f"d{d['d']} | " + " ".join(str(d[k]) for k in DAY_FIELDS))
    if g.get("not_measured"):
        lines.append("Not measured by this GPU's tool (shown as 0, do not judge them): "
                     + ", ".join(g["not_measured"]))
    lines.append("Events (ref as En):")
    if g["events"]:
        for e in g["events"]:
            lines.append(f"{e['id']} day{e['day']}: {e['msg']}")
    else:
        lines.append("none")
    return "\n".join(lines)
