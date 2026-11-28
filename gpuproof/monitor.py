"""Continuous monitoring: cheap code rules on every batch and on a 1-minute clock; the AI only on new or worse alerts.

Batch rules (run when signed data arrives): over the SLA temperature limit, new ECC errors, critical Xid errors,
sustained throttling. Clock rules (run every minute): an agent that went quiet, an access agent offline during a
rental. Each rule firing opens or updates one alert per (GPU, rule); it resolves itself when the rule stops firing.
"""
from __future__ import annotations

import json

from .ingest.model import XID_TEXT

SEV_RANK = {"info": 0, "warn": 1, "serious": 2, "critical": 3}
CRITICAL_XID = {48, 63, 64, 74, 79, 92, 94, 95}
BATCH_RULES = ("over_temp", "near_temp", "ecc_corrected", "ecc_uncorrected", "xid", "throttle_thermal")
CLOCK_RULES = ("silent", "access_offline")


def _f(title, sev, detail, evidence, sla_breach=False):
    return {"title": title, "severity": sev, "detail": detail, "evidence": evidence, "sla_breach": sla_breach}


def batch_findings(samples: list, events: list, max_temp_c: float, prev_counters: dict) -> dict[str, dict]:
    """samples: [(t_iso, metrics)], events: [(t_iso, xid, msg)] from the newest batch. Returns {rule: finding}."""
    out: dict[str, dict] = {}
    if samples:
        temps = [(t, m["temp_c"]) for t, m in samples if "temp_c" in m]
        if temps:
            t_hot, hot = max(temps, key=lambda x: x[1])
            if hot > max_temp_c:
                n = sum(1 for _, v in temps if v > max_temp_c)
                out["over_temp"] = _f(f"Temperature {hot:.0f} C, over the SLA limit of {max_temp_c:.0f} C", "serious",
                                      f"{n} of {len(temps)} readings in the latest batch were over the limit.",
                                      {"peak_c": hot, "at": t_hot, "limit_c": max_temp_c, "readings_over": n}, sla_breach=True)
            elif hot > max_temp_c - 5:
                out["near_temp"] = _f(f"Temperature {hot:.0f} C, close to the SLA limit of {max_temp_c:.0f} C", "warn",
                                      "Within 5 C of the limit.", {"peak_c": hot, "at": t_hot, "limit_c": max_temp_c})
        for key, rule, sev, word in (("ecc_corr_total", "ecc_corrected", "warn", "corrected"),
                                     ("ecc_uncorr_total", "ecc_uncorrected", "critical", "uncorrected")):
            vals = [m[key] for _, m in samples if key in m]
            if not vals:
                continue
            start = prev_counters.get(key, vals[0])
            delta = vals[-1] - start
            if delta > 0:
                out[rule] = _f(f"{delta:.0f} new {word} memory (ECC) error{'s' if delta != 1 else ''}", sev,
                               "Corrected errors are fixed by the GPU but a rising count often comes before failure." if word == "corrected"
                               else "Uncorrected errors can corrupt a renter's results and usually mean the card needs service.",
                               {"from": start, "to": vals[-1], "new": delta})
        thr = [m["thr_thermal"] for _, m in samples if "thr_thermal" in m]
        if thr and sum(thr) / len(thr) > 0.2:
            out["throttle_thermal"] = _f("GPU is slowing itself down because it is too hot", "warn",
                                         f"Thermal slowdown was active in {100 * sum(thr) / len(thr):.0f}% of readings.",
                                         {"share_pct": round(100 * sum(thr) / len(thr))})
    crit = [(t, x, msg) for t, x, msg in events if x in CRITICAL_XID]
    if crit:
        t, x, msg = crit[-1]
        out["xid"] = _f(f"Xid {x}: {XID_TEXT.get(x, 'GPU error')}", "critical",
                        f"{len(crit)} serious GPU error event(s) in the latest batch.", {"xid": x, "at": t, "message": msg[:160], "count": len(crit)},
                        sla_breach=x in (48, 79, 95))
    return out


def clock_findings(now: float, last_data: float | None, last_serve: float | None, rented: bool, listed: bool,
                   serve_ever: bool) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if (rented or listed) and last_data:
        quiet = now - last_data
        if quiet > 3600 and rented:
            out["silent"] = _f(f"No data from the machine for {int(quiet // 60)} minutes during a rental", "serious",
                               "Counts as downtime under the SLA until data arrives again.", {"quiet_min": int(quiet // 60)}, sla_breach=True)
        elif quiet > 900:
            out["silent"] = _f(f"No data from the machine for {int(quiet // 60)} minutes", "warn",
                               "The agent may be stopped, or the machine is off or offline.", {"quiet_min": int(quiet // 60)})
    if rented and serve_ever and last_serve and now - last_serve > 300:
        out["access_offline"] = _f("Access agent offline during a rental", "serious",
                                   "The renter's SSH access cannot be changed or removed on time while the access agent is offline.",
                                   {"quiet_min": int((now - last_serve) // 60)})
    return out


SYSTEM = """You explain one GPU alert to the person who owns or rents the GPU. Plain words, no filler.
You get the alert (with measured numbers), the SLA terms, and recent context. The numbers are facts; do not change them.
Return JSON only: {"explanation":"2 sentences: what happened and why it matters",
"sla_impact":"1 sentence about the SLA (credit or breach), or 'No SLA impact.'",
"action":"1-2 concrete next steps", "audience_owner":"one line for the owner", "audience_renter":"one line for the renter"}"""


def explain(client, alert: dict, terms: dict | None, context: dict) -> dict:
    from .llm import parse_json
    user = json.dumps({"alert": {k: alert[k] for k in ("title", "severity", "detail", "evidence", "rule")},
                       "sla_terms": terms, "context": context})[:8000]
    r = client.chat("alert", SYSTEM, user, 500)
    d = parse_json(r.text)
    return {k: str(d.get(k, ""))[:400] for k in ("explanation", "sla_impact", "action", "audience_owner", "audience_renter")}
