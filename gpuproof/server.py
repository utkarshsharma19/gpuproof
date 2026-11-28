"""GPUProof API and pages. Run: uvicorn gpuproof.server:app

Security model
- Logins: scrypt passwords, hashed session tokens, HttpOnly + SameSite=Strict cookie.
- CSRF: every write needs the X-GPUProof header, which other sites cannot send (no CORS).
- Every endpoint checks the role and that the caller is a party to the object it touches.
- Strict Content-Security-Policy: no inline scripts, no third-party content.
- Model output never decides access: rules are schema-checked and then enforced by code.

Ember is called only when GPUPROOF_LIVE=1. Otherwise the free mock runs and the page says so.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, ValidationError

from .agent import VERDICTS, analyze_one, load_verdicts
from .cli import DATA, FLEET, verdicts_path
from .earnings import project
from .agentkit import ZERO, agent_id_for
from .ingest import IngestError, build_records, formats as ingest_formats, parse_any
from .verify import LEVEL_TEXT, consistency_checks, issue_challenge, level as verify_level, verify_chain, verify_challenge
from .llm import ROOT, Budget, BudgetExceeded, LLMError, make_client
from .market import price_series, stats
from .rules import (Rule, RulesParseError, Scope, check_renter_rule, effective_policy,
                    explain_conflicts, parse_rules, render_preview)
from .sla import Terms, check as sla_check, draft_terms, explain as sla_explain, terms_hash
from .store import LoginLimiter, Store
from .synth import SLAS, load_fleet, render_for_model

WEB = ROOT / "web"
REAL_GPUS = DATA / "real_gpus.jsonl"
REAL_REPORTS = DATA / "real_reports.jsonl"
COOKIE = "gp_session"

app = FastAPI(title="GPUProof", docs_url=None, redoc_url=None, openapi_url=None)
BUDGET = Budget()
CLIENT = make_client(BUDGET)
STORE = Store(Path(os.environ.get("GPUPROOF_DB", DATA / "app.db")))
LIMITER = LoginLimiter()
RANK = {v: i for i, v in enumerate(VERDICTS)}
LOCK = threading.RLock()

# ---------------- data ----------------

GPUS: dict[str, dict] = {}
ROWS: list[dict] = []


def _row(g: dict, rep: dict | None, series: dict) -> dict:
    so = (rep or {}).get("second_opinion") or {}
    return {"id": g["id"], "model": g["model"], "region": g["listing"]["region"],
            "owner": g["listing"]["owner"], "age_months": g["age_months"],
            "verdict": rep["verdict"] if rep else None, "score": rep["score"] if rep else None,
            "fit_for": rep["fit_for"] if rep else [], "synthetic": g.get("synthetic", True),
            "level": (g.get("verification") or {}).get("level"),
            "second_opinion_disagrees": so.get("agree") is False,
            "rent": stats(series["rent"]), "buy": stats(series["buy"]),
            "spark_rent": series["rent"], "spark_buy": series["buy"]}


def add_gpu(g: dict, rep: dict | None) -> None:
    g = {k: x for k, x in g.items() if k != "truth"}  # hidden truth never leaves the server
    series = {m: price_series(g, rep["verdict"] if rep else None, m) for m in ("rent", "buy")}
    with LOCK:
        GPUS[g["id"]] = {"gpu": g, "report": rep, "series": series}
        ROWS[:] = [r for r in ROWS if r["id"] != g["id"]] + [_row(g, rep, series)]


def _load():
    real = verdicts_path(False)
    source = "ember" if real.exists() and real.stat().st_size else "mock"
    verdicts = load_verdicts(real if source == "ember" else verdicts_path(True))
    for g in (load_fleet(FLEET) if FLEET.exists() else []):
        v = verdicts.get(g["id"])
        add_gpu(g, v["report"] if v and v.get("status") == "ok" else None)
    reps = load_verdicts(REAL_REPORTS)
    for g in (load_fleet(REAL_GPUS) if REAL_GPUS.exists() else []):
        v = reps.get(g["id"])
        add_gpu(g, v["report"] if v else None)
    return source


SOURCE = _load()


def _append(path: Path, row: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")


# ---------------- security plumbing ----------------

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; "
       "object-src 'none'")


@app.middleware("http")
async def security(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
        if request.headers.get("x-gpuproof") != "1":
            return JSONResponse({"detail": "missing CSRF header"}, status_code=403)
        if int(request.headers.get("content-length") or 0) > 6_000_000:
            return JSONResponse({"detail": "request too large"}, status_code=413)
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def me(request: Request) -> dict | None:
    return STORE.session_user(request.cookies.get(COOKIE))


def need(*roles):
    def dep(request: Request):
        u = me(request)
        if not u:
            raise HTTPException(401, "Please log in.")
        if roles and u["role"] not in roles:
            raise HTTPException(403, f"This needs a {' or '.join(roles)} account.")
        return u
    return dep


def _model_error(e: Exception):
    if isinstance(e, BudgetExceeded):
        raise HTTPException(429, f"Budget guard stopped the model call: {e}")
    raise HTTPException(422, str(e))


# ---------------- pages (React build in web/dist) ----------------

DIST = WEB / "dist"
PAGES = ["/", "/login", "/dashboard", "/owner", "/sla", "/legal", "/admin"]


def _spa():
    index = DIST / "index.html"
    if not index.exists():
        raise HTTPException(503, "Frontend not built. Run: cd frontend && npm install && npm run build")
    return FileResponse(index)


for _path in PAGES:
    app.add_api_route(_path, _spa, methods=["GET"], include_in_schema=False)


@app.get("/assets/{name}")
def assets(name: str):
    p = DIST / "assets" / name
    if "/" in name or ".." in name or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "public, max-age=31536000, immutable"})


# ---------------- auth ----------------

class SignupIn(BaseModel):
    username: str = Field(max_length=32)
    password: str = Field(max_length=200)
    role: str
    accept_terms: bool


class LoginIn(BaseModel):
    username: str = Field(max_length=32)
    password: str = Field(max_length=200)


def _set_cookie(resp: Response, request: Request, token: str):
    resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/",
                    secure=request.url.scheme == "https", max_age=12 * 3600)


@app.post("/api/auth/signup")
def signup(body: SignupIn, request: Request, response: Response):
    if not body.accept_terms:
        raise HTTPException(422, "You must accept the terms to create an account.")
    if body.role not in ("owner", "renter"):
        raise HTTPException(422, "Choose owner or renter.")
    try:
        u = STORE.create_user(body.username, body.password, body.role)
    except ValueError as e:
        raise HTTPException(422, str(e))
    _set_cookie(response, request, STORE.new_session(u["id"]))
    return u


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    key = f"{body.username.lower()}|{request.client.host if request.client else '-'}"
    if LIMITER.blocked(key):
        raise HTTPException(429, "Too many failed tries. Wait 15 minutes.")
    u = STORE.check_password(body.username, body.password)
    if not u:
        LIMITER.fail(key)
        STORE.audit(None, "login_failed", username=body.username.lower()[:32])
        raise HTTPException(401, "Wrong username or password.")
    LIMITER.clear(key)
    STORE.audit(u["id"], "login")
    _set_cookie(response, request, STORE.new_session(u["id"]))
    return u


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    STORE.end_session(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/me")
def whoami(request: Request):
    return {"user": me(request)}


# ---------------- market (public read) ----------------

@app.get("/api/meta")
def meta():
    return {"synthetic": True, "report_source": SOURCE, "live_model": not CLIENT.is_mock,
            "gpus": len(ROWS), "scanned": sum(r["verdict"] is not None for r in ROWS),
            "models": sorted({r["model"] for r in ROWS}),
            "prices": "simulated 30-day history, not real market data"}


@app.get("/api/spend")
def spend():
    s = BUDGET.state
    return {"spent_usd": round(s["spent_usd"], 4), "limit_usd": BUDGET.limit, "calls": s["calls"],
            "by_task": s["by_task"], "live": not CLIENT.is_mock}


SORT_KEYS = {
    "id": lambda r, m: r["id"], "model": lambda r, m: r["model"],
    "region": lambda r, m: r["region"], "age": lambda r, m: r["age_months"],
    "health": lambda r, m: (r["score"] is None, r["score"] or 0),
    "verdict": lambda r, m: RANK.get(r["verdict"], 9),
    "last": lambda r, m: r[m]["last"], "change": lambda r, m: r[m]["change_pct"],
    "high": lambda r, m: r[m]["high"], "low": lambda r, m: r[m]["low"],
}


def _public_row(r: dict, mode: str) -> dict:
    return {k: v for k, v in r.items() if k not in ("spark_rent", "spark_buy", "rent", "buy")} | \
        {"price": r[mode], "spark": r[f"spark_{mode}"]}


@app.get("/api/listings")
def listings(verdict: str = "", max_risk: str = "", fit_for: str = "", model: str = "",
             mode: str = "rent", sort: str = "health", dir: str = "desc",
             limit: int = 100, offset: int = 0, real: bool = False, min_level: int = -1):
    mode = "buy" if mode == "buy" else "rent"
    rows = list(ROWS)
    if real:
        rows = [r for r in rows if not r["synthetic"]]
    if min_level >= 0:
        rows = [r for r in rows if (r["level"] or 0) >= min_level and not r["synthetic"]]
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
    rows.sort(key=lambda r: key(r, mode), reverse=dir == "desc")
    page = rows[max(offset, 0):max(offset, 0) + max(1, min(limit, 500))]
    return {"total": len(rows), "mode": mode, "rows": [_public_row(r, mode) for r in page]}


def _gpu(gid: str) -> dict:
    if gid not in GPUS:
        raise HTTPException(404, "No such GPU.")
    return GPUS[gid]


def _policy_row(gid: str) -> dict:
    row = STORE.q("SELECT * FROM gpu_policy WHERE gpu_id=?", (gid,), one=True)
    if not row:
        STORE.q("INSERT OR IGNORE INTO gpu_policy(gpu_id,owner_rules,owner_text,scope,version,updated)"
                " VALUES(?,?,?,?,?,?)", (gid, "[]", "", Scope().model_dump_json(), 1, time.time()))
        row = STORE.q("SELECT * FROM gpu_policy WHERE gpu_id=?", (gid,), one=True)
    return row


def _owner_rules(gid: str) -> list[Rule]:
    return [Rule(**x) for x in json.loads(_policy_row(gid)["owner_rules"])]


def _scope(gid: str) -> Scope:
    return Scope(**json.loads(_policy_row(gid)["scope"]))


@app.get("/api/gpus/{gid}")
def gpu_detail(gid: str):
    x = _gpu(gid)
    g = x["gpu"]
    return {"id": gid, "model": g["model"], "age_months": g["age_months"],
            "power_on_hours": g["power_on_hours"], "listing": g["listing"], "sla_id": g["sla_id"],
            "sla_text": g["sla_text"], "days": g["days"], "events": g["events"],
            "report": x["report"], "report_source": "ember-or-mock" if not g.get("synthetic", True) else SOURCE,
            "synthetic": g.get("synthetic", True), "not_measured": g.get("not_measured", []),
            "collected": g.get("collected"), "series": x["series"], "verification": g.get("verification"),
            "stats": {m: stats(s) for m, s in x["series"].items()},
            "renter_scope": _scope(gid).model_dump()}


# ---------------- buy / rent ----------------

class RentIn(BaseModel):
    hours: int = Field(24, ge=1, le=24 * 90)


@app.post("/api/gpus/{gid}/buy")
def buy(gid: str, user=Depends(need("renter"))):
    x = _gpu(gid)
    oid = "ord-" + uuid.uuid4().hex[:10]
    price = x["series"]["buy"][-1]
    STORE.q("INSERT INTO orders VALUES(?,?,?,?,?)", (oid, gid, user["id"], price, time.time()))
    STORE.audit(user["id"], "mock_buy", gpu=gid, order=oid, price=price)
    return {"id": oid, "gpu": gid, "price_usd": price, "status": "mock order: no payment taken, nothing ships"}


@app.post("/api/gpus/{gid}/rent")
def rent(gid: str, body: RentIn, user=Depends(need("renter"))):
    x = _gpu(gid)
    g = x["gpu"]
    rid = "rent-" + uuid.uuid4().hex[:10]
    rate = x["series"]["rent"][-1]
    total = round(rate * body.hours, 2)
    STORE.q("INSERT INTO rentals(id,gpu_id,owner_ref,renter_id,hours,rate,total,created) VALUES(?,?,?,?,?,?,?,?)",
            (rid, gid, g["listing"]["owner"], user["id"], body.hours, rate, total, time.time()))
    # Auto-drafted SLA from the listing; both sides must sign before it is active.
    t = draft_terms(g)
    sid = "sla-" + uuid.uuid4().hex[:10]
    STORE.q("INSERT INTO slas(id,rental_id,gpu_id,owner_ref,renter_id,terms,terms_hash,status,created)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, rid, gid, g["listing"]["owner"], user["id"], t.model_dump_json(), terms_hash(t),
             "draft", time.time()))
    STORE.audit(user["id"], "mock_rent", gpu=gid, rental=rid, hours=body.hours, total=total, sla=sid)
    return _rental_out(_rental(rid, user))


def _rental(rid: str, user: dict) -> dict:
    r = STORE.q("SELECT * FROM rentals WHERE id=?", (rid,), one=True)
    if not r:
        raise HTTPException(404, "No such rental.")
    if not (user["role"] == "admin" or r["renter_id"] == user["id"] or r["owner_ref"] == user["owner_ref"]):
        raise HTTPException(404, "No such rental.")  # do not reveal other people's rentals
    return r


def _rental_out(r: dict) -> dict:
    renter = STORE.get_user(r["renter_id"])
    sla = STORE.q("SELECT id,status FROM slas WHERE rental_id=?", (r["id"],), one=True)
    return {"id": r["id"], "gpu": r["gpu_id"], "owner": r["owner_ref"],
            "renter": renter["username"] if renter else "?", "hours": r["hours"],
            "rate_per_hr": r["rate"], "total_usd": r["total"], "created": r["created"],
            "renter_rules": json.loads(r["renter_rules"]), "renter_text": r["renter_text"],
            "sla": sla, "status": "mock rental: no payment, no real access"}


@app.get("/api/rentals")
def my_rentals(user=Depends(need())):
    if user["role"] == "admin":
        rows = STORE.q("SELECT * FROM rentals ORDER BY created DESC LIMIT 200")
    elif user["role"] == "owner":
        rows = STORE.q("SELECT * FROM rentals WHERE owner_ref=? ORDER BY created DESC", (user["owner_ref"],))
    else:
        rows = STORE.q("SELECT * FROM rentals WHERE renter_id=? ORDER BY created DESC", (user["id"],))
    return [_rental_out(r) for r in rows]


@app.get("/api/rentals/{rid}")
def rental(rid: str, user=Depends(need())):
    return _rental_out(_rental(rid, user))


# ---------------- network rules: two tiers ----------------

class TextIn(BaseModel):
    text: str = Field(max_length=1500)


def _log_change(gid, rid, actor, party, text, result, detail):
    STORE.q("INSERT INTO rule_changes(time,gpu_id,rental_id,actor_id,party,text,result,detail)"
            " VALUES(?,?,?,?,?,?,?,?)", (time.time(), gid, rid, actor, party, text[:1500], result,
                                         json.dumps(detail)[:8000]))


@app.post("/api/rentals/{rid}/rules")
def renter_rules(rid: str, body: TextIn, user=Depends(need("renter"))):
    """Renter tier: each rule is checked against the owner's scope. Accepted rules replace the old set."""
    r = _rental(rid, user)
    if r["renter_id"] != user["id"]:
        raise HTTPException(403, "Only the renter can change renter rules.")
    try:
        parsed = parse_rules(CLIENT, "renter", body.text)
    except (BudgetExceeded, RulesParseError, LLMError) as e:
        _model_error(e)
    scope = _scope(r["gpu_id"])
    decisions, kept = [], []
    for rule in parsed:
        d = check_renter_rule(rule, scope)
        decisions.append({"rule": rule.model_dump(), "result": d["result"], "reasons": d["reasons"],
                          "applied": d["rule"].model_dump() if d["rule"] else None})
        if d["rule"]:
            kept.append(d["rule"])
    STORE.q("UPDATE rentals SET renter_rules=?, renter_text=? WHERE id=?",
            (json.dumps([k.model_dump() for k in kept]), body.text, rid))
    summary = {k: sum(d["result"] == k for d in decisions) for k in ("accepted", "narrowed", "refused")}
    _log_change(r["gpu_id"], rid, user["id"], "renter", body.text,
                ", ".join(f"{v} {k}" for k, v in summary.items() if v) or "no rules", decisions)
    STORE.audit(user["id"], "renter_rules", rental=rid, **summary)
    return {"decisions": decisions, "summary": summary, "policy": policy(rid, user)}


