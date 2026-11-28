"""GPUProof API and web page. Run: uvicorn gpuproof.server:app --reload

Data is loaded once at startup. Restart after a new scan.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .agent import VERDICTS, load_verdicts
from .cli import DATA, FLEET, verdicts_path
from .llm import ROOT, Budget, BudgetExceeded, LLMError, make_client
from .market import price_series, stats
from .rules import (Rule, RulesParseError, effective_policy, explain_conflicts, parse_rules,
                    render_preview)
from .synth import load_fleet

app = FastAPI(title="GPUProof")
BUDGET = Budget()
CLIENT = make_client(BUDGET)
RANK = {v: i for i, v in enumerate(VERDICTS)}
LOCK = threading.Lock()


def _load():
    fleet = load_fleet(FLEET) if FLEET.exists() else []
    real = verdicts_path(False)
    source = "ember" if real.exists() and real.stat().st_size else "mock"
    verdicts = load_verdicts(real if source == "ember" else verdicts_path(True))
    gpus, rows = {}, []
    for g in fleet:
        v = verdicts.get(g["id"])
        rep = v["report"] if v and v.get("status") == "ok" else None
        verdict = rep["verdict"] if rep else None
        g = {k: x for k, x in g.items() if k != "truth"}  # hidden truth never leaves the server
        series = {m: price_series(g, verdict, m) for m in ("rent", "buy")}
        gpus[g["id"]] = {"gpu": g, "report": rep, "series": series}
        so = (rep or {}).get("second_opinion") or {}
        rows.append({
            "id": g["id"], "model": g["model"], "region": g["listing"]["region"],
            "age_months": g["age_months"], "verdict": verdict, "score": rep["score"] if rep else None,
            "fit_for": rep["fit_for"] if rep else [], "second_opinion_disagrees": so.get("agree") is False,
            "rent": stats(series["rent"]), "buy": stats(series["buy"]),
            "spark_rent": series["rent"], "spark_buy": series["buy"],
        })
    return gpus, rows, source


GPUS, ROWS, SOURCE = _load()
ORDERS: dict[str, dict] = {}
RENTALS: dict[str, dict] = {}


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


@app.get("/api/meta")
def meta():
    return {"synthetic": True, "report_source": SOURCE, "gpus": len(ROWS),
            "scanned": sum(r["verdict"] is not None for r in ROWS),
            "models": sorted({r["model"] for r in ROWS}),
            "prices": "simulated 30-day history, not real market data"}


@app.get("/api/spend")
def spend():
    s = BUDGET.state
    return {"spent_usd": round(s["spent_usd"], 4), "limit_usd": BUDGET.limit, "calls": s["calls"],
            "prompt_tokens": s["prompt_tokens"], "completion_tokens": s["completion_tokens"],
            "cached_tokens": s["cached_tokens"], "by_task": s["by_task"], "live": not CLIENT.is_mock}


SORT_KEYS = {
    "id": lambda r, m: r["id"], "model": lambda r, m: r["model"],
    "region": lambda r, m: r["region"], "age": lambda r, m: r["age_months"],
    "health": lambda r, m: (r["score"] is None, r["score"] or 0),
    "verdict": lambda r, m: RANK.get(r["verdict"], 9),
    "last": lambda r, m: r[m]["last"], "change": lambda r, m: r[m]["change_pct"],
    "high": lambda r, m: r[m]["high"], "low": lambda r, m: r[m]["low"],
}


@app.get("/api/listings")
def listings(verdict: str = "", max_risk: str = "", fit_for: str = "", model: str = "",
             mode: str = "rent", sort: str = "health", dir: str = "desc",
             limit: int = 100, offset: int = 0):
    mode = "buy" if mode == "buy" else "rent"
    rows = ROWS
    if verdict:
        want = set(verdict.split(","))
        rows = [r for r in rows if r["verdict"] in want]
    if max_risk in RANK:
        rows = [r for r in rows if r["verdict"] and RANK[r["verdict"]] <= RANK[max_risk]]
    if fit_for:
        rows = [r for r in rows if fit_for in r["fit_for"]]
    if model:
        rows = [r for r in rows if r["model"] == model]
    key = SORT_KEYS.get(sort, SORT_KEYS["health"])
    rows = sorted(rows, key=lambda r: key(r, mode), reverse=dir == "desc")
    page = rows[offset:offset + min(limit, 500)]
    out = [{k: v for k, v in r.items() if k not in ("spark_rent", "spark_buy", "rent", "buy")}
           | {"price": r[mode], "spark": r[f"spark_{mode}"]} for r in page]
    return {"total": len(rows), "mode": mode, "rows": out, "synthetic": True}


def _gpu(gid: str) -> dict:
    if gid not in GPUS:
        raise HTTPException(404, "no such GPU")
    return GPUS[gid]


@app.get("/api/gpus/{gid}")
def gpu_detail(gid: str):
    x = _gpu(gid)
    g = x["gpu"]
    return {"id": gid, "model": g["model"], "age_months": g["age_months"],
            "power_on_hours": g["power_on_hours"], "listing": g["listing"], "sla_id": g["sla_id"],
            "sla_text": g["sla_text"], "days": g["days"], "events": g["events"],
            "report": x["report"], "report_source": SOURCE, "synthetic": True,
            "series": x["series"], "stats": {m: stats(s) for m, s in x["series"].items()}}


class RentIn(BaseModel):
    hours: int = 24
    renter: str = "demo-renter"


@app.post("/api/gpus/{gid}/buy")
def buy(gid: str):
    x = _gpu(gid)
    oid = "ord-" + uuid.uuid4().hex[:8]
    ORDERS[oid] = {"id": oid, "gpu": gid, "price_usd": x["series"]["buy"][-1],
                   "status": "mock order: no payment taken, nothing ships", "created": time.time()}
    return ORDERS[oid]


@app.post("/api/gpus/{gid}/rent")
def rent(gid: str, body: RentIn):
    x = _gpu(gid)
    rid = "rent-" + uuid.uuid4().hex[:8]
    rate = x["series"]["rent"][-1]
    RENTALS[rid] = {"id": rid, "gpu": gid, "owner": x["gpu"]["listing"]["owner"],
                    "renter": body.renter, "hours": max(1, min(body.hours, 24 * 90)),
                    "rate_per_hr": rate, "total_usd": round(rate * max(1, body.hours), 2),
                    "status": "mock rental: no payment, no real access",
                    "rules": {"owner": [], "renter": []}, "text": {"owner": "", "renter": ""},
                    "_explained": {}}
    return _public(RENTALS[rid])


def _public(r: dict) -> dict:
    return {k: v for k, v in r.items() if not k.startswith("_")} | \
        {"rules": {p: [x.model_dump() for x in rs] for p, rs in r["rules"].items()}}


def _rental(rid: str) -> dict:
    if rid not in RENTALS:
        raise HTTPException(404, "no such rental")
    return RENTALS[rid]


@app.get("/api/rentals/{rid}")
def rental(rid: str):
    return _public(_rental(rid))


class RulesIn(BaseModel):
    party: str
    text: str


class PartyIn(BaseModel):
    party: str


def _party(p: str) -> str:
    if p not in ("owner", "renter"):
        raise HTTPException(422, "party must be owner or renter")
    return p


@app.post("/api/rentals/{rid}/rules")
def set_rules(rid: str, body: RulesIn):
    r = _rental(rid)
    party = _party(body.party)
    try:
        rules = parse_rules(CLIENT, party, body.text)
    except BudgetExceeded as e:
        raise HTTPException(429, f"budget guard: {e}")
    except (RulesParseError, LLMError) as e:
        raise HTTPException(422, str(e))
    with LOCK:
        r["rules"][party] = rules
        r["text"][party] = body.text
    pol = effective_policy(r["rules"]["owner"], r["rules"]["renter"])
    return {"party": party, "rules": [x.model_dump() for x in rules], "conflicts": pol["conflicts"]}


@app.get("/api/rentals/{rid}/policy")
def policy(rid: str):
    r = _rental(rid)
    pol = effective_policy(r["rules"]["owner"], r["rules"]["renter"])
    if pol["conflicts"]:
        # One Ember call per unique set of conflicts, cached so reloads cost nothing.
        key = hashlib.sha256(json.dumps(pol["conflicts"], sort_keys=True).encode()).hexdigest()
        if key not in r["_explained"]:
            try:
                r["_explained"][key] = explain_conflicts(CLIENT, pol["conflicts"])
            except BudgetExceeded as e:
                raise HTTPException(429, f"budget guard: {e}")
        pol["conflicts"] = r["_explained"][key]
    return {"rules": pol["rules"], "conflicts": pol["conflicts"], "preview": render_preview(pol),
            "applied": False, "note": "Preview only. Nothing is applied to any machine."}


@app.post("/api/rentals/{rid}/rules/clear")
def clear_rules(rid: str, body: PartyIn):
    r = _rental(rid)
    party = _party(body.party)
    r["rules"][party], r["text"][party] = [], ""
    return _public(r)
