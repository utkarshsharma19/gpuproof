"""SLA between a GPU owner and a renter: draft, sign, check against telemetry.

Who decides a breach: code, from the raw telemetry, every time. The model only
writes a plain-English explanation and must cite values that code re-checks.
Service credits are computed in code.

This is a demo contract. It is not legal advice; real terms need a lawyer.
"""
from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, Field

from .agent import lookup_ref, verify_evidence, warranty_months
from .llm import parse_json


class Terms(BaseModel):
    uptime_pct: float = Field(99.0, ge=90, le=100)
    max_temp_c: float = Field(88, ge=60, le=105)
    max_thermal_throttle_min_per_day: int = Field(30, ge=0, le=1440)
    max_uncorrectable_ecc_per_week: int = Field(0, ge=0, le=1000)
    bus_drops_allowed: int = Field(0, ge=0, le=10)
    min_pcie_width: int = Field(16, ge=1, le=16)
    min_fabric_bandwidth_pct: float = Field(0, ge=0, le=100)  # 0 = not covered; for multi-node rentals
    response_hours: int = Field(24, ge=1, le=168)
    credit_pct_per_breach: float = Field(10, ge=0, le=100)
    max_credit_pct: float = Field(50, ge=0, le=100)
    warranty_months: int = Field(24, ge=0, le=120)
    governing_law: str = Field("State of Texas, USA", max_length=120)
    dispute_resolution: str = Field("Good-faith talks for 14 days, then binding arbitration.", max_length=300)
    data_use: str = Field("Telemetry is shared with the renter and GPUProof only to check health and this SLA. "
                          "It is not sold.", max_length=400)
    liability_cap: str = Field("Owner liability is capped at the rental fees paid.", max_length=300)


def terms_hash(t: Terms) -> str:
    return hashlib.sha256(json.dumps(t.model_dump(), sort_keys=True).encode()).hexdigest()


def draft_terms(g: dict) -> Terms:
    """Auto-draft from the listing's SLA tier, so neither side starts from a blank page."""
    months = warranty_months(g["sla_text"]) or 12
    tier = g.get("sla_id", "")
    t = Terms(warranty_months=months)
    if tier.startswith("ENT"):
        t.uptime_pct, t.max_temp_c, t.credit_pct_per_breach = 99.5, 90, 10
    elif tier.startswith("STD"):
        t.uptime_pct, t.max_temp_c, t.credit_pct_per_breach = 99.0, 88, 10
    else:
        t.uptime_pct, t.max_temp_c, t.credit_pct_per_breach = 98.0, 95, 5
    return t