@app.post("/api/rentals/{rid}/rules/clear")
def clear_rules(rid: str, user=Depends(need("renter"))):
    r = _rental(rid, user)
    if r["renter_id"] != user["id"]:
        raise HTTPException(403, "Only the renter can change renter rules.")
    STORE.q("UPDATE rentals SET renter_rules='[]', renter_text='' WHERE id=?", (rid,))
    _log_change(r["gpu_id"], rid, user["id"], "renter", "(cleared)", "cleared", {})
    return {"ok": True}


_EXPLAINED: dict[str, list] = {}


@app.get("/api/rentals/{rid}/policy")
def policy(rid: str, user=Depends(need())):
    r = _rental(rid, user)
    owner = _owner_rules(r["gpu_id"])
    renter = [Rule(**x) for x in json.loads(r["renter_rules"])]
    pol = effective_policy(owner, renter)
    if pol["conflicts"]:
        key = hashlib.sha256(json.dumps(pol["conflicts"], sort_keys=True).encode()).hexdigest()
        if key not in _EXPLAINED:
            try:
                _EXPLAINED[key] = explain_conflicts(CLIENT, pol["conflicts"])
            except BudgetExceeded as e:
                _model_error(e)
        pol["conflicts"] = _EXPLAINED[key]
    return {"rules": pol["rules"], "conflicts": pol["conflicts"], "preview": render_preview(pol),
            "scope": _scope(r["gpu_id"]).model_dump(), "applied": False,
            "note": "Preview only. Nothing is applied to any machine."}


