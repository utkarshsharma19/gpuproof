"""Owner profit comparison over N months. Plain arithmetic, every input shown on the page.

Options compared (cumulative USD at the end of each month):
  lend         rent income x utilization, minus platform fee, minus electricity
  sell_now     sale price today, flat
  lend_then_sell  lend for N months, then sell at a depreciated price
  idle         keep it switched on and unused: idle electricity only (a loss)

Power comes from the GPU's telemetry (real if the GPU was uploaded with nvidia-smi).
"""
from __future__ import annotations

HOURS_PER_MONTH = 730
IDLE_WATTS = 30
HEALTH_RESALE = {"healthy": 1.0, "watch": 0.9, "risky": 0.7, "failing": 0.3, None: 1.0}


def project(g: dict, rent_per_hr: float, sale_price: float, verdict: str | None, *,
            months: int = 12, utilization: float = 0.6, kwh_price: float = 0.14,
            fee_pct: float = 10.0, monthly_depreciation_pct: float = 1.5) -> dict:
    months = max(1, min(int(months), 36))
    utilization = max(0.0, min(utilization, 1.0))
    watts = max((d["power_avg"] for d in g["days"]), default=0) or 250
    busy_h = HOURS_PER_MONTH * utilization
    income = rent_per_hr * busy_h * (1 - fee_pct / 100)
    power_cost = (watts / 1000 * busy_h + IDLE_WATTS / 1000 * (HOURS_PER_MONTH - busy_h)) * kwh_price
    lend_month = income - power_cost
    if verdict == "failing":
        lend_month = 0.0  # a failing GPU should not be lent out
    resale_factor = HEALTH_RESALE.get(verdict, 1.0)
    series = {"lend": [], "sell_now": [], "lend_then_sell": [], "idle": []}
    for m in range(1, months + 1):
        series["lend"].append(round(lend_month * m, 2))
        series["sell_now"].append(round(sale_price, 2))
        resale = sale_price * resale_factor * (1 - monthly_depreciation_pct / 100) ** m
        series["lend_then_sell"].append(round(lend_month * m + resale, 2))
        series["idle"].append(round(-IDLE_WATTS / 1000 * HOURS_PER_MONTH * kwh_price * m, 2))
    best = max(series, key=lambda k: series[k][-1])
    return {
        "months": months, "series": series, "best": best,
        "per_month": {"income": round(income, 2), "electricity": round(power_cost, 2),
                      "profit": round(lend_month, 2)},
        "inputs": {"rent_per_hr": rent_per_hr, "sale_price": sale_price, "watts_under_load": watts,
                   "power_source": "real telemetry (nvidia-smi)" if g.get("synthetic") is False
                   else "synthetic telemetry", "utilization": utilization, "kwh_price": kwh_price,
                   "fee_pct": fee_pct, "monthly_depreciation_pct": monthly_depreciation_pct,
                   "health_resale_factor": resale_factor, "verdict": verdict},
        "note": "Estimate, not financial advice. Real income depends on demand, uptime and prices.",
    }