def check(terms: Terms, g: dict, fabric: dict | None = None) -> dict:
    """Deterministic SLA check. Each finding cites refs that lookup_ref can confirm.
    fabric: {"measured_busbw_gbps", "expected_busbw_gbps"} for GPUs in a multi-node cluster."""
    days, findings = g["days"], []

    def add(term, ok, text, refs, measured=True):
        findings.append({"term": term, "status": "ok" if ok else "breach", "text": text,
                         "evidence": [{"ref": r, "value": lookup_ref(r, g)} for r in refs],
                         "measured": measured})

    hot = [d for d in days if d["temp_max"] > terms.max_temp_c]
    worst = max(days, key=lambda d: d["temp_max"])
    add("max_temp_c", not hot,
        f"Peak temperature {worst['temp_max']} C on day {worst['d']} vs limit {terms.max_temp_c} C"
        + (f"; over the limit on {len(hot)} day(s)." if hot else "."), [f"d{worst['d']}.temp_max"])

    thr = max(days, key=lambda d: d["thr_thermal_min"])
    add("max_thermal_throttle_min_per_day", thr["thr_thermal_min"] <= terms.max_thermal_throttle_min_per_day,
        f"Most heat throttling in a day: {thr['thr_thermal_min']} min (day {thr['d']}) vs limit "
        f"{terms.max_thermal_throttle_min_per_day} min.", [f"d{thr['d']}.thr_thermal_min"])

    unc = sum(d["ecc_uncorr"] for d in days)
    unc_days = [d for d in days if d["ecc_uncorr"]]
    add("max_uncorrectable_ecc_per_week", unc <= terms.max_uncorrectable_ecc_per_week,
        f"{unc} uncorrectable memory errors this week vs limit {terms.max_uncorrectable_ecc_per_week}.",
        [f"d{d['d']}.ecc_uncorr" for d in unc_days[:3]] or ["d7.ecc_uncorr"])

    drops = [e for e in g["events"] if "Xid 79" in e["msg"]]
    add("bus_drops_allowed", len(drops) <= terms.bus_drops_allowed,
        f"{len(drops)} time(s) the GPU fell off the bus vs {terms.bus_drops_allowed} allowed.",
        [e["id"] for e in drops[:3]])

    narrow = [d for d in days if d["pcie_width"] < terms.min_pcie_width]
    add("min_pcie_width", not narrow,
        f"PCIe link ran at x{min(d['pcie_width'] for d in days)} vs required x{terms.min_pcie_width}.",
        [f"d{(narrow or days)[0]['d']}.pcie_width"])

    # Uptime is not in the telemetry. A bus drop is counted as one lost day, as a stated rule.
    lost_days = len({e["day"] for e in drops})
    up = round(100 * (1 - lost_days / len(days)), 2)
    add("uptime_pct", up >= terms.uptime_pct,
        f"Estimated uptime {up}% vs {terms.uptime_pct}% (each bus drop counted as a lost day; "
        "real uptime needs a heartbeat monitor).", [e["id"] for e in drops[:3]], measured=False)

    add("warranty_months", g["age_months"] <= terms.warranty_months,
        f"Card is {g['age_months']} months old; warranty covers {terms.warranty_months} months.",
        ["age_months"])

    if fabric and terms.min_fabric_bandwidth_pct:
        pct = round(100 * fabric["measured_busbw_gbps"] / fabric["expected_busbw_gbps"], 1)
        findings.append({"term": "min_fabric_bandwidth_pct", "status": "ok" if pct >= terms.min_fabric_bandwidth_pct else "breach",
                         "text": f"Fabric all-reduce at {pct}% of expected vs SLA minimum {terms.min_fabric_bandwidth_pct}%.",
                         "evidence": [], "measured": True})

    breaches = [f for f in findings if f["status"] == "breach"]
    credit = min(len(breaches) * terms.credit_pct_per_breach, terms.max_credit_pct)
    return {"findings": findings, "breaches": len(breaches), "credit_pct": credit,
            "status": "in_breach" if breaches else "compliant"}


EXPLAIN_SYSTEM = """You explain a GPU rental SLA check to the owner and the renter in plain words.
You get the SLA terms, the GPU data and the findings that code already computed. Do not change any
finding. Say what is wrong, why it matters, and what each side should do next (owner: fix or replace;
renter: claim the credit or keep going). Cite exact values from the data.
Return JSON only:
{"summary":"two or three plain sentences","actions":{"owner":"one sentence","renter":"one sentence"},
 "evidence":[{"ref":"d6.temp_max","value":93.4}]}"""


def explain(client, terms: Terms, g: dict, result: dict, render) -> dict:
    """One model call. Evidence it cites is re-checked; bad values are dropped."""
    user = (render(g) + "\n\nSLA terms:\n" + json.dumps(terms.model_dump()) +
            "\n\nFindings (computed by code, final):\n" +
            json.dumps([{k: f[k] for k in ("term", "status", "text")} for f in result["findings"]]) +
            f"\nService credit: {result['credit_pct']}%")
    reply = client.chat("sla_explain", EXPLAIN_SYSTEM, user, 700)
    raw = parse_json(reply.text)
    fake = {"verdict": "healthy", "issues": [{"evidence": raw.get("evidence") or []}], "sla": {}}
    verify_evidence(fake, g)
    ev = fake["issues"][0]["evidence"] if fake["issues"] else []
    acts = raw.get("actions") if isinstance(raw.get("actions"), dict) else {}
    return {"summary": str(raw.get("summary", ""))[:700],
            "actions": {"owner": str(acts.get("owner", ""))[:300], "renter": str(acts.get("renter", ""))[:300]},
            "evidence": ev, "evidence_bad": fake["evidence_bad"], "source": "mock" if client.is_mock else getattr(client, "model", "ember")}