@app.get("/api/rentals/{rid}/changes")
def rental_changes(rid: str, user=Depends(need())):
    r = _rental(rid, user)
    rows = STORE.q("SELECT time,party,text,result,detail,actor_id FROM rule_changes "
                   "WHERE gpu_id=? AND (rental_id=? OR rental_id IS NULL) ORDER BY time DESC LIMIT 100",
                   (r["gpu_id"], rid))
    return [{**x, "detail": json.loads(x["detail"])} for x in rows]


# ---------------- owner ----------------

def _own(gid: str, user: dict) -> dict:
    x = _gpu(gid)
    if user["role"] != "admin" and x["gpu"]["listing"]["owner"] != user["owner_ref"]:
        raise HTTPException(404, "No such GPU.")
    return x


@app.get("/api/owner/gpus")
def owner_gpus(user=Depends(need("owner", "admin"))):
    out = []
    for r in ROWS:
        if r["owner"] != user["owner_ref"]:
            continue
        n = STORE.q("SELECT COUNT(*) n, COALESCE(SUM(total),0) s FROM rentals WHERE gpu_id=?", (r["id"],), one=True)
        out.append(_public_row(r, "rent") | {"rentals": n["n"], "rental_income": round(n["s"], 2)})
    return {"owner": user["owner_ref"], "gpus": out}


class OwnerPolicyIn(BaseModel):
    text: str | None = Field(None, max_length=1500)
    scope: Scope | None = None


@app.get("/api/owner/gpus/{gid}/policy")
def get_owner_policy(gid: str, user=Depends(need("owner", "admin"))):
    _own(gid, user)
    row = _policy_row(gid)
    changes = STORE.q("SELECT time,party,text,result FROM rule_changes WHERE gpu_id=? ORDER BY time DESC LIMIT 50", (gid,))
    return {"owner_rules": json.loads(row["owner_rules"]), "owner_text": row["owner_text"],
            "scope": json.loads(row["scope"]), "version": row["version"], "changes": changes,
            "preview": render_preview(effective_policy(_owner_rules(gid), []))}


@app.post("/api/owner/gpus/{gid}/policy")
def set_owner_policy(gid: str, body: OwnerPolicyIn, user=Depends(need("owner"))):
    """Owner tier: security rules (plain English, parsed) and the renter scope (form, no model call)."""
    _own(gid, user)
    row = _policy_row(gid)
    rules_json, text = row["owner_rules"], row["owner_text"]
    if body.text is not None and body.text.strip() != row["owner_text"].strip():
        try:
            rules = parse_rules(CLIENT, "owner", body.text)
        except (BudgetExceeded, RulesParseError, LLMError) as e:
            _model_error(e)
        rules_json, text = json.dumps([r.model_dump() for r in rules]), body.text
        _log_change(gid, None, user["id"], "owner", body.text, f"{len(rules)} security rule(s) set",
                    [r.model_dump() for r in rules])
    scope_json = body.scope.model_dump_json() if body.scope else row["scope"]
    if body.scope and scope_json != row["scope"]:
        _log_change(gid, None, user["id"], "owner", "renter scope", "scope changed", body.scope.model_dump())
    STORE.q("UPDATE gpu_policy SET owner_rules=?, owner_text=?, scope=?, version=version+1, updated=? WHERE gpu_id=?",
            (rules_json, text, scope_json, time.time(), gid))
    STORE.audit(user["id"], "owner_policy", gpu=gid)
    return get_owner_policy(gid, user)


# ---------------- verified agents (the only way to list a real GPU) ----------------

AGENT_DIR = DATA / "agent_batches"


class EnrollIn(BaseModel):
    public_key: str = Field(max_length=100)
    label: str = Field(max_length=60)
    age_months: int = Field(ge=0, le=180)
    power_on_hours: int = Field(ge=0, le=200_000)
    sla_id: str
    buy_usd: int = Field(ge=0, le=500_000)
    rent_per_hr: float = Field(ge=0, le=100)
    region: str = Field(max_length=8)
    attest: bool


def _agent(aid: str, user: dict) -> dict:
    a = STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True)
    if not a or (user["role"] != "admin" and a["owner_ref"] != user["owner_ref"]):
        raise HTTPException(404, "No such agent.")
    return a


def _agent_out(a: dict) -> dict:
    gids = json.loads(a["gpu_ids"])
    gpus = [GPUS[g]["gpu"] for g in gids if g in GPUS]
    ver = gpus[0].get("verification") if gpus else None
    return {"agent_id": a["agent_id"], "label": a["label"], "created": a["created"], "batches": a["last_seq"],
            "gpu_ids": gids, "level": ver["level"] if ver else 0, "verification": ver,
            "challenge": json.loads(a["challenge"]) if a["challenge"] else None, "meta": json.loads(a["meta"])}


@app.get("/api/agent/download")
def agent_download():
    return FileResponse(ROOT / "gpuproof" / "agentkit.py", media_type="text/x-python",
                        filename="gpuproof_agent.py")


@app.get("/api/ingest/formats")
def ingest_format_list():
    return ingest_formats()


@app.post("/api/owner/agents")
def enroll(body: EnrollIn, user=Depends(need("owner"))):
    if not body.attest:
        raise HTTPException(422, "Confirm that you own this machine and may share its telemetry.")
    if body.sla_id not in SLAS:
        raise HTTPException(422, "Unknown SLA tier.")
    try:
        raw = base64.b64decode(body.public_key.strip(), validate=True)
        if len(raw) != 32:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "That is not an agent public key. Run `python gpuproof_agent.py keygen` and paste the key.")
    aid = agent_id_for(body.public_key.strip())
    if STORE.q("SELECT 1 FROM agents WHERE agent_id=?", (aid,), one=True):
        raise HTTPException(409, "This agent is already enrolled.")
    meta = body.model_dump(exclude={"public_key", "label", "attest"})
    meta["region"] = meta["region"].upper()
    STORE.q("INSERT INTO agents(agent_id,owner_ref,public_key,label,meta,created,last_seq,last_hash) VALUES(?,?,?,?,?,?,?,?)",
            (aid, user["owner_ref"], body.public_key.strip(), body.label, json.dumps(meta), time.time(), 0, ZERO))
    STORE.audit(user["id"], "agent_enroll", agent=aid, label=body.label)
    return _agent_out(_agent(aid, user))


@app.get("/api/owner/agents")
def list_agents(user=Depends(need("owner", "admin"))):
    rows = STORE.q("SELECT * FROM agents WHERE owner_ref=? ORDER BY created DESC", (user["owner_ref"],))
    return [_agent_out(a) for a in rows]


def _rebuild_agent_gpus(a: dict) -> list[dict]:
    """Rebuild this agent's GPU records from every accepted batch, with verification attached."""
    f = AGENT_DIR / f"{a['agent_id']}.jsonl"
    batches = [json.loads(l) for l in f.read_text().splitlines() if l.strip()] if f.exists() else []
    results = []
    for b in batches:
        try:
            results.append(parse_any(b["payload"]))
        except IngestError:
            continue
    if not results:
        return []
    meta = json.loads(a["meta"])
    recs = build_records(results, owner_ref=a["owner_ref"], meta={**meta, "sla_text": SLAS[meta["sla_id"]][1]})
    challenge = json.loads(a["challenge"]) if a["challenge"] else None
    out = []
    for g in recs:
        checks = consistency_checks(results, g["model"], batches)
        lvl = verify_level(True, all(b.get("live") for b in batches), checks, challenge)
        g["verification"] = {"level": lvl, "text": LEVEL_TEXT[lvl], "agent_id": a["agent_id"],
                             "batches": len(batches), "chain_ok": True, "checks": checks,
                             "challenge": challenge, "first": batches[0]["created"], "last": batches[-1]["created"]}
        _append(REAL_GPUS, g)
        old = GPUS.get(g["id"])
        same_data = old and old["gpu"].get("days") == g["days"]
        add_gpu(g, old["report"] if same_data else None)  # new data -> old report no longer applies
        out.append(g)
    STORE.q("UPDATE agents SET gpu_ids=? WHERE agent_id=?", (json.dumps([g["id"] for g in out]), a["agent_id"]))
    return out


class BatchFileIn(BaseModel):
    text: str = Field(max_length=6_000_000)


@app.post("/api/owner/agents/{aid}/batches")
def upload_batches(aid: str, body: BatchFileIn, user=Depends(need("owner"))):
    """Signed batches only. The whole file is rejected if any batch fails, so nothing partial is listed."""
    a = _agent(aid, user)
    lines = [l for l in body.text.splitlines() if l.strip()]
    if not lines:
        raise HTTPException(422, "Empty file.")
    r = verify_chain(lines, a["public_key"], expect_seq=a["last_seq"], expect_prev=a["last_hash"])
    report = {"ok": r["ok"], "live": r["live"], "batches": r["batches"]}
    if not r["ok"]:
        STORE.audit(user["id"], "agent_batches_rejected", agent=aid,
                    problems=[p for b in r["batches"] for p in b.get("problems", [])][:5])
        return {**report, "accepted": 0, "gpus": []}
    AGENT_DIR.mkdir(parents=True, exist_ok=True)
    with (AGENT_DIR / f"{aid}.jsonl").open("a") as f:
        for b in r["accepted"]:
            f.write(json.dumps(b) + "\n")
    STORE.q("UPDATE agents SET last_seq=?, last_hash=? WHERE agent_id=?", (r["last_seq"], r["last_hash"], aid))
    gpus = _rebuild_agent_gpus(_agent(aid, user))
    STORE.audit(user["id"], "agent_batches", agent=aid, accepted=len(r["accepted"]), gpus=[g["id"] for g in gpus])
    return {**report, "accepted": len(r["accepted"]),
            "gpus": [{"id": g["id"], "model": g["model"], "level": g["verification"]["level"],
                      "checks": g["verification"]["checks"]} for g in gpus]}


@app.post("/api/owner/agents/{aid}/challenge")
def new_challenge(aid: str, user=Depends(need("owner"))):
    _agent(aid, user)
    STORE.audit(user["id"], "challenge_issued", agent=aid)
    return issue_challenge(aid, DATA)


class ChallengeResultIn(BaseModel):
    result: dict


@app.post("/api/owner/agents/{aid}/challenge-result")
def challenge_result(aid: str, body: ChallengeResultIn, user=Depends(need("owner"))):
    a = _agent(aid, user)
    gids = json.loads(a["gpu_ids"])
    if not gids or gids[0] not in GPUS:
        raise HTTPException(409, "Upload signed telemetry first, so we know which GPU this agent runs on.")
    if len(json.dumps(body.result)) > 20_000:
        raise HTTPException(413, "Result too large.")
    v = verify_challenge(body.result, a["public_key"], GPUS[gids[0]]["gpu"]["model"], DATA)
    if v["ok"]:
        STORE.q("UPDATE agents SET challenge=? WHERE agent_id=?", (json.dumps(v), aid))
        _rebuild_agent_gpus(_agent(aid, user))
    STORE.audit(user["id"], "challenge_result", agent=aid, ok=v["ok"])
    return v


@app.post("/api/owner/gpus/{gid}/check")
def health_check(gid: str, user=Depends(need("owner"))):
    """One health check on demand (Ember only when live mode is on)."""
    x = _own(gid, user)
    try:
        rep = analyze_one(CLIENT, x["gpu"], second_opinion=False)
    except (BudgetExceeded, LLMError) as e:
        _model_error(e)
    rep["model_source"] = "mock" if CLIENT.is_mock else "ember"
    _append(REAL_REPORTS, {"id": gid, "status": "ok", "report": rep})
    add_gpu(x["gpu"], rep)
    STORE.audit(user["id"], "health_check", gpu=gid, verdict=rep["verdict"], source=rep["model_source"])
    return rep


@app.get("/api/owner/earnings")
def earnings(gid: str, months: int = 12, utilization: float = 0.6, kwh_price: float = 0.14,
             fee_pct: float = 10.0, user=Depends(need("owner", "admin"))):
    x = _own(gid, user)
    rep = x["report"]
    return project(x["gpu"], x["series"]["rent"][-1], x["series"]["buy"][-1],
                   rep["verdict"] if rep else None, months=months, utilization=utilization,
                   kwh_price=max(0.0, min(kwh_price, 2.0)), fee_pct=max(0.0, min(fee_pct, 50.0)))


# ---------------- SLA ----------------

def _sla(sid: str, user: dict) -> dict:
    s = STORE.q("SELECT * FROM slas WHERE id=?", (sid,), one=True)
    if not s or not (user["role"] == "admin" or s["renter_id"] == user["id"] or s["owner_ref"] == user["owner_ref"]):
        raise HTTPException(404, "No such SLA.")
    return s


def _sla_out(s: dict) -> dict:
    x = GPUS.get(s["gpu_id"], {})
    rep = x.get("report")
    renter = STORE.get_user(s["renter_id"])
    return {"id": s["id"], "rental": s["rental_id"], "gpu": s["gpu_id"],
            "gpu_model": x.get("gpu", {}).get("model"), "owner": s["owner_ref"],
            "renter": renter["username"] if renter else "?", "terms": json.loads(s["terms"]),
            "terms_hash": s["terms_hash"], "owner_signed": s["owner_signed"],
            "renter_signed": s["renter_signed"], "status": s["status"],
            "health": {"verdict": rep["verdict"], "score": rep["score"]} if rep else None,
            "last_check": json.loads(s["last_check"]) if s["last_check"] else None}


@app.get("/api/slas")
def my_slas(user=Depends(need())):
    if user["role"] == "admin":
        rows = STORE.q("SELECT * FROM slas ORDER BY created DESC LIMIT 200")
    elif user["role"] == "owner":
        rows = STORE.q("SELECT * FROM slas WHERE owner_ref=? ORDER BY created DESC", (user["owner_ref"],))
    else:
        rows = STORE.q("SELECT * FROM slas WHERE renter_id=? ORDER BY created DESC", (user["id"],))
    return [_sla_out(s) for s in rows]


@app.get("/api/slas/{sid}")
def get_sla(sid: str, user=Depends(need())):
    return _sla_out(_sla(sid, user))


class TermsIn(BaseModel):
    terms: dict


@app.post("/api/slas/{sid}/terms")
def edit_terms(sid: str, body: TermsIn, user=Depends(need("owner", "renter"))):
    s = _sla(sid, user)
    if s["status"] == "active":
        raise HTTPException(409, "This SLA is signed by both sides and locked. Start a new rental to change it.")
    try:
        t = Terms(**body.terms)
    except ValidationError as e:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()))
    # Any edit clears both signatures, so nobody is bound to terms they did not see.
    STORE.q("UPDATE slas SET terms=?, terms_hash=?, owner_signed=NULL, renter_signed=NULL, status='draft' WHERE id=?",
            (t.model_dump_json(), terms_hash(t), sid))
    STORE.audit(user["id"], "sla_edit", sla=sid, hash=terms_hash(t))
    return _sla_out(_sla(sid, user))


class SignIn(BaseModel):
    terms_hash: str
    agree: bool


@app.post("/api/slas/{sid}/sign")
def sign(sid: str, body: SignIn, user=Depends(need("owner", "renter"))):
    s = _sla(sid, user)
    if not body.agree:
        raise HTTPException(422, "Tick the box to agree to these terms.")
    if body.terms_hash != s["terms_hash"]:
        raise HTTPException(409, "The terms changed since you loaded them. Reload and read them again.")
    col = "owner_signed" if user["role"] == "owner" else "renter_signed"
    if user["role"] == "owner" and s["owner_ref"] != user["owner_ref"]:
        raise HTTPException(403, "Only this GPU's owner can sign as owner.")
    if user["role"] == "renter" and s["renter_id"] != user["id"]:
        raise HTTPException(403, "Only this rental's renter can sign as renter.")
    STORE.q(f"UPDATE slas SET {col}=? WHERE id=?", (time.time(), sid))
    s = _sla(sid, user)
    if s["owner_signed"] and s["renter_signed"]:
        STORE.q("UPDATE slas SET status='active' WHERE id=?", (sid,))
    elif s["status"] == "draft":
        STORE.q("UPDATE slas SET status='proposed' WHERE id=?", (sid,))
    STORE.audit(user["id"], "sla_sign", sla=sid, hash=body.terms_hash, as_=user["role"])
    return _sla_out(_sla(sid, user))


@app.post("/api/slas/{sid}/check")
def check_sla(sid: str, user=Depends(need())):
    """Code decides breaches; the model explains. Cached per terms + data, so repeats are free."""
    s = _sla(sid, user)
    x = _gpu(s["gpu_id"])
    t = Terms(**json.loads(s["terms"]))
    result = sla_check(t, x["gpu"])
    key = hashlib.sha256((s["terms_hash"] + json.dumps(x["gpu"]["days"]) + json.dumps(x["gpu"]["events"])).encode()).hexdigest()
    prev = json.loads(s["last_check"]) if s["last_check"] else None
    if prev and prev.get("key") == key:
        return prev
    try:
        expl = sla_explain(CLIENT, t, x["gpu"], result, render_for_model)
    except (BudgetExceeded, LLMError) as e:
        _model_error(e)
    except Exception as e:  # explanation is best effort; code findings still stand
        expl = {"summary": f"Explanation unavailable: {e}"[:300], "actions": {}, "evidence": [], "source": "none"}
    out = {"key": key, "time": time.time(), "result": result, "explanation": expl,
           "signed": s["status"] == "active",
           "note": "Breaches are decided by code from the telemetry. The AI only explains them."}
    STORE.q("UPDATE slas SET last_check=? WHERE id=?", (json.dumps(out), sid))
    STORE.audit(user["id"], "sla_check", sla=sid, breaches=result["breaches"], credit=result["credit_pct"])
    return out


# ---------------- admin ----------------

@app.get("/api/admin/overview")
def admin_overview(user=Depends(need("admin"))):
    c = lambda sql: STORE.q(sql, one=True)["n"]
    return {"users": c("SELECT COUNT(*) n FROM users"), "rentals": c("SELECT COUNT(*) n FROM rentals"),
            "orders": c("SELECT COUNT(*) n FROM orders"), "slas_active": c("SELECT COUNT(*) n FROM slas WHERE status='active'"),
            "rule_changes": c("SELECT COUNT(*) n FROM rule_changes"),
            "second_opinion_disagreements": sum(r["second_opinion_disagrees"] for r in ROWS),
            "spend": spend()}


@app.get("/api/admin/audit")
def admin_audit(user=Depends(need("admin"))):
    rows = STORE.q("SELECT a.time, u.username, a.action, a.detail FROM audit a LEFT JOIN users u ON u.id=a.user_id "
                   "ORDER BY a.id DESC LIMIT 200")
    return [{**r, "detail": json.loads(r["detail"])} for r in rows]
