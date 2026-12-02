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
import re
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
from .clusters import cluster_report, lot_price, pick_gpus
from .pools import G as PlanGpu, PoolTerms, allocate as pool_allocate, plan_units, pool_hash, pool_kind, split_revenue
from .readiness import analyze as readiness_analyze, fingerprint as readiness_fp, run_checks, verdict as readiness_verdict
from .deals import OPEN as DEAL_OPEN, DealError, apply as deal_apply, delivery_check, inspect as deal_inspect, new_deal
from .earnings import project
from .nettest import SandboxError, compile_nft, test_policy
from . import payments
from .agentkit import ZERO, agent_id_for
from .attest import core as attest, nvidia as attest_nvidia
from .ingest import IngestError, build_records, formats as ingest_formats, parse_any
from .verify import LEVEL_TEXT, consistency_checks, issue_challenge, level as verify_level, verify_chain, verify_challenge
from .llm import ROOT, Budget, BudgetExceeded, LLMError, make_ai_client, make_client
from .market import price_series, stats
from . import prices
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
CLIENT = make_ai_client(BUDGET)
def _db_target():
    """GPUPROOF_DB wins (tests); hosted (Render) or GPUPROOF_USE_PG=1 uses DATABASE_URL; else local SQLite."""
    if os.environ.get("GPUPROOF_DB"):
        return os.environ["GPUPROOF_DB"]
    if os.environ.get("DATABASE_URL") and (os.environ.get("RENDER") or os.environ.get("GPUPROOF_USE_PG") == "1"):
        return os.environ["DATABASE_URL"]
    return DATA / "app.db"


STORE = Store(_db_target())
attest.init(STORE)
ATTEST_DEPS = attest.Deps(jwks=attest_nvidia.Jwks(), snp_cache=DATA / "attest_cache")


def eff_level(g: dict) -> int | None:
    """Verification level right now: level 4 lapses when its hardware attestation expires."""
    v = g.get("verification")
    if not v:
        return None
    if v.get("attested_until") and time.time() < v["attested_until"] and v.get("base_level", 0) >= 2:
        return 4
    return v.get("base_level", v.get("level"))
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
            "level": eff_level(g),
            "second_opinion_disagrees": so.get("agree") is False,
            "rent": stats(series["rent"]), "buy": stats(series["buy"]),
            "spark_rent": series["rent"], "spark_buy": series["buy"]}


def _anchor_to_market(g: dict) -> dict:
    """Synthetic listings: scale the asking rent so it sits around today's real market median for that model."""
    from .synth import MODELS
    base = MODELS.get(g["model"])
    mk = prices.market(g["model"], weeks=1) if base else None
    if not (g.get("synthetic", True) and mk):
        return g
    f = mk["on_demand"]["median"] / base[1]
    return g | {"listing": g["listing"] | {"rent_per_hr": round(g["listing"]["rent_per_hr"] * f, 2), "priced_from_market": mk["as_of"]}}


def add_gpu(g: dict, rep: dict | None) -> None:
    g = _anchor_to_market({k: x for k, x in g.items() if k != "truth"})  # hidden truth never leaves the server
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
    _import_files_once()
    reps = {d["id"]: d for d in STORE.docs("report")}            # last report per GPU wins
    real = {g["id"]: g for g in STORE.docs("real_gpu")}          # last record per GPU wins
    for g in real.values():
        v = reps.get(g["id"])
        add_gpu(g, v["report"] if v else None)
    return source


def _import_files_once():
    """Move records that older versions kept in files into the database (Render's disk is not kept)."""
    if STORE.kv_get("files_imported"):
        return
    for kind, path in (("real_gpu", REAL_GPUS), ("report", REAL_REPORTS)):
        for row in (load_fleet(path) if path.exists() else []):
            STORE.append_doc(kind, row["id"], row)
    adir = DATA / "agent_batches"
    for f in sorted(adir.glob("*.jsonl")) if adir.exists() else []:
        for line in f.read_text().splitlines():
            if line.strip():
                STORE.append_doc("batch", f.stem, json.loads(line))
    for c in (load_fleet(DATA / "clusters.jsonl") if (DATA / "clusters.jsonl").exists() else []):
        if c["id"].startswith("cu-"):
            STORE.append_doc("cluster", c["id"], c)
    STORE.kv_set("files_imported", str(time.time()))


SOURCE = _load()
CLUSTERS: dict[str, dict] = {}
CLUSTERS_FILE = DATA / "clusters.jsonl"
for _c in (load_fleet(CLUSTERS_FILE) if CLUSTERS_FILE.exists() else []) + STORE.docs("cluster"):
    _c.pop("truth", None)
    CLUSTERS[_c["id"]] = _c


def _append(path: Path, row: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")


# ---------------- security plumbing ----------------

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; "
       "object-src 'none'")


AGENT_PATH = re.compile(r"^/api/agents/(agt-[0-9a-f]{8,32})/(push|assignments|capabilities|attest)")


def _client_ip(request: Request) -> str:
    """The machine's public address. Behind Render's proxy the first X-Forwarded-For hop is the real client."""
    if os.environ.get("RENDER") or os.environ.get("GPUPROOF_TRUST_PROXY") == "1":
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else ""


def _record_agent_ip(aid: str, ip: str) -> None:
    """Remember where the agent connects from, and who owns that address (checked locally)."""
    a = STORE.q("SELECT agent_id, last_ip, meta FROM agents WHERE agent_id=?", (aid,), one=True)
    if not a or not ip or a.get("last_ip") == ip:
        return
    from . import ipowner
    hosts = [h for h in [json.loads(a["meta"]).get("public_host")] if h]
    checks = [{"ip": ip, "seen_as": "agent connection", "owner": ipowner.lookup(ip)}]
    for h in hosts:
        for hip in ipowner.resolve(h):
            checks.append({"ip": hip, "seen_as": f"renter address {h}", "owner": ipowner.lookup(hip)})
    worst = max((c["owner"] for c in checks if c["owner"]), key=lambda o: ipowner.KIND_RANK[o["kind"]], default=None)
    STORE.q("UPDATE agents SET last_ip=?, ip_check=? WHERE agent_id=?",
            (ip, json.dumps({"time": time.time(), "checks": checks, "result": worst}), aid))
    if worst:
        STORE.audit(None, "agent_ip_flag", agent=aid, provider=worst["provider"], kind=worst["kind"])


@app.middleware("http")
async def security(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/") \
            and request.url.path != "/api/stripe/webhook":   # Stripe authenticates with a signed header instead
        if request.headers.get("x-gpuproof") != "1":
            return JSONResponse({"detail": "missing CSRF header"}, status_code=403)
        if int(request.headers.get("content-length") or 0) > 6_000_000:
            return JSONResponse({"detail": "request too large"}, status_code=413)
    resp = await call_next(request)
    m = AGENT_PATH.match(request.url.path)
    if m and request.method == "POST" and resp.status_code == 200:
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(_record_agent_ip, m.group(1), _client_ip(request))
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


def need_owner(request: Request):
    """Anyone who owns hardware: owner accounts, and buyers after a completed purchase."""
    u = me(request)
    if not u:
        raise HTTPException(401, "Please log in.")
    if u["role"] != "admin" and not u["owner_ref"]:
        raise HTTPException(403, "This needs an owner account.")
    return u


def _model_error(e: Exception):
    if isinstance(e, BudgetExceeded):
        raise HTTPException(429, f"Budget guard stopped the model call: {e}")
    raise HTTPException(422, str(e))


# ---------------- pages (React build in web/dist) ----------------

DIST = WEB / "dist"
PAGES = ["/reports", "/advisor", "/alerts", "/market", "/", "/login", "/dashboard", "/owner", "/sla", "/legal", "/admin", "/clusters", "/clusters/{x}",
         "/rentals", "/rentals/{x}", "/deals", "/deals/{x}", "/pools", "/pools/{x}"]


def _spa(x: str | None = None):
    index = DIST / "index.html"
    if not index.exists():
        raise HTTPException(503, "Frontend not built. Run: cd frontend && npm install && npm run build")
    return FileResponse(index)


for _path in PAGES:
    app.add_api_route(_path, _spa, methods=["GET"], include_in_schema=False)


@app.get("/favicon.svg", include_in_schema=False)
@app.get("/robots.txt", include_in_schema=False)
def public_file(request: Request):
    p = DIST / request.url.path.lstrip("/")
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "public, max-age=86400"})


from starlette.exceptions import HTTPException as _StarletteHTTP


@app.exception_handler(_StarletteHTTP)
async def _not_found_page(request: Request, exc: _StarletteHTTP):
    """Unknown pages get the app's own 'page not found' screen (status 404); API errors stay JSON."""
    if exc.status_code == 404 and request.method == "GET" and not request.url.path.startswith("/api/") \
            and "text/html" in request.headers.get("accept", "") and (DIST / "index.html").exists():
        return FileResponse(DIST / "index.html", status_code=404)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))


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
    key = f"{body.username.lower()}|{_client_ip(request) or '-'}"   # real client IP behind Render's proxy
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
            "by_task": s["by_task"], "live": not CLIENT.is_mock,
            "ai_model": "mock" if CLIENT.is_mock else getattr(CLIENT, "model", "?")}


SORT_KEYS = {
    "id": lambda r, m: r["id"], "model": lambda r, m: r["model"],
    "region": lambda r, m: r["region"], "age": lambda r, m: r["age_months"],
    "health": lambda r, m: (r["score"] is None, r["score"] or 0),
    "verdict": lambda r, m: RANK.get(r["verdict"], 9),
    "last": lambda r, m: r[m]["last"], "change": lambda r, m: r[m]["change_pct"],
    "high": lambda r, m: r[m]["high"], "low": lambda r, m: r[m]["low"],
}


def _public_row(r: dict, mode: str) -> dict:
    lvl = eff_level(GPUS[r["id"]]["gpu"]) if r["id"] in GPUS else r.get("level")
    return {k: v for k, v in r.items() if k not in ("spark_rent", "spark_buy", "rent", "buy")} | \
        {"price": r[mode], "spark": r[f"spark_{mode}"], "level": lvl}


@app.get("/api/listings")
def listings(verdict: str = "", max_risk: str = "", fit_for: str = "", model: str = "",
             mode: str = "rent", sort: str = "health", dir: str = "desc",
             limit: int = 100, offset: int = 0, real: bool = False, min_level: int = -1, scope: str = "verified"):
    mode = "buy" if mode == "buy" else "rent"
    rows = _scoped_rows("verified" if real else scope)
    if min_level >= 0:
        rows = [r for r in rows if (eff_level(GPUS[r["id"]]["gpu"]) or 0) >= min_level and not r["synthetic"]]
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


def _rental_owner_rules(r: dict) -> list[Rule]:
    """Every owner's security rules for every GPU in the rental apply; the strictest wins."""
    seen, out = set(), []
    for gid in json.loads(r["gpu_ids"]) or [r["gpu_id"]]:
        for rule in _owner_rules(gid):
            key = json.dumps(rule.model_dump(exclude={"id", "party", "source_text", "note"}), sort_keys=True)
            if key not in seen:
                seen.add(key)
                out.append(rule.model_copy(update={"id": f"owner-{len(out) + 1}"}))
    return out


def _rental_scope(r: dict) -> Scope:
    """What a renter may open on a multi-GPU rental: the tightest of all the owners' limits."""
    from .rules import _ports_intersect, format_ports, parse_ports
    scopes = [_scope(g) for g in (json.loads(r["gpu_ids"]) or [r["gpu_id"]])]
    ports = parse_ports(scopes[0].inbound_ports)
    for sc in scopes[1:]:
        ports = _ports_intersect(ports, parse_ports(sc.inbound_ports))
    protos = [p for p in scopes[0].protocols if all(p in sc.protocols for sc in scopes)] or ["tcp"]
    return Scope(inbound_ports=format_ports(ports) if ports else "1", protocols=protos,
                 require_specific_source=any(sc.require_specific_source for sc in scopes),
                 min_prefix=max(sc.min_prefix for sc in scopes),
                 renter_may_change_outbound=all(sc.renter_may_change_outbound for sc in scopes))


def _scope(gid: str) -> Scope:
    return Scope(**json.loads(_policy_row(gid)["scope"]))


@app.get("/api/gpus/{gid}")
def gpu_detail(gid: str):
    x = _gpu(gid)
    g = x["gpu"]
    return {"id": gid, "model": g["model"], "age_months": g["age_months"], "market": prices.market(g["model"]),
            "power_on_hours": g["power_on_hours"], "listing": g["listing"], "sla_id": g["sla_id"],
            "sla_text": g["sla_text"], "days": g["days"], "events": g["events"],
            "report": x["report"], "report_source": "ember-or-mock" if not g.get("synthetic", True) else SOURCE,
            "synthetic": g.get("synthetic", True), "not_measured": g.get("not_measured", []),
            "collected": g.get("collected"), "series": x["series"], "verification": g.get("verification"),
            "protection": None if g.get("synthetic", True) else protection_state(_agent_of_gpu(gid)),
            "listing_checks": listing_checks(gid),
            "stats": {m: stats(s) for m, s in x["series"].items()},
            "renter_scope": _scope(gid).model_dump()}


# ---------------- ownership, availability ----------------

def _apply_ownership():
    for o in STORE.q("SELECT gpu_id, owner_ref FROM ownership"):
        if o["gpu_id"] in GPUS:
            x = GPUS[o["gpu_id"]]
            x["gpu"]["listing"]["owner"] = o["owner_ref"]
            for r in ROWS:
                if r["id"] == o["gpu_id"]:
                    r["owner"] = o["owner_ref"]


_apply_ownership()
ACTIVE_RENTAL = ("awaiting_sla", "active")


def busy_gpus() -> dict[str, str]:
    """GPU id -> why it is not available (active/pending rental, or reserved by an open deal)."""
    busy = {}
    for r in STORE.q("SELECT id, gpu_ids, status FROM rentals WHERE status IN ('awaiting_sla','active')"):
        for g in json.loads(r["gpu_ids"]):
            busy[g] = f"rented ({r['id']})"
    for d in STORE.q("SELECT id, body FROM deals WHERE status IN (%s)" % ",".join("?" * len(DEAL_OPEN)), tuple(DEAL_OPEN)):
        for g in json.loads(d["body"])["gpu_ids"]:
            busy[g] = f"reserved by deal {d['id']}"
    return busy


def placement(g: dict) -> dict:
    """site -> fabric -> node. Cluster GPUs share their cluster's fabric; agent GPUs use the machine (agent) as node."""
    lst = g["listing"]
    c = g.get("cluster")
    if c:
        return {"site": f"{lst['owner']}:{lst['region']}", "fabric": c["id"], "node": f"{c['id']}-{c['node']}"}
    v = g.get("verification") or {}
    if v.get("agent_id"):
        m = g.get("placement_meta") or {}
        return {"site": m.get("site") or f"{lst['owner']}:{lst['region']}", "fabric": m.get("fabric") or None, "node": v["agent_id"]}
    return {"site": f"{lst['owner']}:{lst['region']}", "fabric": None, "node": g["id"]}


def plan_gpu(gid: str, busy: dict) -> PlanGpu:
    x = GPUS[gid]
    g, rep = x["gpu"], x["report"]
    pl = placement(g)
    return PlanGpu(id=gid, owner=g["listing"]["owner"], model=g["model"], verdict=rep["verdict"] if rep else None,
                   score=rep["score"] if rep else None, level=eff_level(g), synthetic=g.get("synthetic", True),
                   site=pl["site"], fabric=pl["fabric"], node=pl["node"], rate=x["series"]["rent"][-1],
                   price=x["series"]["buy"][-1], free=gid not in busy)


def _gpu_state(gid: str) -> dict:
    x = GPUS[gid]
    rep, g = x["report"], x["gpu"]
    return {"verdict": rep["verdict"] if rep else None, "score": rep["score"] if rep else None,
            "level": eff_level(g), "synthetic": g.get("synthetic", True)}


# ---------------- clusters ----------------

def _cluster(cid: str) -> dict:
    if cid not in CLUSTERS:
        raise HTTPException(404, "No such cluster.")
    return CLUSTERS[cid]


def _cluster_view(c: dict) -> dict:
    owned = {gid for n in c["nodes"] for gid in n["gpus"] if gid in GPUS and GPUS[gid]["gpu"]["listing"]["owner"] == c["owner"]}
    rep = cluster_report(c, {gid: GPUS[gid]["report"] for n in c["nodes"] for gid in n["gpus"] if gid in GPUS})
    busy = busy_gpus()
    for row in rep["gpu_rows"]:
        row["status"] = "sold" if row["id"] not in owned else ("busy" if row["id"] in busy else "available")
        row["level"] = _gpu_state(row["id"])["level"] if row["id"] in GPUS else None
    avail = [g for g in rep["gpu_rows"] if g["status"] == "available"]
    rent_rates = [GPUS[g["id"]]["series"]["rent"][-1] for g in avail]
    return {"id": c["id"], "name": c["name"], "model": c["model"], "owner": c["owner"], "region": c["region"],
            "synthetic": c.get("synthetic", True), "fabric": c["fabric"], "report": rep,
            "available": len(avail), "sold": sum(g["status"] == "sold" for g in rep["gpu_rows"]),
            "rent_per_gpu_hr": round(sum(rent_rates) / len(rent_rates), 2) if rent_rates else None,
            "buy_all_available": lot_price(rep, {g["id"]: GPUS[g["id"]]["series"]["buy"][-1] for g in avail}, [g["id"] for g in avail]),
            "listing": c.get("listing", {"for_rent": True, "for_sale": True})}


@app.get("/api/clusters")
def list_clusters():
    out = []
    for c in CLUSTERS.values():
        v = _cluster_view(c)
        r = v["report"]
        out.append({k: v[k] for k in ("id", "name", "model", "owner", "region", "synthetic", "available", "sold",
                                      "rent_per_gpu_hr", "buy_all_available", "listing")} |
                   {"verdict": r["verdict"], "score": r["score"], "gpus": r["gpus"], "nodes": r["nodes"],
                    "counts": r["counts"], "training_at_scale": r["training_at_scale"], "usable_gpus": r["usable_gpus"],
                    "fabric": c["fabric"]["kind"], "fabric_ratio": r["fabric_ratio"]})
    return sorted(out, key=lambda c: c["id"])


@app.get("/api/clusters/{cid}")
def cluster_detail(cid: str):
    c = _cluster(cid)
    return _cluster_view(c) | {"nodes": [{"id": n["id"], "gpus": n["gpus"], "fabric_days": n["fabric_days"]} for n in c["nodes"]]}


class ClusterIn(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    gpu_ids: list[str] = Field(min_length=2, max_length=512)
    fabric: str = Field(max_length=40)
    expected_busbw_gbps: float = Field(gt=0, le=1000)
    measured_busbw_gbps: float = Field(gt=0, le=1000)
    gpus_per_node: int = Field(8, ge=1, le=16)
    for_rent: bool = True
    for_sale: bool = False


@app.post("/api/owner/clusters")
def create_cluster(body: ClusterIn, user=Depends(need_owner)):
    """Group GPUs you own into a cluster listing. Fabric numbers are owner-stated until measured by an agent."""
    for gid in body.gpu_ids:
        _own(gid, user)
    in_use = {g for c in CLUSTERS.values() for n in c["nodes"] for g in n["gpus"]}
    if in_use & set(body.gpu_ids):
        raise HTTPException(409, "Some GPUs are already in a cluster.")
    cid = "cu-" + uuid.uuid4().hex[:8]
    ids = list(dict.fromkeys(body.gpu_ids))
    nodes = [{"id": f"n{i // body.gpus_per_node + 1}", "gpus": ids[i:i + body.gpus_per_node],
              "fabric_days": [{"d": d, "link_errors": 0, "link_flaps": 0, "pfc_pause_per_min": 0,
                               "ecn_marks_per_min": 0, "drops": 0} for d in range(1, 8)]}
             for i in range(0, len(ids), body.gpus_per_node)]
    c = {"id": cid, "name": body.name, "model": GPUS[ids[0]]["gpu"]["model"], "owner": user["owner_ref"],
         "region": GPUS[ids[0]]["gpu"]["listing"]["region"], "nodes": nodes, "synthetic": all(GPUS[g]["gpu"].get("synthetic", True) for g in ids),
         "fabric": {"kind": body.fabric, "expected_busbw_gbps": body.expected_busbw_gbps,
                    "measured_busbw_gbps": body.measured_busbw_gbps, "test": "stated by owner, not measured"},
         "listing": {"for_rent": body.for_rent, "for_sale": body.for_sale}}
    CLUSTERS[cid] = c
    STORE.append_doc("cluster", cid, c)
    STORE.audit(user["id"], "cluster_create", cluster=cid, gpus=len(ids))
    return cluster_detail(cid)


# ---------------- rentals: lifecycle ----------------

class RentIn(BaseModel):
    hours: int = Field(24, ge=1, le=24 * 90)


class ClusterRentIn(RentIn):
    count: int = Field(8, ge=1, le=512)


def _create_rental(user: dict, gpu_ids: list[str], hours: int, cluster_id: str | None, pool: dict | None = None) -> dict:
    owners = {GPUS[g]["gpu"]["listing"]["owner"] for g in gpu_ids}
    if len(owners) != 1 and not pool:
        raise HTTPException(409, "GPUs from several owners can only be rented through a signed pool.")
    if pool:
        owners = {pool["manager_ref"]}   # the manager signs the SLA for the pool, as the pool agreement allows
    with LOCK:
        busy = busy_gpus()
        taken = [g for g in gpu_ids if g in busy]
        if taken:
            raise HTTPException(409, f"{taken[0]} is not available: {busy[taken[0]]}.")
        rate = round(sum(GPUS[g]["series"]["rent"][-1] for g in gpu_ids), 2)  # $/hr for the whole set
        rid = "rent-" + uuid.uuid4().hex[:10]
        owner = owners.pop()
        STORE.q("INSERT INTO rentals(id,gpu_id,owner_ref,renter_id,hours,rate,total,created,gpu_ids,cluster_id,status,pool_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, gpu_ids[0], owner, user["id"], hours, rate, round(rate * hours, 2), time.time(),
                 json.dumps(gpu_ids), cluster_id, "awaiting_sla", pool["id"] if pool else None))
    t = draft_terms(GPUS[gpu_ids[0]]["gpu"])
    sid = "sla-" + uuid.uuid4().hex[:10]
    STORE.q("INSERT INTO slas(id,rental_id,gpu_id,owner_ref,renter_id,terms,terms_hash,status,created) VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, rid, gpu_ids[0], owner, user["id"], t.model_dump_json(), terms_hash(t), "draft", time.time()))
    STORE.audit(user["id"], "rent", rental=rid, gpus=len(gpu_ids), cluster=cluster_id, hours=hours, sla=sid)
    auto_readiness("rental", rid, "rent", trigger="rental created")
    return _rental_out(_rental(rid, user), user)


@app.post("/api/gpus/{gid}/rent")
def rent(gid: str, body: RentIn, user=Depends(need("renter"))):
    _require_listed(gid, "rent")
    return _create_rental(user, [gid], body.hours, None)


@app.post("/api/clusters/{cid}/rent")
def rent_cluster(cid: str, body: ClusterRentIn, user=Depends(need("renter"))):
    v = _cluster_view(_cluster(cid))
    if not v["listing"].get("for_rent", True):
        raise HTTPException(409, "This cluster is not offered for rent.")
    picked = pick_gpus(v["report"], body.count, set(busy_gpus()) | {g["id"] for g in v["report"]["gpu_rows"] if g["status"] == "sold"})
    if len(picked) < body.count:
        raise HTTPException(409, f"Only {len(picked)} healthy GPUs are free in this cluster right now.")
    return _create_rental(user, picked, body.hours, cid)


def _policy_hash(rules: list[dict]) -> str:
    return hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()


def _is_pool_member(pool_id: str | None, user: dict) -> bool:
    return bool(pool_id and user.get("owner_ref") and STORE.q(
        "SELECT 1 FROM pool_members WHERE pool_id=? AND owner_ref=?", (pool_id, user["owner_ref"]), one=True))


def _rental(rid: str, user: dict) -> dict:
    r = STORE.q("SELECT * FROM rentals WHERE id=?", (rid,), one=True)
    if not r:
        raise HTTPException(404, "No such rental.")
    if not (user["role"] == "admin" or r["renter_id"] == user["id"] or r["owner_ref"] == user["owner_ref"]
            or _is_pool_member(r.get("pool_id"), user)):
        raise HTTPException(404, "No such rental.")  # do not reveal other people's rentals
    return r


def _usage(r: dict) -> dict:
    now = time.time()
    if r["status"] == "active" and r["activated"]:
        used = min(r["hours"], (now - r["activated"]) / 3600)
    elif r["status"] == "ended" and r["activated"]:
        used = min(r["hours"], ((r["ended"] or now) - r["activated"]) / 3600)
    else:
        used = 0.0
    return {"hours_used": round(used, 3), "hours_left": round(max(0, r["hours"] - used), 3) if r["status"] == "active" else 0,
            "cost_so_far": round(used * r["rate"], 2),
            "ends_at": (r["activated"] + r["hours"] * 3600) if r["activated"] and r["status"] == "active" else None}


def _rental_out(r: dict, viewer: dict | None = None) -> dict:
    renter = STORE.get_user(r["renter_id"])
    sla = STORE.q("SELECT id,status,last_check FROM slas WHERE rental_id=?", (r["id"],), one=True)
    gids = json.loads(r["gpu_ids"]) or [r["gpu_id"]]
    is_renter = viewer is not None and viewer["id"] == r["renter_id"]
    keys = json.loads(r["ssh_keys"])
    access = None
    real = json.loads(r["access"]) if r.get("access") else None
    if r["status"] == "active" and (is_renter or (viewer and viewer["role"] == "admin")):
        if real and real.get("status") == "provisioned":
            port = f" -p {real['port']}" if real.get("port") and int(real["port"]) != 22 else ""
            access = {"ssh": f"ssh{port} {real['user']}@{real['host']}", "jupyter": None, "real": True,
                      "ssh_keys": [{"fingerprint": k["fingerprint"], "comment": k["comment"]} for k in keys],
                      "note": f"Real access set up by the owner's machine at {time.strftime('%H:%M', time.localtime(real['time']))}. "
                              "Log in with the private key that matches the public key you added. It is removed when the rental ends."}
        else:
            access = {"ssh": None, "jupyter": None, "real": False,
                      "ssh_keys": [{"fingerprint": k["fingerprint"], "comment": k["comment"]} for k in keys],
                      "note": ("Add your SSH public key; " if not keys else "") +
                              ("The owner's machine has not set up your access yet (it checks in every ~20 s)." if not real
                               else f"The owner's machine reported a problem: {real.get('detail', 'unknown')}")}
    inc = STORE.q("SELECT * FROM incidents WHERE rental_id=? ORDER BY opened DESC", (r["id"],))
    last = json.loads(sla["last_check"]) if sla and sla["last_check"] else None
    nt = json.loads(r["network_test"]) if r["network_test"] else None
    return {"id": r["id"], "gpu": gids[0], "gpu_ids": gids, "cluster_id": r["cluster_id"], "owner": r["owner_ref"],
            "renter": renter["username"] if renter else "?", "hours": r["hours"], "rate_per_hr": r["rate"],
            "total_usd": r["total"], "created": r["created"], "activated": r["activated"], "ended": r["ended"],
            "end_reason": r["end_reason"], "state": r["status"], "usage": _usage(r),
            "gpus": [{"id": g, "model": GPUS[g]["gpu"]["model"], **_gpu_state(g)} for g in gids if g in GPUS],
            "renter_rules": json.loads(r["renter_rules"]), "renter_text": r["renter_text"],
            "sla": {"id": sla["id"], "status": sla["status"], "compliance": last["result"]["status"] if last else None,
                    "credit_pct": last["result"]["credit_pct"] if last else None} if sla else None,
            "access": access, "incidents": [_incident_out(i, r) for i in inc],
            "network_test": {k: nt[k] for k in ("mode", "ok", "passed", "total", "time") if k in nt} if nt else None,
            "status": "mock rental: no payment, no real access"}


@app.get("/api/rentals")
def my_rentals(user=Depends(need())):
    if user["role"] == "admin":
        rows = STORE.q("SELECT * FROM rentals ORDER BY created DESC LIMIT 200")
    else:
        rows = STORE.q("SELECT * FROM rentals WHERE renter_id=? OR owner_ref=? ORDER BY created DESC",
                       (user["id"], user["owner_ref"] or "-"))
    return [_rental_out(r, user) for r in rows]


@app.get("/api/rentals/{rid}")
def rental(rid: str, user=Depends(need())):
    return _rental_out(_rental(rid, user), user)


SSH_KEY = __import__("re").compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)) ([A-Za-z0-9+/]{40,}={0,3})( [\x20-\x7e]{0,100})?$")


class SshKeyIn(BaseModel):
    key: str = Field(max_length=2000)


@app.post("/api/rentals/{rid}/ssh-keys")
def add_ssh_key(rid: str, body: SshKeyIn, user=Depends(need("renter"))):
    r = _rental(rid, user)
    if r["renter_id"] != user["id"]:
        raise HTTPException(403, "Only the renter can add keys.")
    m = SSH_KEY.match(body.key.strip())
    if not m:
        raise HTTPException(422, "That is not an SSH public key. Paste the contents of ~/.ssh/id_ed25519.pub.")
    try:
        raw = base64.b64decode(m.group(3), validate=True)
    except ValueError:
        raise HTTPException(422, "The key data is not valid base64.")
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
    keys = json.loads(r["ssh_keys"])
    if len(keys) >= 5:
        raise HTTPException(409, "At most 5 keys per rental.")
    if any(k["fingerprint"] == fp for k in keys):
        raise HTTPException(409, "That key is already added.")
    keys.append({"fingerprint": fp, "type": m.group(1), "comment": (m.group(4) or "").strip()[:60], "key": body.key.strip()})
    STORE.q("UPDATE rentals SET ssh_keys=? WHERE id=?", (json.dumps(keys), rid))
    STORE.audit(user["id"], "ssh_key_add", rental=rid, fingerprint=fp)
    return _rental_out(_rental(rid, user), user)


class HoursIn(BaseModel):
    hours: int = Field(ge=1, le=24 * 30)


@app.post("/api/rentals/{rid}/extend")
def extend(rid: str, body: HoursIn, user=Depends(need("renter"))):
    r = _rental(rid, user)
    if r["renter_id"] != user["id"] or r["status"] != "active":
        raise HTTPException(409, "Only an active rental can be extended, by its renter.")
    hours = r["hours"] + body.hours
    STORE.q("UPDATE rentals SET hours=?, total=? WHERE id=?", (hours, round(r["rate"] * hours, 2), rid))
    STORE.audit(user["id"], "rental_extend", rental=rid, hours=body.hours)
    return _rental_out(_rental(rid, user), user)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


def _book_rental(r: dict, amount: float):
    """Revenue goes to each GPU's owner by that GPU's rate; a pool manager takes the agreed fee."""
    gids = json.loads(r["gpu_ids"]) or [r["gpu_id"]]
    pool = STORE.q("SELECT * FROM pools WHERE id=?", (r["pool_id"],), one=True) if r.get("pool_id") else None
    fee = PoolTerms(**json.loads(pool["terms"])).manager_fee_pct if pool else 0
    split = split_revenue(amount, gids, {g: GPUS[g]["gpu"]["listing"]["owner"] for g in gids if g in GPUS},
                          {g: GPUS[g]["series"]["rent"][-1] for g in gids if g in GPUS},
                          manager=pool["manager_ref"] if pool else None, fee_pct=fee)
    for owner, amt in split.items():
        STORE.q("INSERT INTO ledger(time,ref,owner_ref,amount,kind,note) VALUES(?,?,?,?,?,?)",
                (time.time(), r["id"], owner, amt, "rental", f"{len(gids)} GPU(s)" + (f", pool {pool['id']}" if pool else "")))
    return split


@app.post("/api/rentals/{rid}/end")
def end_rental(rid: str, body: ReasonIn, user=Depends(need())):
    r = _rental(rid, user)
    if r["status"] not in ACTIVE_RENTAL:
        raise HTTPException(409, "This rental has already ended.")
    who = "renter" if r["renter_id"] == user["id"] else "owner" if r["owner_ref"] == user["owner_ref"] else "admin"
    now = time.time()
    used = min(r["hours"], (now - r["activated"]) / 3600) if r["activated"] else 0
    STORE.q("UPDATE rentals SET status='ended', ended=?, end_reason=?, total=? WHERE id=?",
            (now, f"{who}: {body.reason}", round(used * r["rate"], 2), rid))
    owed = round(used * r["rate"], 2)
    split = _book_rental(r, owed)
    pay = STORE.q("SELECT * FROM payments WHERE kind='rental' AND ref=? AND status='paid'", (rid,), one=True)
    if pay and pay["amount"] - owed > 0.5:
        _refund_payment("rental", rid, round(pay["amount"] - owed, 2), "unused rental time")
    _release_payments("rental", rid, split)
    STORE.audit(user["id"], "rental_end", rental=rid, by=who, reason=body.reason)
    return _rental_out(_rental(rid, user), user)


def _incident_out(i: dict, r: dict) -> dict:
    sla = STORE.q("SELECT terms FROM slas WHERE rental_id=?", (r["id"],), one=True)
    limit_h = json.loads(sla["terms"])["response_hours"] if sla else 24
    deadline = i["opened"] + limit_h * 3600
    answered = i["acknowledged"] or time.time()
    return {"id": i["id"], "opened": i["opened"], "text": i["text"], "acknowledged": i["acknowledged"],
            "resolved": i["resolved"], "owner_note": i["owner_note"], "response_deadline": deadline,
            "late": answered > deadline, "status": "resolved" if i["resolved"] else "acknowledged" if i["acknowledged"] else "open"}


@app.post("/api/rentals/{rid}/incidents")
def open_incident(rid: str, body: ReasonIn, user=Depends(need("renter"))):
    r = _rental(rid, user)
    if r["renter_id"] != user["id"] or r["status"] != "active":
        raise HTTPException(409, "Problems can be reported on an active rental by its renter.")
    iid = "inc-" + uuid.uuid4().hex[:8]
    STORE.q("INSERT INTO incidents(id,rental_id,opened_by,opened,text) VALUES(?,?,?,?,?)", (iid, rid, user["id"], time.time(), body.reason))
    STORE.audit(user["id"], "incident_open", rental=rid, incident=iid)
    return _rental_out(_rental(rid, user), user)


class IncidentActIn(BaseModel):
    action: str
    note: str = Field("", max_length=500)


@app.post("/api/incidents/{iid}")
def act_incident(iid: str, body: IncidentActIn, user=Depends(need_owner)):
    i = STORE.q("SELECT * FROM incidents WHERE id=?", (iid,), one=True)
    if not i:
        raise HTTPException(404, "No such incident.")
    r = _rental(i["rental_id"], user)
    if r["owner_ref"] != user["owner_ref"] and user["role"] != "admin":
        raise HTTPException(404, "No such incident.")
    now = time.time()
    if body.action == "acknowledge" and not i["acknowledged"]:
        STORE.q("UPDATE incidents SET acknowledged=?, owner_note=? WHERE id=?", (now, body.note, iid))
    elif body.action == "resolve" and not i["resolved"]:
        STORE.q("UPDATE incidents SET acknowledged=COALESCE(acknowledged, ?), resolved=?, owner_note=? WHERE id=?", (now, now, body.note, iid))
    else:
        raise HTTPException(409, "Nothing to do.")
    STORE.audit(user["id"], f"incident_{body.action}", incident=iid)
    return _rental_out(_rental(r["id"], user), user)


@app.get("/api/network-test/targets")
def network_test_targets(user=Depends(need())):
    from . import nettest, nettest_vm
    return {"docker": nettest.docker_available(), "vm": nettest_vm.vms_ready()}


@app.post("/api/rentals/{rid}/network-test")
def network_test(rid: str, where: str = "auto", user=Depends(need())):
    """Apply this rental's effective rules and test them with real connections:
    where=vm     two real Ubuntu VMs (real kernel, real network, plus this server's host as an outside vantage)
    where=docker throwaway containers; where=auto picks vm when the VMs are running, else docker."""
    from . import nettest_vm
    r = _rental(rid, user)
    pol = effective_policy(_rental_owner_rules(r), [Rule(**x) for x in json.loads(r["renter_rules"])])
    try:
        if where == "vm" or (where == "auto" and nettest_vm.vms_ready()):
            if not _VM_LOCK.acquire(blocking=False):
                raise SandboxError("Another real-network test is running. Try again in a minute.")
            try:
                res = nettest_vm.run(pol["rules"])
            except nettest_vm.VmError as e:
                raise SandboxError(f"VM test failed: {e}")
            finally:
                _VM_LOCK.release()
        else:
            res = test_policy(pol["rules"])
        res["policy_hash"] = _policy_hash(pol["rules"])
    except SandboxError as e:
        raise HTTPException(409, str(e))
    res["time"] = time.time()
    STORE.q("UPDATE rentals SET network_test=? WHERE id=?", (json.dumps(res), rid))
    STORE.audit(user["id"], "network_test", rental=rid, mode=res["mode"], passed=res["passed"], total=res["total"])
    auto_readiness("rental", rid, "rent", trigger="network test")
    return res


@app.get("/api/rentals/{rid}/network-test")
def last_network_test(rid: str, user=Depends(need())):
    r = _rental(rid, user)
    return json.loads(r["network_test"]) if r["network_test"] else None


@app.get("/api/rentals/{rid}/nftables")
def nftables(rid: str, user=Depends(need())):
    r = _rental(rid, user)
    pol = effective_policy(_rental_owner_rules(r), [Rule(**x) for x in json.loads(r["renter_rules"])])
    return compile_nft(pol["rules"])


# ---------------- deals: buying and selling GPUs and clusters ----------------

class DealIn(BaseModel):
    gpu_id: str | None = None
    cluster_id: str | None = None
    pool_id: str | None = None
    selection: str = Field("available", pattern="^(available|healthy|count)$")
    count: int = Field(8, ge=1, le=512)
    offer: float | None = Field(None, gt=0, le=50_000_000)
    note: str = Field("", max_length=300)


def _deal_row(did: str) -> dict:
    d = STORE.q("SELECT * FROM deals WHERE id=?", (did,), one=True)
    if not d:
        raise HTTPException(404, "No such deal.")
    return d


def _deal_role(d: dict, user: dict) -> str:
    if user["role"] == "admin":
        return "admin"
    if d["buyer_id"] == user["id"]:
        return "buyer"
    sellers = json.loads(d["body"]).get("sellers") or [d["seller_ref"]]
    if user["owner_ref"] and (d["seller_ref"] == user["owner_ref"] or user["owner_ref"] in sellers):
        return "seller"
    raise HTTPException(404, "No such deal.")


def _deal_out(d: dict, user: dict) -> dict:
    body = json.loads(d["body"])
    buyer = STORE.get_user(d["buyer_id"])
    return body | {"buyer": buyer["username"] if buyer else "?", "you_are": _deal_role(d, user),
                   "gpus": [{"id": g, "model": GPUS[g]["gpu"]["model"], **_gpu_state(g)} for g in body["gpu_ids"] if g in GPUS],
                   "note": "Mock escrow and shipping: no money or hardware moves in this demo."}


def _save_deal(body: dict):
    STORE.q("INSERT INTO deals(id,seller_ref,buyer_id,status,body,created,updated) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, body=excluded.body, updated=excluded.updated",
            (body["id"], body["seller_ref"], body["buyer_id"], body["status"], json.dumps(body), body["created"], body["updated"]))


@app.post("/api/deals")
def make_offer(body: DealIn, user=Depends(need())):
    if user["role"] == "admin":
        raise HTTPException(403, "Admins cannot buy.")
    busy = busy_gpus()
    if body.cluster_id:
        v = _cluster_view(_cluster(body.cluster_id))
        if not v["listing"].get("for_sale", True):
            raise HTTPException(409, "This cluster is not for sale.")
        avail = [g for g in v["report"]["gpu_rows"] if g["status"] == "available" and g["id"] not in busy]
        if body.selection == "healthy":
            avail = [g for g in avail if g["verdict"] == "healthy"]
        ids = [g["id"] for g in avail] if body.selection != "count" else pick_gpus(v["report"], body.count, set(busy) | {g["id"] for g in v["report"]["gpu_rows"] if g["status"] != "available"})
        kind, seller = "cluster", v["owner"]
    elif body.pool_id:
        pool = _pool_row(body.pool_id)
        if pool["status"] != "active" or not json.loads(pool["listing"]).get("for_sale"):
            raise HTTPException(409, "This pool is not active or not for sale.")
        gs = [plan_gpu(g, busy) for g in _pool_gpu_ids(pool["id"]) if g in GPUS]
        if body.selection == "count":
            ids, _ = pool_allocate(gs, body.count)
        else:
            ids = [g.id for g in gs if g.free and (g.verdict == "healthy" if body.selection == "healthy" else g.verdict in ("healthy", "watch"))]
        kind, seller = "pool", pool["manager_ref"]
    elif body.gpu_id:
        _require_listed(body.gpu_id, "list")
        if body.gpu_id in busy:
            raise HTTPException(409, f"Not available: {busy[body.gpu_id]}.")
        ids, kind, seller = [body.gpu_id], "gpu", GPUS[body.gpu_id]["gpu"]["listing"]["owner"]
    else:
        raise HTTPException(422, "Choose a GPU or a cluster.")
    if not ids:
        raise HTTPException(409, "No GPUs match that selection right now.")
    if user["owner_ref"] and seller == user["owner_ref"]:
        raise HTTPException(409, "You already own these GPUs.")
    asking = round(sum(GPUS[g]["series"]["buy"][-1] for g in ids), 2)
    try:
        d = new_deal(deal_id="deal-" + uuid.uuid4().hex[:10], kind=kind, gpu_ids=ids, cluster_id=body.cluster_id,
                     seller_ref=seller, buyer_id=user["id"], asking=asking, offer=body.offer or asking, note=body.note)
    except DealError as e:
        raise HTTPException(422, str(e))
    d["pool_id"] = body.pool_id
    d["sellers"] = sorted({GPUS[g]["gpu"]["listing"]["owner"] for g in ids})
    d["accepted_by"] = []
    with LOCK:
        if set(ids) & set(busy_gpus()):
            raise HTTPException(409, "Someone else just reserved some of these GPUs.")
        _save_deal(d)
    STORE.audit(user["id"], "deal_offer", deal=d["id"], gpus=len(ids), offer=d["offer"])
    return _deal_out(_deal_row(d["id"]), user)


@app.post("/api/gpus/{gid}/buy")
def buy(gid: str, user=Depends(need())):
    """Kept for the single-GPU button: opens a deal at the asking price."""
    return make_offer(DealIn(gpu_id=gid), user)


@app.get("/api/deals")
def my_deals(user=Depends(need())):
    if user["role"] == "admin":
        rows = STORE.q("SELECT * FROM deals ORDER BY updated DESC LIMIT 200")
    else:
        rows = STORE.q("SELECT * FROM deals WHERE buyer_id=? OR seller_ref=? ORDER BY updated DESC", (user["id"], user["owner_ref"] or "-"))
    return [_deal_out(d, user) for d in rows]


@app.get("/api/deals/{did}")
def get_deal(did: str, user=Depends(need())):
    return _deal_out(_deal_row(did), user)


class DealActIn(BaseModel):
    action: str = Field(max_length=30)
    amount: float | None = Field(None, gt=0, le=50_000_000)
    note: str = Field("", max_length=300)


@app.post("/api/deals/{did}/act")
def act_deal(did: str, body: DealActIn, user=Depends(need())):
    row = _deal_row(did)
    role = _deal_role(row, user)
    d = json.loads(row["body"])
    sellers = d.get("sellers") or [d["seller_ref"]]
    if body.action == "fund_escrow" and payments.enabled():
        raise HTTPException(409, "Pay into escrow with Stripe: use the Pay button.")
    if role == "seller" and body.action == "counter" and user["owner_ref"] != d["seller_ref"]:
        raise HTTPException(409, "Only the pool manager can counter for the pool.")
    if role == "seller" and body.action == "accept" and len(sellers) > 1:
        # every member whose GPUs are in the sale must accept the price
        if user["owner_ref"] in d.get("accepted_by", []):
            raise HTTPException(409, "You already accepted.")
        d.setdefault("accepted_by", []).append(user["owner_ref"])
        if len(set(d["accepted_by"]) & set(sellers)) < len(sellers):
            d["history"].append({"time": time.time(), "by": "seller", "action": "accept",
                                 "note": f"{user['owner_ref']} accepted ({len(d['accepted_by'])} of {len(sellers)})"})
            d["updated"] = time.time()
            _save_deal(d)
            return _deal_out(_deal_row(did), user)
    try:
        d = deal_apply(d, body.action, role, amount=body.amount, note=body.note)
    except DealError as e:
        raise HTTPException(409, str(e))
    states = {g: _gpu_state(g) for g in d["gpu_ids"] if g in GPUS}
    crep = None
    if d["cluster_id"] and d["cluster_id"] in CLUSTERS:
        c = CLUSTERS[d["cluster_id"]]
        crep = cluster_report({**c, "nodes": [{**n, "gpus": [g for g in n["gpus"] if g in d["gpu_ids"]]} for n in c["nodes"]
                                               if any(g in d["gpu_ids"] for g in n["gpus"])]},
                              {g: GPUS[g]["report"] for g in d["gpu_ids"] if g in GPUS})
    if d["status"] == "accepted":
        # Inspection runs automatically the moment terms are agreed, and freezes a snapshot.
        ins = deal_inspect(states, crep)
        d["inspection"] = ins
        d["status"] = "inspected" if ins["ok"] else "inspection_failed"
        d["history"].append({"time": time.time(), "by": "system", "action": "inspect",
                             "note": "passed" if ins["ok"] else "; ".join(ins["problems"])[:300]})
    if body.action == "accept_delivery":
        chk = delivery_check(d["inspection"]["snapshot"], states)
        d["delivery"] = chk
        if not chk["ok"]:
            # Health got worse since inspection: do not complete; the buyer can dispute.
            d["status"] = "shipped"
            d["history"][-1]["note"] = "delivery check failed: " + ", ".join(w["gpu"] for w in chk["worse"])
            _save_deal(d)
            raise HTTPException(409, "Delivery check failed: health is worse than at inspection. Open a dispute instead.")
    if d["status"] == "completed":
        buyer_ref = STORE.ensure_owner_ref(d["buyer_id"])
        for g in d["gpu_ids"]:
            STORE.q("INSERT INTO ownership(gpu_id,owner_ref,since,deal_id) VALUES(?,?,?,?) "
                    "ON CONFLICT(gpu_id) DO UPDATE SET owner_ref=excluded.owner_ref, since=excluded.since, deal_id=excluded.deal_id",
                    (g, buyer_ref, time.time(), d["id"]))
        # proceeds to each seller by the asking value of their own GPUs (pool manager fee if a pool)
        pool = STORE.q("SELECT * FROM pools WHERE id=?", (d.get("pool_id"),), one=True) if d.get("pool_id") else None
        split = split_revenue(d["price"], d["gpu_ids"], {g: GPUS[g]["gpu"]["listing"]["owner"] for g in d["gpu_ids"]},
                              {g: GPUS[g]["series"]["buy"][-1] for g in d["gpu_ids"]},
                              manager=pool["manager_ref"] if pool else None,
                              fee_pct=PoolTerms(**json.loads(pool["terms"])).manager_fee_pct if pool else 0)
        for owner, amt in split.items():
            STORE.q("INSERT INTO ledger(time,ref,owner_ref,amount,kind,note) VALUES(?,?,?,?,?,?)",
                    (time.time(), d["id"], owner, amt, "sale", f"{len(d['gpu_ids'])} GPU(s)"))
        _remove_from_pools(d["gpu_ids"])
        _apply_ownership()
        _release_payments("deal", d["id"], split)
        d["history"].append({"time": time.time(), "by": "system", "action": "transfer", "note": f"{len(d['gpu_ids'])} GPU(s) now owned by the buyer"})
    if d["status"] == "refunded":
        _refund_payment("deal", d["id"], None, "dispute resolved for the buyer")
    _save_deal(d)
    STORE.audit(user["id"], f"deal_{body.action}", deal=did, status=d["status"])
    auto_readiness("deal", did, "buy", trigger=f"deal {body.action}")
    return _deal_out(_deal_row(did), user)


# ---------------- owner: renters and per-GPU usage ----------------

@app.get("/api/owner/renters")
def owner_renters(user=Depends(need_owner)):
    rows = STORE.q("SELECT * FROM rentals WHERE owner_ref=? ORDER BY created DESC", (user["owner_ref"],))
    by: dict[int, dict] = {}
    for r in rows:
        o = _rental_out(r, user)
        e = by.setdefault(r["renter_id"], {"renter": o["renter"], "rentals": [], "gpus": set(), "income": 0.0,
                                            "hours": 0.0, "open_incidents": 0, "late_incidents": 0})
        e["rentals"].append(o)
        e["gpus"].update(o["gpu_ids"])
        e["income"] += o["usage"]["cost_so_far"] if o["state"] != "awaiting_sla" else 0
        e["hours"] += o["usage"]["hours_used"] * len(o["gpu_ids"])
        e["open_incidents"] += sum(i["status"] != "resolved" for i in o["incidents"])
        e["late_incidents"] += sum(i["late"] for i in o["incidents"])
    return [{**e, "gpus": sorted(e["gpus"]), "income": round(e["income"], 2), "gpu_hours": round(e["hours"], 2),
             "active": sum(x["state"] == "active" for x in e["rentals"])} for e in by.values()]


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
    scope = _rental_scope(r)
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
    auto_readiness("rental", rid, "rent", trigger="renter rules changed")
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
_VM_LOCK = threading.Lock()


@app.get("/api/rentals/{rid}/policy")
def policy(rid: str, user=Depends(need())):
    r = _rental(rid, user)
    owner = _rental_owner_rules(r)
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
            "scope": _rental_scope(r).model_dump(), "applied": False,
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
def owner_gpus(user=Depends(need_owner)):
    out = []
    busy = busy_gpus()
    for r in ROWS:
        if r["owner"] != user["owner_ref"]:
            continue
        hist = [x for x in STORE.q("SELECT id, gpu_ids, status, renter_id, total FROM rentals WHERE owner_ref=?", (user["owner_ref"],))
                if r["id"] in json.loads(x["gpu_ids"])]
        cur = next((x for x in hist if x["status"] in ACTIVE_RENTAL), None)
        cu = STORE.get_user(cur["renter_id"]) if cur else None
        out.append(_public_row(r, "rent") | {
            "rentals": len(hist), "rental_income": round(sum(x["total"] / max(1, len(json.loads(x["gpu_ids"]))) for x in hist if x["status"] != "awaiting_sla"), 2),
            "current": {"rental": cur["id"], "renter": cu["username"] if cu else "?", "state": cur["status"]} if cur else None,
            "busy": busy.get(r["id"]), "cluster": (GPUS[r["id"]]["gpu"].get("cluster") or {}).get("id"),
            "listing_checks": listing_checks(r["id"])})
    return {"owner": user["owner_ref"], "gpus": out}


class OwnerPolicyIn(BaseModel):
    text: str | None = Field(None, max_length=1500)
    scope: Scope | None = None


@app.get("/api/owner/gpus/{gid}/policy")
def get_owner_policy(gid: str, user=Depends(need_owner)):
    _own(gid, user)
    row = _policy_row(gid)
    changes = STORE.q("SELECT time,party,text,result FROM rule_changes WHERE gpu_id=? ORDER BY time DESC LIMIT 50", (gid,))
    return {"owner_rules": json.loads(row["owner_rules"]), "owner_text": row["owner_text"],
            "scope": json.loads(row["scope"]), "version": row["version"], "changes": changes,
            "preview": render_preview(effective_policy(_owner_rules(gid), []))}


@app.post("/api/owner/gpus/{gid}/policy")
def set_owner_policy(gid: str, body: OwnerPolicyIn, user=Depends(need_owner)):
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
    site: str = Field("", max_length=60)      # e.g. "austin-dc1"
    fabric: str = Field("", max_length=60)    # e.g. "ib-pod-3": machines on one fabric can train together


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
            "gpu_ids": gids, "level": (eff_level(gpus[0]) if gpus else 0) or 0, "verification": ver,
            "challenge": json.loads(a["challenge"]) if a["challenge"] else None, "meta": json.loads(a["meta"]),
            "attestation": attest.current(STORE, a["agent_id"]), "protection": protection_state(a),
            "capabilities": json.loads(a["capabilities"]) if a.get("capabilities") else None,
            "platform": dict(zip(("block", "review"), _platform_flags(a))),
            "network": (json.loads(a["ip_check"]) if a.get("ip_check") else {}).get("result")}


@app.get("/api/agent/download")
def agent_download():
    return FileResponse(ROOT / "gpuproof" / "agentkit.py", media_type="text/x-python",
                        filename="gpuproof_agent.py")


@app.get("/api/ingest/formats")
def ingest_format_list():
    return ingest_formats()


@app.post("/api/owner/agents")
def enroll(body: EnrollIn, user=Depends(need_owner)):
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
def list_agents(user=Depends(need_owner)):
    rows = STORE.q("SELECT * FROM agents WHERE owner_ref=? ORDER BY created DESC", (user["owner_ref"],))
    return [_agent_out(a) for a in rows]


def _rebuild_agent_gpus(a: dict) -> list[dict]:
    """Rebuild this agent's GPU records from every accepted batch, with verification attached."""
    batches = STORE.docs("batch", a["agent_id"])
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
        g["placement_meta"] = {"site": meta.get("site") or "", "fabric": meta.get("fabric") or ""}
        lvl = verify_level(True, all(b.get("live") for b in batches), checks, challenge)
        att = attest.current(STORE, a["agent_id"])
        g["verification"] = {"level": 4 if att and lvl >= 2 else lvl, "base_level": lvl,
                             "attested_until": att["expires"] if att and lvl >= 2 else None,
                             "attestation_id": att["id"] if att else None,
                             "text": LEVEL_TEXT[4 if att and lvl >= 2 else lvl], "agent_id": a["agent_id"],
                             "batches": len(batches), "chain_ok": True, "checks": checks,
                             "challenge": challenge, "first": batches[0]["created"], "last": batches[-1]["created"]}
        STORE.append_doc("real_gpu", g["id"], g)
        old = GPUS.get(g["id"])
        same_data = old and old["gpu"].get("days") == g["days"]
        add_gpu(g, old["report"] if same_data else None)  # new data -> old report no longer applies
        out.append(g)
    STORE.q("UPDATE agents SET gpu_ids=? WHERE agent_id=?", (json.dumps([g["id"] for g in out]), a["agent_id"]))
    return out


class BatchFileIn(BaseModel):
    text: str = Field(max_length=6_000_000)


@app.post("/api/owner/agents/{aid}/batches")
def upload_batches(aid: str, body: BatchFileIn, user=Depends(need_owner)):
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
    for b in r["accepted"]:
        STORE.append_doc("batch", aid, b)
    STORE.q("UPDATE agents SET last_seq=?, last_hash=? WHERE agent_id=?", (r["last_seq"], r["last_hash"], aid))
    gpus = _rebuild_agent_gpus(_agent(aid, user))
    STORE.audit(user["id"], "agent_batches", agent=aid, accepted=len(r["accepted"]), gpus=[g["id"] for g in gpus])
    return {**report, "accepted": len(r["accepted"]),
            "gpus": [{"id": g["id"], "model": g["model"], "level": g["verification"]["level"],
                      "checks": g["verification"]["checks"]} for g in gpus]}


@app.post("/api/owner/agents/{aid}/challenge")
def new_challenge(aid: str, user=Depends(need_owner)):
    _agent(aid, user)
    STORE.audit(user["id"], "challenge_issued", agent=aid)
    return issue_challenge(aid, DATA)


class ChallengeResultIn(BaseModel):
    result: dict


@app.post("/api/owner/agents/{aid}/challenge-result")
def challenge_result(aid: str, body: ChallengeResultIn, user=Depends(need_owner)):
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


# ---------------- hardware attestation (level 4) ----------------

@app.post("/api/owner/agents/{aid}/attest/challenge")
def attest_challenge(aid: str, user=Depends(need_owner)):
    _agent(aid, user)
    STORE.audit(user["id"], "attest_challenge", agent=aid)
    return attest.issue_nonce(STORE, aid)


class AttestIn(BaseModel):
    bundle: dict


@app.post("/api/owner/agents/{aid}/attest")
def attest_upload(aid: str, body: AttestIn, user=Depends(need_owner)):
    a = _agent(aid, user)
    if len(json.dumps(body.bundle)) > 400_000:
        raise HTTPException(413, "Attestation bundle too large.")
    res = attest.appraise_bundle(body.bundle, agent=a, store=STORE, data_dir=DATA, deps=ATTEST_DEPS)
    if res["level4"]:
        _rebuild_agent_gpus(_agent(aid, user))
    STORE.audit(user["id"], "attest", agent=aid, level4=res["level4"], result=res["id"])
    return res


@app.get("/api/attestation/public-key")
def attest_public_key():
    """Anyone can check a GPUProof attestation result offline with this Ed25519 key."""
    return {"alg": "Ed25519", "public_key": attest.public_key_b64(DATA)}


@app.get("/api/attestations/{att_id}")
def attest_result(att_id: str):
    row = STORE.q("SELECT body FROM attestations WHERE id=?", (att_id,), one=True)
    if not row:
        raise HTTPException(404, "No such attestation.")
    return json.loads(row["body"])


class MeasurementIn(BaseModel):
    value: str = Field(min_length=96, max_length=800, pattern=r"^(tdx:)?[0-9a-f:]+$")
    kind: str = Field(pattern="^(snp|tdx)$")
    label: str = Field(min_length=3, max_length=80)


@app.get("/api/admin/measurements")
def list_measurements(user=Depends(need("admin"))):
    return STORE.q("SELECT * FROM approved_measurements ORDER BY added DESC")


@app.post("/api/admin/measurements")
def add_measurement(body: MeasurementIn, user=Depends(need("admin"))):
    STORE.q("INSERT OR REPLACE INTO approved_measurements VALUES(?,?,?,?,?)", (body.value, body.kind, body.label, user["id"], time.time()))
    STORE.audit(user["id"], "measurement_approve", kind=body.kind, label=body.label)
    return list_measurements(user)


@app.post("/api/owner/gpus/{gid}/check")
def health_check(gid: str, user=Depends(need_owner)):
    """One health check on demand (Ember only when live mode is on)."""
    x = _own(gid, user)
    try:
        rep = analyze_one(CLIENT, x["gpu"], second_opinion=False)
    except BudgetExceeded as e:
        _model_error(e)
    except LLMError as e:
        raise HTTPException(503, str(e))
    STORE.append_doc("report", gid, {"id": gid, "status": "ok", "report": rep})
    add_gpu(x["gpu"], rep)
    STORE.audit(user["id"], "health_check", gpu=gid, verdict=rep["verdict"], source=rep["model_source"])
    return rep


@app.get("/api/owner/earnings")
def earnings(gid: str, months: int = 12, utilization: float = 0.6, kwh_price: float = 0.14,
             fee_pct: float = 10.0, user=Depends(need_owner)):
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
            "renter": renter["username"] if renter else "?", "terms": Terms(**json.loads(s["terms"])).model_dump(),   # older SLAs get the new fields' defaults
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
def edit_terms(sid: str, body: TermsIn, user=Depends(need())):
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
def sign(sid: str, body: SignIn, user=Depends(need())):
    s = _sla(sid, user)
    if not body.agree:
        raise HTTPException(422, "Tick the box to agree to these terms.")
    if body.terms_hash != s["terms_hash"]:
        raise HTTPException(409, "The terms changed since you loaded them. Reload and read them again.")
    if user["owner_ref"] and s["owner_ref"] == user["owner_ref"]:
        col = "owner_signed"
    elif s["renter_id"] == user["id"]:
        col = "renter_signed"
    else:
        raise HTTPException(403, "Only the owner or renter of this rental can sign.")
    STORE.q(f"UPDATE slas SET {col}=? WHERE id=?", (time.time(), sid))
    s = _sla(sid, user)
    if s["owner_signed"] and s["renter_signed"]:
        STORE.q("UPDATE slas SET status='active' WHERE id=?", (sid,))
        # Both signed: the rental starts and the renter gets access.
        _maybe_activate(s["rental_id"])
        auto_readiness("rental", s["rental_id"], "rent", trigger="SLA signed, rental active")
    elif s["status"] == "draft":
        STORE.q("UPDATE slas SET status='proposed' WHERE id=?", (sid,))
    STORE.audit(user["id"], "sla_sign", sla=sid, hash=body.terms_hash, as_=col.split("_")[0])
    return _sla_out(_sla(sid, user))


@app.post("/api/slas/{sid}/check")
def check_sla(sid: str, user=Depends(need())):
    """Code decides breaches; the model explains. Cached per terms + data, so repeats are free."""
    s = _sla(sid, user)
    x = _gpu(s["gpu_id"])
    t = Terms(**json.loads(s["terms"]))
    dt = _rental_downtime(s["rental_id"])
    result = sla_check(t, x["gpu"], downtime=dt)
    key = hashlib.sha256((s["terms_hash"] + json.dumps(x["gpu"]["days"]) + json.dumps(x["gpu"]["events"]) + json.dumps(dt)).encode()).hexdigest()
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


# ---------------- pools: several owners, one listing ----------------

def _pool_row(pid: str) -> dict:
    p = STORE.q("SELECT * FROM pools WHERE id=?", (pid,), one=True)
    if not p:
        raise HTTPException(404, "No such pool.")
    return p


def _pool_members(pid: str) -> list[dict]:
    return STORE.q("SELECT * FROM pool_members WHERE pool_id=? ORDER BY invited", (pid,))


def _pool_gpu_ids(pid: str) -> list[str]:
    return [g for m in _pool_members(pid) for g in json.loads(m["gpu_ids"])]


def _pool_current_hash(pid: str) -> str:
    p = _pool_row(pid)
    return pool_hash(json.loads(p["terms"]), {m["owner_ref"]: json.loads(m["gpu_ids"]) for m in _pool_members(pid)})


def _pool_refresh_status(pid: str):
    h = _pool_current_hash(pid)
    ms = _pool_members(pid)
    active = bool(_pool_gpu_ids(pid)) and all(m["signed_hash"] == h for m in ms)
    STORE.q("UPDATE pools SET status=? WHERE id=?", ("active" if active else "forming", pid))


def _remove_from_pools(gpu_ids: list[str]):
    gone = set(gpu_ids)
    for m in STORE.q("SELECT * FROM pool_members"):
        ids = json.loads(m["gpu_ids"])
        if gone & set(ids):
            STORE.q("UPDATE pool_members SET gpu_ids=? WHERE pool_id=? AND owner_ref=?",
                    (json.dumps([g for g in ids if g not in gone]), m["pool_id"], m["owner_ref"]))
            _pool_refresh_status(m["pool_id"])


def _pool_view(pid: str, user: dict | None) -> dict:
    p = _pool_row(pid)
    busy = busy_gpus()
    ids = [g for g in _pool_gpu_ids(pid) if g in GPUS]
    gs = [plan_gpu(g, busy) for g in ids]
    h = _pool_current_hash(pid)
    members = []
    for m in _pool_members(pid):
        mine = [g for g in gs if g.id in json.loads(m["gpu_ids"])]
        members.append({"owner": m["owner_ref"], "gpus": len(mine), "signed": m["signed_hash"] == h, "signed_at": m["signed"],
                        "healthy": sum(g.verdict == "healthy" for g in mine), "min_level": min((g.level or 0 for g in mine), default=None)})
    units = plan_units(gs)
    is_member = bool(user and user.get("owner_ref") in {m["owner"] for m in members})
    return {"id": pid, "name": p["name"], "manager": p["manager_ref"], "status": p["status"], "terms": json.loads(p["terms"]),
            "terms_hash": h, "listing": json.loads(p["listing"]), "kind": pool_kind(gs) if gs else "fleet",
            "gpus": len(gs), "free": sum(g.free and g.verdict in ("healthy", "watch") for g in gs), "members": members,
            "models": sorted({g.model for g in gs}), "sites": sorted({g.site for g in gs}),
            "fabrics": sorted({g.fabric for g in gs if g.fabric}),
            "units": [{"kind": u.kind, "model": u.model, "gpus": u.size(), "nodes": len(u.nodes), "owners": u.owners,
                       "fabric": u.fabric, "avg_score": u.avg_score, "rate_per_hr": u.rate_per_hr} for u in units],
            "rate_per_gpu_hr": round(sum(g.rate for g in gs) / len(gs), 2) if gs else None,
            "gpu_ids": ids if is_member else None, "you_are_member": is_member,
            "you_signed": next((m["signed"] for m in members if user and m["owner"] == user.get("owner_ref")), None)}


class PoolIn(BaseModel):
    name: str = Field(min_length=3, max_length=80)
    terms: PoolTerms = Field(default_factory=PoolTerms)
    gpu_ids: list[str] = Field(default_factory=list, max_length=20000)
    invite: list[str] = Field(default_factory=list, max_length=50)   # usernames of other owners
    for_rent: bool = True
    for_sale: bool = False


@app.post("/api/pools")
def create_pool(body: PoolIn, user=Depends(need_owner)):
    for gid in body.gpu_ids:
        _own(gid, user)
    pid = "pool-" + uuid.uuid4().hex[:8]
    STORE.q("INSERT INTO pools(id,name,manager_ref,terms,status,created,listing) VALUES(?,?,?,?,?,?,?)",
            (pid, body.name, user["owner_ref"], body.terms.model_dump_json(), "forming", time.time(),
             json.dumps({"for_rent": body.for_rent, "for_sale": body.for_sale})))
    STORE.q("INSERT INTO pool_members(pool_id,owner_ref,gpu_ids,invited) VALUES(?,?,?,?)",
            (pid, user["owner_ref"], json.dumps(sorted(set(body.gpu_ids))), time.time()))
    for name in body.invite:
        u = STORE.get_user_by_name(name)
        if not u or not u["owner_ref"]:
            raise HTTPException(422, f"{name} is not an owner account.")
        STORE.q("INSERT OR IGNORE INTO pool_members(pool_id,owner_ref,gpu_ids,invited) VALUES(?,?,?,?)",
                (pid, u["owner_ref"], "[]", time.time()))
    _check_pool_conflicts(pid)
    STORE.audit(user["id"], "pool_create", pool=pid, gpus=len(body.gpu_ids), invited=body.invite)
    return _pool_view(pid, user)


def _check_pool_conflicts(pid: str):
    mine = set(_pool_gpu_ids(pid))
    for m in STORE.q("SELECT pool_id, gpu_ids FROM pool_members WHERE pool_id<>?", (pid,)):
        if mine & set(json.loads(m["gpu_ids"])):
            raise HTTPException(409, f"Some GPUs are already in pool {m['pool_id']}.")


@app.get("/api/pools")
def list_pools(request: Request):
    u = me(request)
    return [_pool_view(p["id"], u) for p in STORE.q("SELECT id FROM pools ORDER BY created DESC")]


@app.get("/api/pools/{pid}")
def get_pool(pid: str, request: Request):
    return _pool_view(pid, me(request))


def _member(pid: str, user: dict) -> dict:
    m = STORE.q("SELECT * FROM pool_members WHERE pool_id=? AND owner_ref=?", (pid, user["owner_ref"] or "-"), one=True)
    if not m:
        raise HTTPException(404, "You are not a member of this pool.")
    return m


class ContributeIn(BaseModel):
    gpu_ids: list[str] = Field(max_length=20000)


@app.post("/api/pools/{pid}/contribute")
def contribute(pid: str, body: ContributeIn, user=Depends(need_owner)):
    """Set which of your GPUs are in the pool. Changes clear every member's signature."""
    _member(pid, user)
    terms = PoolTerms(**json.loads(_pool_row(pid)["terms"]))
    for gid in body.gpu_ids:
        x = _own(gid, user)
        lvl = eff_level(x["gpu"])
        if not x["gpu"].get("synthetic", True) and (lvl or 0) < terms.min_level_to_join:
            raise HTTPException(409, f"{gid} is level {lvl or 0}; this pool needs level {terms.min_level_to_join}.")
    STORE.q("UPDATE pool_members SET gpu_ids=?, signed_hash=NULL, signed=NULL WHERE pool_id=? AND owner_ref=?",
            (json.dumps(sorted(set(body.gpu_ids))), pid, user["owner_ref"]))
    STORE.q("UPDATE pool_members SET signed_hash=NULL, signed=NULL WHERE pool_id=?", (pid,))
    _check_pool_conflicts(pid)
    _pool_refresh_status(pid)
    STORE.audit(user["id"], "pool_contribute", pool=pid, gpus=len(body.gpu_ids))
    return _pool_view(pid, user)


class PoolTermsIn(BaseModel):
    terms: PoolTerms


@app.post("/api/pools/{pid}/terms")
def pool_terms(pid: str, body: PoolTermsIn, user=Depends(need_owner)):
    p = _pool_row(pid)
    if p["manager_ref"] != user["owner_ref"]:
        raise HTTPException(403, "Only the pool manager proposes terms.")
    STORE.q("UPDATE pools SET terms=? WHERE id=?", (body.terms.model_dump_json(), pid))
    STORE.q("UPDATE pool_members SET signed_hash=NULL, signed=NULL WHERE pool_id=?", (pid,))
    _pool_refresh_status(pid)
    return _pool_view(pid, user)


class PoolSignIn(BaseModel):
    terms_hash: str
    agree: bool


@app.post("/api/pools/{pid}/sign")
def sign_pool(pid: str, body: PoolSignIn, user=Depends(need_owner)):
    _member(pid, user)
    if not body.agree:
        raise HTTPException(422, "Tick the box to agree.")
    if body.terms_hash != _pool_current_hash(pid):
        raise HTTPException(409, "The pool changed since you loaded it. Reload and read it again.")
    STORE.q("UPDATE pool_members SET signed_hash=?, signed=? WHERE pool_id=? AND owner_ref=?",
            (body.terms_hash, time.time(), pid, user["owner_ref"]))
    _pool_refresh_status(pid)
    STORE.audit(user["id"], "pool_sign", pool=pid, hash=body.terms_hash)
    return _pool_view(pid, user)


class PoolRentIn(BaseModel):
    hours: int = Field(24, ge=1, le=24 * 90)
    count: int = Field(8, ge=1, le=20000)
    need_fabric: bool = False
    min_level: int | None = Field(None, ge=0, le=4)


@app.post("/api/pools/{pid}/rent")
def rent_pool(pid: str, body: PoolRentIn, user=Depends(need("renter"))):
    p = _pool_row(pid)
    if p["status"] != "active" or not json.loads(p["listing"]).get("for_rent"):
        raise HTTPException(409, "This pool is not active for rent.")
    gs = [plan_gpu(g, busy_gpus()) for g in _pool_gpu_ids(pid) if g in GPUS]
    ids, why = pool_allocate(gs, body.count, need_fabric=body.need_fabric, min_level=body.min_level)
    if not ids:
        raise HTTPException(409, why)
    out = _create_rental(user, ids, body.hours, None, pool=dict(p))
    return out | {"allocation": why}


@app.get("/api/owner/plan")
def owner_plan(min_level: int | None = None, user=Depends(need_owner)):
    """How your fleet splits into training clusters and fleets right now."""
    busy = busy_gpus()
    gs = [plan_gpu(r["id"], busy) for r in ROWS if r["owner"] == user["owner_ref"]]
    units = plan_units(gs, min_level)
    return {"gpus": len(gs), "units": [{"kind": u.kind, "model": u.model, "gpus": u.size(), "nodes": len(u.nodes),
                                        "fabric": u.fabric, "sites": u.sites, "avg_score": u.avg_score,
                                        "rate_per_hr": u.rate_per_hr, "price": u.price, "gpu_ids": u.gpu_ids} for u in units]}


@app.get("/api/owner/ledger")
def owner_ledger(user=Depends(need_owner)):
    rows = STORE.q("SELECT time, ref, amount, kind, note FROM ledger WHERE owner_ref=? ORDER BY time DESC LIMIT 500", (user["owner_ref"],))
    return {"total": round(sum(r["amount"] for r in rows), 2), "entries": rows}


# ---------------- readiness: is everything set up correctly? ----------------

def _gpu_fact(gid: str, busy: dict, own_rental: str | None = None) -> dict:
    x = GPUS[gid]
    g, rep = x["gpu"], x["report"]
    pl = placement(g)
    b = busy.get(gid)
    so = (rep or {}).get("second_opinion") or {}
    return {"id": gid, "owner": g["listing"]["owner"], "model": g["model"], "verdict": rep["verdict"] if rep else None,
            "score": rep["score"] if rep else None, "level": eff_level(g), "synthetic": g.get("synthetic", True),
            "fabric": pl["fabric"], "node": pl["node"], "max_temp": max((d["temp_max"] for d in g["days"]), default=None),
            "busy": b, "busy_is_self": bool(b and own_rental and own_rental in b),
            "second_opinion_disagrees": so.get("agree") is False,
            "attested_until": (g.get("verification") or {}).get("attested_until"),
            "protection": None if g.get("synthetic", True) else protection_state(_agent_of_gpu(gid))["state"]}


def gather_facts(kind: str, ref: str | None, intent: str, *, gpu_ids: list[str] | None = None, count: int = 8,
                 need_fabric: bool = False, need_confidential: bool = False) -> dict:
    busy = busy_gpus()
    f = {"intent": intent, "need_fabric": need_fabric, "need_confidential": need_confidential}
    cluster_id = None
    if kind == "rental":
        r = STORE.q("SELECT * FROM rentals WHERE id=?", (ref,), one=True)
        ids = json.loads(r["gpu_ids"]) or [r["gpu_id"]]
        f["gpus"] = [_gpu_fact(g, busy, r["id"]) for g in ids if g in GPUS]
        cluster_id = r["cluster_id"]
        if r.get("pool_id"):
            f["pool"] = _pool_view(r["pool_id"], None) | {"members": [{"owner": m["owner"], "signed": m["signed"]} for m in _pool_view(r["pool_id"], None)["members"]]}
        sla = STORE.q("SELECT * FROM slas WHERE rental_id=?", (r["id"],), one=True)
        last = json.loads(sla["last_check"]) if sla and sla["last_check"] else None
        terms = json.loads(sla["terms"]) if sla else None
        owner_rules = _rental_owner_rules(r)
        renter = [Rule(**x) for x in json.loads(r["renter_rules"])]
        pol = effective_policy(owner_rules, renter)
        lastchg = STORE.q("SELECT detail FROM rule_changes WHERE rental_id=? AND party='renter' ORDER BY time DESC LIMIT 1", (r["id"],), one=True)
        refused = sum(d.get("result") == "refused" for d in json.loads(lastchg["detail"])) if lastchg else 0
        inc = [_incident_out(i, r) for i in STORE.q("SELECT * FROM incidents WHERE rental_id=?", (r["id"],))]
        f |= {"sla_terms": terms, "sla_max_temp": terms["max_temp_c"] if terms else None,
              "policy_rules": pol["rules"], "scope": _rental_scope(r).model_dump(), "renter_rules": [x.model_dump() for x in renter],
              "rental": {"sla": {"status": sla["status"] if sla else None, "compliance": last["result"]["status"] if last else None,
                                 "credit_pct": last["result"]["credit_pct"] if last else None},
                         "owner_rules": len(owner_rules), "refused_rules": refused, "conflicts": len(pol["conflicts"]),
                         "network_test": json.loads(r["network_test"]) if r["network_test"] else None,
                         "policy_hash": _policy_hash(pol["rules"]),
                         "open_incidents": sum(i["status"] != "resolved" for i in inc), "late_incidents": sum(i["late"] for i in inc)}}
    elif kind == "deal":
        row = _deal_row(ref)
        d = json.loads(row["body"])
        f["gpus"] = [_gpu_fact(g, {k: v for k, v in busy.items() if d["id"] not in v}) for g in d["gpu_ids"] if g in GPUS]
        f["deal"] = d
        cluster_id = d.get("cluster_id")
    else:
        if kind == "cluster":
            ids = [g for n in _cluster(ref)["nodes"] for g in n["gpus"]]
            cluster_id = ref
        elif kind == "pool":
            ids = _pool_gpu_ids(ref)
            pv = _pool_view(ref, None)
            f["pool"] = {"status": pv["status"], "members": [{"owner": m["owner"], "signed": m["signed"]} for m in pv["members"]]}
        else:
            ids = [g for g in (gpu_ids or []) if g in GPUS]
        if kind in ("cluster", "pool") and count:
            picked, why = pool_allocate([plan_gpu(g, busy) for g in ids if g in GPUS], count, need_fabric=need_fabric,
                                        min_level=4 if need_confidential else None)
            f["allocation"] = why
            ids = picked or ids[:count]
        f["gpus"] = [_gpu_fact(g, busy) for g in ids if g in GPUS]
        owner_rules = []
        for g in ids:
            owner_rules += [x for x in _owner_rules(g)] if g in GPUS else []
        f["policy_rules"] = effective_policy(owner_rules[:200], [])["rules"]
        f["scope"] = _scope(ids[0]).model_dump() if ids else None
    if cluster_id and cluster_id in CLUSTERS:
        f["cluster"] = cluster_report(CLUSTERS[cluster_id], {g: GPUS[g]["report"] for n in CLUSTERS[cluster_id]["nodes"] for g in n["gpus"] if g in GPUS})
    return f


def run_readiness(kind: str, ref: str | None, intent: str, trigger: str, **kw) -> dict:
    facts = gather_facts(kind, ref, intent, **kw)
    checks = run_checks(facts)
    v, fp = readiness_verdict(checks), readiness_fp(checks)
    target = f"{kind}:{ref or ','.join(kw.get('gpu_ids') or [])[:200]}"
    prev = STORE.q("SELECT * FROM readiness WHERE target=? ORDER BY time DESC LIMIT 1", (target,), one=True)
    if prev and prev["fingerprint"] == fp:
        analysis = json.loads(prev["body"])["analysis"]           # nothing changed: no model call
    else:
        try:
            analysis = readiness_analyze(CLIENT, intent, checks)
        except Exception as e:
            analysis = {"summary": f"Analysis unavailable ({str(e)[:80]}). The checks below still stand.", "actions": [], "source": "none"}
    body = {"target": target, "intent": intent, "verdict": v, "checks": checks, "analysis": analysis, "trigger": trigger,
            "time": time.time(), "allocation": facts.get("allocation"), "gpus": len(facts.get("gpus") or [])}
    STORE.q("INSERT INTO readiness(time,target,intent,verdict,fingerprint,body,trigger) VALUES(?,?,?,?,?,?,?)",
            (body["time"], target, intent, v, fp, json.dumps(body), trigger))
    order = {"ready": 0, "ready_with_warnings": 1, "not_ready": 2}
    if prev and order[v] > order[prev["verdict"]]:
        STORE.audit(None, "readiness_alert", target=target, was=prev["verdict"], now=v, trigger=trigger)
    return body


def auto_readiness(kind: str, ref: str, intent: str, trigger: str):
    """Automatic run after any change. Never breaks the action that triggered it."""
    try:
        run_readiness(kind, ref, intent, trigger)
    except Exception as e:
        STORE.audit(None, "readiness_error", target=f"{kind}:{ref}", error=str(e)[:200])


class ReadinessIn(BaseModel):
    kind: str = Field(pattern="^(rental|deal|cluster|pool|gpus)$")
    id: str | None = Field(None, max_length=60)
    gpu_ids: list[str] = Field(default_factory=list, max_length=20000)
    intent: str = Field("rent", pattern="^(rent|buy)$")
    count: int = Field(8, ge=1, le=20000)
    need_fabric: bool = False
    need_confidential: bool = False


def _readiness_party(kind: str, ref: str | None, user: dict) -> bool:
    if user["role"] == "admin":
        return True
    if kind == "rental":
        _rental(ref, user)
        return True
    if kind == "deal":
        _deal_role(_deal_row(ref), user)
        return True
    return False


def _redact(body: dict, party: bool) -> dict:
    """Strangers see that a security problem exists, not which port is open on someone else's machine."""
    if party:
        return body
    out = json.loads(json.dumps(body))
    for c in out["checks"]:
        if c["area"] == "security" and c["status"] != "pass":
            c["detail"], c["fix"] = "The owner's security setup has an issue (details are shown to the owner).", "Ask the owner to fix it before renting."
    return out


@app.post("/api/readiness")
def readiness_manual(body: ReadinessIn, user=Depends(need())):
    party = _readiness_party(body.kind, body.id, user)
    res = run_readiness(body.kind, body.id, body.intent, f"manual by {user['username']}", gpu_ids=body.gpu_ids or None,
                        count=body.count, need_fabric=body.need_fabric, need_confidential=body.need_confidential) \
        if body.kind not in ("rental", "deal") else run_readiness(body.kind, body.id, body.intent, f"manual by {user['username']}")
    return _redact(res, party or _owns_target(body, user))


def _owns_target(body: ReadinessIn, user: dict) -> bool:
    if not user.get("owner_ref"):
        return False
    if body.kind == "cluster":
        return CLUSTERS.get(body.id, {}).get("owner") == user["owner_ref"]
    if body.kind == "pool":
        return _is_pool_member(body.id, user)
    return all(GPUS[g]["gpu"]["listing"]["owner"] == user["owner_ref"] for g in body.gpu_ids if g in GPUS)


@app.get("/api/readiness/{kind}/{ref}")
def readiness_history(kind: str, ref: str, user=Depends(need())):
    if not _readiness_party(kind, ref, user):
        raise HTTPException(403, "Only the parties can see this history.")
    rows = STORE.q("SELECT body FROM readiness WHERE target=? ORDER BY time DESC LIMIT 10", (f"{kind}:{ref}",))
    return [json.loads(r["body"]) for r in rows]


READINESS_EVERY = int(os.environ.get("GPUPROOF_READINESS_EVERY", "900"))


def _readiness_loop():
    """Automated re-checks of everything in flight. Model is called only if results changed."""
    while True:
        time.sleep(READINESS_EVERY)
        for r in STORE.q("SELECT id FROM rentals WHERE status IN ('awaiting_sla','active')"):
            auto_readiness("rental", r["id"], "rent", "scheduled re-check")
        for d in STORE.q("SELECT id FROM deals WHERE status IN (%s)" % ",".join("?" * len(DEAL_OPEN)), tuple(DEAL_OPEN)):
            auto_readiness("deal", d["id"], "buy", "scheduled re-check")


if os.environ.get("GPUPROOF_SCHEDULER", "1") == "1" and READINESS_EVERY > 0:
    threading.Thread(target=_readiness_loop, daemon=True, name="readiness").start()


# ---------------- agent push: the collector streams signed batches directly ----------------

class PushIn(BaseModel):
    batches: list[dict] = Field(min_length=1, max_length=200)


@app.post("/api/agents/{aid}/push")
def agent_push(aid: str, body: PushIn, request: Request):
    """No login: the agent authenticates by signing. Only batches that continue this enrolled agent's
    chain are accepted, so nobody can add data for a machine whose key they do not hold."""
    a = STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True)
    if not a:
        raise HTTPException(404, "Agent not enrolled.")
    lines = [json.dumps(b) for b in body.batches]
    if sum(len(l) for l in lines) > 5_000_000:
        raise HTTPException(413, "Too much data in one push.")
    r = verify_chain(lines, a["public_key"], expect_seq=a["last_seq"], expect_prev=a["last_hash"])
    if not r["ok"]:
        first = next((b for b in r["batches"] if not b["ok"]), {})
        STORE.audit(None, "agent_push_rejected", agent=aid, problems=first.get("problems", [])[:3])
        raise HTTPException(409, {"message": "Rejected: " + "; ".join(first.get("problems", ["invalid"])), "expected_seq": a["last_seq"] + 1})
    for b in r["accepted"]:
        STORE.append_doc("batch", aid, b)
    STORE.q("UPDATE agents SET last_seq=?, last_hash=?, last_seen=? WHERE agent_id=?", (r["last_seq"], r["last_hash"], time.time(), aid))
    gpus = _rebuild_agent_gpus(STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True))
    monitor_batches(STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True))
    STORE.audit(None, "agent_push", agent=aid, accepted=len(r["accepted"]), last_seq=r["last_seq"])
    return {"accepted": len(r["accepted"]), "last_seq": r["last_seq"],
            "gpus": [{"id": g["id"], "level": g["verification"]["level"]} for g in gpus]}


# ---------------- reports: every GPU's analysis in one place ----------------

def _report_row(gid: str) -> dict:
    x = GPUS[gid]
    g, rep = x["gpu"], x["report"]
    v = g.get("verification") or {}
    return {"id": gid, "model": g["model"], "owner": g["listing"]["owner"], "region": g["listing"]["region"],
            "synthetic": g.get("synthetic", True), "source": "demo data" if g.get("synthetic", True) else g.get("source", "agent"),
            "level": eff_level(g), "verdict": rep["verdict"] if rep else None, "score": rep["score"] if rep else None,
            "issues": [{"category": i["category"], "severity": i["severity"], "claim": i["claim"]} for i in rep["issues"]] if rep else [],
            "summary": rep["summary"] if rep else None, "fit_for": rep["fit_for"] if rep else [],
            "model_source": (rep or {}).get("model_source"), "analyzed_at": (rep or {}).get("analyzed_at"),
            "second_opinion": ((rep or {}).get("second_opinion") or {}).get("agree"),
            "evidence_checked": (rep or {}).get("evidence_checked"), "evidence_bad": (rep or {}).get("evidence_bad"),
            "data_last": v.get("last"), "stale": bool(rep and v.get("last") and (rep.get("analyzed_at") or 0) and
                                                     _iso_ts(v["last"]) > (rep.get("analyzed_at") or 0)),
            "cluster": (g.get("cluster") or {}).get("id")}


def _iso_ts(s: str) -> float:
    from datetime import datetime
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0


@app.get("/api/reports")
def reports(request: Request, scope: str = "all", real: bool = False, verdict: str = "", model: str = "",
            q: str = "", limit: int = 200, offset: int = 0):
    u = me(request)
    ids = [r["id"] for r in ROWS]
    if scope == "mine":
        if not u or not u.get("owner_ref"):
            raise HTTPException(401, "Log in as an owner to see your GPUs.")
        ids = [i for i in ids if GPUS[i]["gpu"]["listing"]["owner"] == u["owner_ref"]]
    rows = [_report_row(i) for i in ids]
    if real:
        rows = [r for r in rows if not r["synthetic"]]
    if verdict:
        want = set(verdict.split(","))
        rows = [r for r in rows if (r["verdict"] or "none") in want]
    if model:
        rows = [r for r in rows if r["model"] == model]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in r["id"].lower() or ql in (r["summary"] or "").lower()]
    rows.sort(key=lambda r: (r["synthetic"], {"failing": 0, "risky": 1, "watch": 2, "healthy": 3, None: 4}[r["verdict"]], r["id"]))
    from collections import Counter
    issues = Counter(i["category"] for r in rows for i in r["issues"])
    summary = {"gpus": len(rows), "real": sum(not r["synthetic"] for r in rows),
               "by_verdict": dict(Counter(r["verdict"] or "not analyzed" for r in rows)),
               "by_level": dict(Counter("demo" if r["synthetic"] else f"L{r['level'] or 0}" for r in rows)),
               "by_ai_model": dict(Counter(r["model_source"] or "unknown" for r in rows if r["verdict"])),
               "top_issues": issues.most_common(6),
               "avg_score": round(sum(r["score"] for r in rows if r["score"] is not None) / max(1, sum(r["score"] is not None for r in rows)), 1),
               "stale": sum(r["stale"] for r in rows), "second_opinion_disagrees": sum(r["second_opinion"] is False for r in rows)}
    return {"summary": summary, "total": len(rows), "rows": rows[max(0, offset):max(0, offset) + min(limit, 1000)]}


@app.get("/api/reports/export")
def reports_export(request: Request, scope: str = "mine", fmt: str = "csv"):
    data = reports(request, scope=scope, limit=100000)["rows"]
    if fmt == "json":
        return JSONResponse(data, headers={"Content-Disposition": "attachment; filename=gpuproof_reports.json"})
    import csv, io
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["id", "model", "owner", "region", "source", "level", "verdict", "score", "fit_for", "model_source", "analyzed_at", "summary", "issues"]
    w.writerow(cols)
    for r in data:
        w.writerow([r["id"], r["model"], r["owner"], r["region"], r["source"], r["level"], r["verdict"], r["score"],
                    "|".join(r["fit_for"]), r["model_source"], r["analyzed_at"], r["summary"],
                    "; ".join(f"{i['category']}:{i['claim']}" for i in r["issues"])])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=gpuproof_reports.csv"})


JOBS: dict[str, dict] = {}


@app.post("/api/owner/analyze-all")
def analyze_all(only_needed: bool = True, user=Depends(need_owner)):
    """Analyze every real GPU you own that has no report or newer data than its report. Runs in the background."""
    targets = [r["id"] for r in ROWS if r["owner"] == user["owner_ref"] and not r["synthetic"]]
    if only_needed:
        targets = [g for g in targets if not GPUS[g]["report"] or _report_row(g)["stale"]]
    jid = "job-" + uuid.uuid4().hex[:8]
    JOBS[jid] = {"id": jid, "owner": user["owner_ref"], "total": len(targets), "done": 0, "failed": 0, "errors": [], "status": "running",
                 "model": "mock" if CLIENT.is_mock else getattr(CLIENT, "model", "ember")}

    def work():
        for gid in targets:
            try:
                rep = analyze_one(CLIENT, GPUS[gid]["gpu"], second_opinion=True)
                STORE.append_doc("report", gid, {"id": gid, "status": "ok", "report": rep})
                add_gpu(GPUS[gid]["gpu"], rep)
                JOBS[jid]["done"] += 1
            except Exception as e:
                JOBS[jid]["failed"] += 1
                JOBS[jid]["errors"].append(f"{gid}: {str(e)[:160]}")
                if "rate-limited" in str(e):
                    break
        JOBS[jid]["status"] = "finished"
        STORE.audit(user["id"], "analyze_all", job=jid, done=JOBS[jid]["done"], failed=JOBS[jid]["failed"])

    threading.Thread(target=work, daemon=True).start()
    return JOBS[jid]


@app.get("/api/owner/jobs/{jid}")
def job_status(jid: str, user=Depends(need_owner)):
    j = JOBS.get(jid)
    if not j or j["owner"] != user["owner_ref"]:
        raise HTTPException(404, "No such job.")
    return j


# ---------------- payments (Stripe test mode): hold, then release or refund ----------------

def _public_url(request: Request) -> str:
    return os.environ.get("GPUPROOF_PUBLIC_URL") or str(request.base_url).rstrip("/")


def _maybe_activate(rid: str):
    """A rental starts when both sides signed the SLA and, if payments are on, the renter has paid."""
    r = STORE.q("SELECT * FROM rentals WHERE id=?", (rid,), one=True)
    sla = STORE.q("SELECT status FROM slas WHERE rental_id=?", (rid,), one=True)
    if r and r["status"] == "awaiting_sla" and sla and sla["status"] == "active" and (r["paid"] or not payments.enabled()):
        STORE.q("UPDATE rentals SET status='active', activated=? WHERE id=?", (time.time(), rid))
        auto_readiness("rental", rid, "rent", trigger="SLA signed and paid, rental active")


class PayIn(BaseModel):
    pass


@app.get("/api/payments/config")
def payments_config():
    return {"enabled": payments.enabled(), "mode": "test" if payments.enabled() else "mock",
            "fee_pct": payments.PLATFORM_FEE_PCT, "test_card": "4242 4242 4242 4242" if payments.enabled() else None}


def _start_checkout(kind: str, ref: str, amount: float, payer: dict, title: str, desc: str, back: str, request: Request):
    if not payments.enabled():
        raise HTTPException(409, "Payments are in mock mode.")
    existing = STORE.q("SELECT * FROM payments WHERE kind=? AND ref=? AND status IN ('created','paid')", (kind, ref), one=True)
    if existing and existing["status"] == "paid":
        raise HTTPException(409, "Already paid.")
    base = _public_url(request)
    s = payments.create_checkout(kind=kind, ref=ref, amount_usd=amount, title=title, description=desc,
                                 success_url=f"{base}{back}?paid={{CHECKOUT_SESSION_ID}}", cancel_url=f"{base}{back}")
    STORE.q("INSERT OR REPLACE INTO payments(id,kind,ref,payer_id,amount,status,created,updated) VALUES(?,?,?,?,?,?,?,?)",
            (s["id"], kind, ref, payer["id"], amount, "created", time.time(), time.time()))
    STORE.audit(payer["id"], "checkout_started", kind=kind, ref=ref, amount=amount)
    return {"url": s["url"], "session": s["id"]}


@app.post("/api/deals/{did}/pay")
def pay_deal(did: str, request: Request, user=Depends(need())):
    row = _deal_row(did)
    if _deal_role(row, user) != "buyer":
        raise HTTPException(403, "Only the buyer pays.")
    d = json.loads(row["body"])
    if d["status"] not in ("inspected", "inspection_failed"):
        raise HTTPException(409, "Payment opens after the price is agreed and the inspection ran.")
    return _start_checkout("deal", did, d["price"], user, f"GPUProof purchase {did}",
                           f"{len(d['gpu_ids'])} GPU(s). Held by GPUProof until the delivery check passes.", f"/deals/{did}", request)


@app.post("/api/rentals/{rid}/pay")
def pay_rental(rid: str, request: Request, user=Depends(need("renter"))):
    r = _rental(rid, user)
    if r["renter_id"] != user["id"] or r["status"] != "awaiting_sla":
        raise HTTPException(409, "Only the renter pays, before the rental starts.")
    gids = json.loads(r["gpu_ids"]) or [r["gpu_id"]]
    return _start_checkout("rental", rid, r["total"], user, f"GPUProof rental {rid}",
                           f"{len(gids)} GPU(s) for {r['hours']} h. Unused time is refunded.", f"/rentals/{rid}", request)


def _settle(session_id: str) -> dict:
    """Apply a paid checkout exactly once, based on Stripe's own record."""
    pay = STORE.q("SELECT * FROM payments WHERE id=?", (session_id,), one=True)
    if not pay:
        raise HTTPException(404, "Unknown payment.")
    if pay["status"] != "created":
        return {"status": pay["status"]}
    st = payments.session_status(session_id)
    if not st["paid"]:
        return {"status": "unpaid"}
    if st["metadata"].get("gpuproof_ref") != pay["ref"] or abs(st["amount"] - pay["amount"]) > 0.01:
        STORE.audit(None, "payment_mismatch", session=session_id)
        raise HTTPException(409, "Payment does not match this order.")
    n = STORE.execute("UPDATE payments SET status='paid', payment_intent=?, charge=?, updated=? WHERE id=? AND status='created'",
                      (st["payment_intent"], st["charge"], time.time(), session_id))
    if n != 1:
        return {"status": "paid"}   # another request settled it first
    if pay["kind"] == "deal":
        row = _deal_row(pay["ref"])
        d = deal_apply(json.loads(row["body"]), "fund_escrow", "buyer", note=f"paid with Stripe ({st['payment_intent']})")
        _save_deal(d)
    else:
        STORE.q("UPDATE rentals SET paid=? WHERE id=?", (time.time(), pay["ref"]))
        _maybe_activate(pay["ref"])
    STORE.audit(pay["payer_id"], "payment_received", kind=pay["kind"], ref=pay["ref"], amount=pay["amount"])
    return {"status": "paid", "kind": pay["kind"], "ref": pay["ref"]}


@app.post("/api/payments/confirm")
def confirm_payment(session: str, user=Depends(need())):
    pay = STORE.q("SELECT payer_id FROM payments WHERE id=?", (session,), one=True)
    if not pay or pay["payer_id"] != user["id"]:
        raise HTTPException(404, "Unknown payment.")
    return _settle(session)


@app.post("/api/stripe/webhook")
async def stripe_webhook(request: Request):
    payload = await request.body()
    try:
        event = payments.verify_webhook(payload, request.headers.get("stripe-signature", ""))
    except Exception:
        raise HTTPException(400, "Bad signature.")
    if event.type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        if event.data.object.payment_status != "unpaid":
            _settle(event.data.object.id)
    return {"received": True}


def _refund_payment(kind: str, ref: str, amount: float | None, why: str):
    pay = STORE.q("SELECT * FROM payments WHERE kind=? AND ref=? AND status='paid'", (kind, ref), one=True)
    if not pay or not payments.enabled():
        return
    r = payments.refund(pay["payment_intent"], amount)
    STORE.q("UPDATE payments SET refunded=refunded+?, updated=? WHERE id=?", (r["amount"], time.time(), pay["id"]))
    STORE.audit(None, "refund", kind=kind, ref=ref, amount=r["amount"], reason=why, refund=r["id"])


def _release_payments(kind: str, ref: str, split: dict[str, float]):
    """Pay each owner their share (minus the platform fee) from the held payment."""
    pay = STORE.q("SELECT * FROM payments WHERE kind=? AND ref=? AND status='paid'", (kind, ref), one=True)
    if not pay or not split:
        return
    held = pay["amount"] - pay["refunded"]
    scale = min(1.0, held / max(sum(split.values()), 0.01))
    owners, _fee = payments.split_after_fee({o: v * scale for o, v in split.items()})
    for owner, amt in owners.items():
        u = STORE.q("SELECT stripe_account FROM users WHERE owner_ref=?", (owner,), one=True)
        acct = u["stripe_account"] if u else None
        status, tid, note = "pending", None, "owner has not set up payouts yet"
        if acct and amt >= 0.5:
            try:
                ok, st = payments.owner_can_receive(acct)
                if ok:
                    t = payments.transfer(account=acct, amount_usd=amt, group=ref, charge=pay["charge"], note=f"{kind} {ref}")
                    status, tid, note = "paid", t["id"], "transferred"
                else:
                    note = f"payout account not ready ({st})"
            except Exception as e:
                status, note = "failed", str(e)[:200]
        STORE.q("INSERT INTO payouts(time,ref,owner_ref,amount,fee,status,transfer_id,note) VALUES(?,?,?,?,?,?,?,?)",
                (time.time(), ref, owner, amt, round(split[owner] * scale - amt, 2), status, tid, note))
    STORE.q("UPDATE payments SET status='released', updated=? WHERE id=?", (time.time(), pay["id"]))


@app.get("/api/owner/payouts")
def owner_payouts(request: Request, user=Depends(need_owner)):
    acct = STORE.q("SELECT stripe_account FROM users WHERE id=?", (user["id"],), one=True)["stripe_account"]
    ready, st = (False, "not set up")
    if acct and payments.enabled():
        try:
            ready, st = payments.owner_can_receive(acct)
        except Exception as e:
            st = str(e)[:120]
    rows = STORE.q("SELECT time, ref, amount, fee, status, transfer_id, note FROM payouts WHERE owner_ref=? ORDER BY time DESC LIMIT 200",
                   (user["owner_ref"],))
    return {"enabled": payments.enabled(), "account": acct, "ready": ready, "status": st, "payouts": rows}


@app.post("/api/owner/payouts/onboard")
def owner_onboard(request: Request, user=Depends(need_owner)):
    if not payments.enabled():
        raise HTTPException(409, "Payments are in mock mode.")
    acct = STORE.q("SELECT stripe_account FROM users WHERE id=?", (user["id"],), one=True)["stripe_account"]
    try:
        if not acct:
            acct = payments.create_owner_account(user["username"], f"{user['username']}@example.com")
            STORE.q("UPDATE users SET stripe_account=? WHERE id=?", (acct, user["id"]))
        url = payments.onboarding_link(acct, f"{_public_url(request)}/owner?view=payouts")
    except Exception as e:
        raise HTTPException(409, f"Stripe: {str(e)[:300]}")
    STORE.audit(user["id"], "payout_onboarding", account=acct)
    return {"url": url, "account": acct}


# ---------------- agent serve: real renter access on the owner's machine ----------------

class AgentSigned(BaseModel):
    model_config = {"extra": "allow"}
    agent_id: str
    ts: int
    nonce: str = Field(min_length=16, max_length=64)
    sig: str


def _verify_agent_request(aid: str, body: dict) -> dict:
    a = STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True)
    if not a or body.get("agent_id") != aid:
        raise HTTPException(404, "Agent not enrolled.")
    if abs(time.time() - int(body.get("ts", 0))) > 120:
        raise HTTPException(401, "Request too old or clock is wrong.")
    if not __import__("gpuproof.agentkit", fromlist=["verify_sig"]).verify_sig(body, a["public_key"]):
        raise HTTPException(401, "Bad agent signature.")
    STORE.q("UPDATE agents SET last_seen=? WHERE agent_id=?", (time.time(), aid))
    STORE.q("DELETE FROM agent_nonces WHERE time < ?", (time.time() - 600,))
    if STORE.execute("INSERT OR IGNORE INTO agent_nonces(nonce,time) VALUES(?,?)", (body["nonce"], time.time())) != 1:
        raise HTTPException(401, "Replayed request.")
    return a


def _renter_user(rid: str) -> str:
    return "r" + re.sub(r"[^a-z0-9]", "", rid.lower().replace("rent-", ""))[:12]


@app.post("/api/agents/{aid}/assignments")
def agent_assignments(aid: str, body: AgentSigned):
    """What this machine must do now: set up access for live rentals of its GPUs, remove it for ended ones."""
    a = _verify_agent_request(aid, body.model_dump())
    STORE.q("UPDATE agents SET last_serve=? WHERE agent_id=?", (time.time(), aid))
    mine = set(json.loads(a["gpu_ids"]))
    out = []
    for r in STORE.q("SELECT * FROM rentals WHERE status IN ('active','ended') AND (ended IS NULL OR ended > ?)",
                     (time.time() - 86400,)):
        gids = set(json.loads(r["gpu_ids"]) or [r["gpu_id"]])
        if not gids & mine:
            continue
        owner_rules = _rental_owner_rules(r)
        pol = effective_policy(owner_rules, [Rule(**x) for x in json.loads(r["renter_rules"])])
        out.append({"rental": r["id"], "state": r["status"], "user": _renter_user(r["id"]),
                    "ssh_keys": [k["key"] for k in json.loads(r["ssh_keys"])],
                    "ends_at": (r["activated"] or time.time()) + r["hours"] * 3600 if r["status"] == "active" else (r["ended"] or time.time()),
                    "nft": compile_nft(pol["rules"])["text"],
                    "baseline_nft": compile_nft(effective_policy(owner_rules, [])["rules"])["text"]})
    return {"assignments": out}


class AgentStatus(AgentSigned):
    status: str = Field(pattern="^(provisioned|revoked|error)$")


@app.post("/api/agents/{aid}/assignments/{rid}/status")
def agent_assignment_status(aid: str, rid: str, body: AgentStatus):
    a = _verify_agent_request(aid, body.model_dump())
    r = STORE.q("SELECT * FROM rentals WHERE id=?", (rid,), one=True)
    if not r or not (set(json.loads(r["gpu_ids"]) or [r["gpu_id"]]) & set(json.loads(a["gpu_ids"]))):
        raise HTTPException(404, "Not this machine's rental.")
    b = body.model_dump()
    info = {"status": b["status"], "time": time.time(), "agent": aid}
    if b["status"] == "provisioned":
        host = str(b.get("host", ""))[:120]
        if not re.fullmatch(r"[A-Za-z0-9.\-:]+", host):
            raise HTTPException(422, "Bad host.")
        info |= {"user": _renter_user(rid), "host": host, "port": int(b.get("port", 22))}
        meta = json.loads(a["meta"])
        if meta.get("public_host") != host:      # new renter-facing address: re-check who owns it on the next request
            STORE.q("UPDATE agents SET meta=?, last_ip=NULL WHERE agent_id=?", (json.dumps(meta | {"public_host": host}), aid))
    elif b["status"] == "error":
        info["detail"] = str(b.get("detail", ""))[:200]
    STORE.q("UPDATE rentals SET access=? WHERE id=?", (json.dumps(info), rid))
    STORE.audit(None, f"access_{b['status']}", rental=rid, agent=aid)
    return {"ok": True}


# ---------------- protection: could this machine be level 4, and is it? ----------------

PROTECT_GUIDE = [
    "Check the hardware: an H100/H200/Blackwell GPU and an AMD EPYC (Milan or newer) or Intel Xeon (Sapphire Rapids or newer) server.",
    "In the server's BIOS/firmware, turn on SEV-SNP (AMD) or TDX (Intel), and IOMMU. Only you can do this: it is your hardware.",
    "Turn on NVIDIA confidential-computing mode for the GPU (NVIDIA gpu-admin-tools: --set-cc-mode=on).",
    "Run scripts/protect.sh (dry run first): it checks each step and starts GPUProof's approved protected VM with the GPU passed in.",
    "Inside the VM, the agent attests by itself every 12 hours; your listing shows L4 while protection stays on.",
]


def protection_state(agent: dict | None, gpu: dict | None = None) -> dict:
    caps = json.loads(agent["capabilities"]) if agent and agent.get("capabilities") else None
    att = attest.current(STORE, agent["agent_id"]) if agent else None
    if att:
        return {"state": "protected", "label": "Protected (L4)", "until": att["expires"],
                "detail": "Runs in a verified confidential VM next to a verified NVIDIA GPU."}
    if not caps:
        return {"state": "unknown", "label": "Protection unknown", "detail": "The machine has not reported what it supports yet."}
    cpu_ok = caps.get("host_snp") or caps.get("host_tdx") or caps.get("in_confidential_vm")
    gpu_ok = caps.get("gpu_cc_capable")
    if cpu_ok and gpu_ok:
        missing = []
        if not caps.get("in_confidential_vm"):
            missing.append("the agent is not running inside a protected VM")
        if caps.get("gpu_cc_mode_on") is False:
            missing.append("GPU confidential mode is off")
        return {"state": "capable_not_protected", "label": "Capable, not protected",
                "detail": "This hardware can reach level 4, but the owner has not turned protection on" +
                          (f" ({'; '.join(missing)})." if missing else "."), "guide": PROTECT_GUIDE}
    why = []
    if not gpu_ok:
        why.append("the GPU has no confidential-computing mode (needs H100 or newer)")
    if not cpu_ok:
        why.append("the CPU or BIOS does not offer SEV-SNP or TDX")
    return {"state": "not_capable", "label": "Not capable", "detail": "Level 4 is not possible here: " + "; ".join(why) + "."}


def _agent_of_gpu(gid: str) -> dict | None:
    aid = ((GPUS.get(gid) or {}).get("gpu", {}).get("verification") or {}).get("agent_id")
    return STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True) if aid else None


class CapsIn(AgentSigned):
    capabilities: dict


@app.post("/api/agents/{aid}/capabilities")
def agent_capabilities(aid: str, body: CapsIn):
    _verify_agent_request(aid, body.model_dump())
    caps = {k: body.capabilities.get(k) for k in ("hosted_notebook", "host_signals", "cpu_vendor", "host_snp", "host_tdx", "in_confidential_vm", "cvm_provider",
                                                   "gpus", "gpu_cc_capable", "gpu_cc_mode_on", "kernel", "checked")}
    caps["gpus"] = [str(g)[:80] for g in (caps["gpus"] or [])][:16]
    if not isinstance(caps.get("host_signals"), dict) or len(json.dumps(caps["host_signals"])) > 6000:
        caps["host_signals"] = None
    STORE.q("UPDATE agents SET capabilities=? WHERE agent_id=?", (json.dumps(caps), aid))
    a = STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True)
    st = protection_state(a)
    STORE.audit(None, "agent_capabilities", agent=aid, state=st["state"])
    return st


@app.post("/api/agents/{aid}/attest/challenge")
def agent_attest_challenge(aid: str, body: AgentSigned):
    _verify_agent_request(aid, body.model_dump())
    return attest.issue_nonce(STORE, aid)


class AgentAttestIn(AgentSigned):
    bundle: dict


@app.post("/api/agents/{aid}/attest")
def agent_attest(aid: str, body: AgentAttestIn):
    """The agent attests by itself (every 12 h inside a protected VM). Same checks as the owner upload."""
    a = _verify_agent_request(aid, body.model_dump())
    if len(json.dumps(body.bundle)) > 400_000:
        raise HTTPException(413, "Attestation bundle too large.")
    res = attest.appraise_bundle(body.bundle, agent=a, store=STORE, data_dir=DATA, deps=ATTEST_DEPS)
    if res["level4"]:
        _rebuild_agent_gpus(STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True))
    STORE.audit(None, "attest_auto", agent=aid, level4=res["level4"])
    return {"level4": res["level4"], "summary": res["summary"], "id": res["id"]}


@app.get("/api/gpus/{gid}/protection")
def gpu_protection(gid: str):
    _gpu(gid)
    if GPUS[gid]["gpu"].get("synthetic", True):
        return {"state": "demo", "label": "Demo data", "detail": "Synthetic GPU: no real machine behind it."}
    return protection_state(_agent_of_gpu(gid))


# ---------------- AI infrastructure advisor ----------------

from .advisor import ACTIONS as ADVISOR_ACTIONS, MAX_DOC as ADVISOR_MAX_DOC, advise as advisor_advise, validate as advisor_validate
from .readiness import METADATA_IP, RISKY_PORTS
from .netpolicy import decide as np_decide, open_to_internet


def _advisor_facts(user: dict) -> dict:
    gpus = [r["id"] for r in ROWS if r["owner"] == user["owner_ref"]]
    agents = STORE.q("SELECT * FROM agents WHERE owner_ref=?", (user["owner_ref"],))
    machines = []
    for a in agents:
        meta = json.loads(a["meta"])
        machines.append({"id": a["agent_id"], "label": a["label"], "site": meta.get("site", ""), "fabric": meta.get("fabric", ""),
                         "gpus": json.loads(a["gpu_ids"]), "protection": protection_state(a)["state"],
                         "protection_detail": protection_state(a)["detail"],
                         "capabilities": json.loads(a["capabilities"]) if a.get("capabilities") else None,
            "platform": dict(zip(("block", "review"), _platform_flags(a))),
            "network": (json.loads(a["ip_check"]) if a.get("ip_check") else {}).get("result")})
    gpu_facts, open_world, meta_open, loose = [], set(), False, False
    for gid in gpus[:200]:
        x = GPUS[gid]; rep = x["report"]; g = x["gpu"]
        rules = effective_policy(_owner_rules(gid), [])["rules"]
        for p, name in RISKY_PORTS.items():
            if open_to_internet(rules, p):
                open_world.add(name)
        if np_decide(rules, {"direction": "outbound", "proto": "tcp", "port": 80, "ip": METADATA_IP})[0] == "accept":
            meta_open = True
        sc = _scope(gid)
        loose = loose or (not sc.require_specific_source) or sc.min_prefix < 16
        gpu_facts.append({"id": gid, "model": g["model"], "real": not g.get("synthetic", True), "verdict": rep["verdict"] if rep else None,
                          "score": rep["score"] if rep else None, "level": eff_level(g), "placement": placement(g),
                          "max_temp": max((d["temp_max"] for d in g["days"]), default=None),
                          "owner_rules": [r.source_text for r in _owner_rules(gid)][:6], "renter_limits": sc.model_dump()})
    clusters = [{"id": c["id"], "name": c["name"], "gpus": sum(len(n["gpus"]) for n in c["nodes"]), "fabric": c["fabric"]}
                for c in CLUSTERS.values() if c["owner"] == user["owner_ref"]]
    return {"owner": user["owner_ref"], "machines": machines, "gpus": gpu_facts, "clusters": clusters,
            "findings": {"open_to_internet": sorted(open_world), "metadata_open": meta_open, "loose_scope": loose,
                         "gpus_total": len(gpus), "gpus_listed_in_facts": len(gpu_facts)}}


def _advisor_session(sid: str, user: dict) -> list[dict]:
    runs = STORE.docs("advisor", sid)
    if not runs or runs[0]["owner"] != user["owner_ref"]:
        raise HTTPException(404, "No such advisor session.")
    return runs


def _advisor_run(user: dict, sid: str, document: str, answers: list[dict]) -> dict:
    facts = _advisor_facts(user)
    try:
        raw = advisor_advise(CLIENT, facts, document, answers)
    except BudgetExceeded as e:
        _model_error(e)
    except LLMError as e:
        raise HTTPException(503, str(e))
    except Exception as e:
        raise HTTPException(502, str(e)[:200] if isinstance(e, ValueError) else f"The AI answer could not be read: {str(e)[:120]}")
    owned_agents = {m["id"] for m in facts["machines"]}
    res = advisor_validate(raw, {g["id"] for g in facts["gpus"]} | {r["id"] for r in ROWS if r["owner"] == user["owner_ref"]}, owned_agents)
    run = {"id": sid, "owner": user["owner_ref"], "time": time.time(), "document": document[:ADVISOR_MAX_DOC], "answers": answers,
           "facts_summary": facts["findings"] | {"machines": len(facts["machines"])}, "result": res,
           "model": "mock" if CLIENT.is_mock else getattr(CLIENT, "model", "ember")}
    STORE.append_doc("advisor", sid, run)
    STORE.audit(user["id"], "advisor_run", session=sid, proposals=len(res["proposals"]), questions=len(res["questions"]))
    return run


class AdvisorStart(BaseModel):
    document: str = Field("", max_length=ADVISOR_MAX_DOC)


@app.post("/api/owner/advisor")
def advisor_start(body: AdvisorStart, user=Depends(need_owner)):
    return _advisor_run(user, "adv-" + uuid.uuid4().hex[:8], body.document, [])


class AdvisorAnswers(BaseModel):
    answers: dict[str, str] = Field(max_length=10)


@app.post("/api/owner/advisor/{sid}/answer")
def advisor_answer(sid: str, body: AdvisorAnswers, user=Depends(need_owner)):
    runs = _advisor_session(sid, user)
    last = runs[-1]
    qs = {q["id"]: q["question"] for q in last["result"]["questions"]}
    new = [{"question": qs.get(k, k), "answer": v[:1000]} for k, v in body.answers.items() if v.strip()]
    return _advisor_run(user, sid, last["document"], last["answers"] + new)


@app.get("/api/owner/advisor")
def advisor_list(user=Depends(need_owner)):
    rows = STORE.q("SELECT key, MAX(time) t, COUNT(*) n FROM docs WHERE kind='advisor' GROUP BY key ORDER BY t DESC LIMIT 20")
    out = []
    for r in rows:
        last = STORE.docs("advisor", r["key"])[-1]
        if last["owner"] == user["owner_ref"]:
            out.append({"id": r["key"], "time": r["t"], "runs": r["n"], "summary": last["result"]["summary"][:160]})
    return out


@app.get("/api/owner/advisor/{sid}")
def advisor_get(sid: str, user=Depends(need_owner)):
    runs = _advisor_session(sid, user)
    applied = STORE.docs("advisor_applied", sid)
    last = runs[-1]
    done = {a["proposal"]: a for a in applied if a["run_time"] == last["time"]}
    for p in last["result"]["proposals"]:
        if p["id"] in done:
            p["status"], p["applied"] = done[p["id"]]["status"], done[p["id"]]
    return last | {"runs": len(runs)}


class AdvisorApply(BaseModel):
    proposal_id: str = Field(max_length=10)
    action: dict | None = None      # the owner's edited version; validated again


@app.post("/api/owner/advisor/{sid}/apply")
def advisor_apply(sid: str, body: AdvisorApply, user=Depends(need_owner)):
    last = _advisor_session(sid, user)[-1]
    prop = next((p for p in last["result"]["proposals"] if p["id"] == body.proposal_id), None)
    if not prop:
        raise HTTPException(404, "No such proposal.")
    raw = body.action or prop["action"]
    model = ADVISOR_ACTIONS.get(raw.get("type"))
    if not model or raw.get("type") != prop["action"]["type"]:
        raise HTTPException(422, "The action type cannot be changed.")
    try:
        act = model(**raw)
    except ValidationError as e:
        raise HTTPException(422, e.errors()[0]["msg"])
    mine = [r["id"] for r in ROWS if r["owner"] == user["owner_ref"]]
    ids = mine if getattr(act, "gpu_ids", None) == "all" else getattr(act, "gpu_ids", None)
    if ids is not None and not set(ids) <= set(mine):
        raise HTTPException(403, "Those GPUs are not yours.")
    result = ""
    if act.type == "set_security_rules":
        rules = parse_rules(CLIENT, "owner", act.text)
        for gid in ids:
            _policy_row(gid)
            STORE.q("UPDATE gpu_policy SET owner_rules=?, owner_text=?, version=version+1, updated=? WHERE gpu_id=?",
                    (json.dumps([r.model_dump() for r in rules]), act.text, time.time(), gid))
            _log_change(gid, None, user["id"], "owner", act.text, f"{len(rules)} security rule(s) set by advisor", [r.model_dump() for r in rules])
        result = f"{len(rules)} rule(s) on {len(ids)} GPU(s)"
    elif act.type == "set_renter_limits":
        sc = Scope(inbound_ports=act.inbound_ports, protocols=act.protocols, require_specific_source=act.require_specific_source,
                   min_prefix=act.min_prefix, renter_may_change_outbound=act.renter_may_change_outbound)
        for gid in ids:
            _policy_row(gid)
            STORE.q("UPDATE gpu_policy SET scope=?, version=version+1, updated=? WHERE gpu_id=?", (sc.model_dump_json(), time.time(), gid))
            _log_change(gid, None, user["id"], "owner", "renter scope", "scope set by advisor", sc.model_dump())
        result = f"renter limits on {len(ids)} GPU(s)"
    elif act.type == "set_placement":
        a = _agent(act.agent_id, user)
        meta = json.loads(a["meta"]) | {"site": act.site, "fabric": act.fabric}
        STORE.q("UPDATE agents SET meta=? WHERE agent_id=?", (json.dumps(meta), act.agent_id))
        _rebuild_agent_gpus(_agent(act.agent_id, user))
        result = f"{a['label']}: site {act.site or '-'}, fabric {act.fabric or '-'}"
    elif act.type == "create_cluster":
        c = create_cluster(ClusterIn(name=act.name, gpu_ids=act.gpu_ids, fabric=act.fabric, expected_busbw_gbps=act.expected_busbw_gbps,
                                     measured_busbw_gbps=act.measured_busbw_gbps, gpus_per_node=act.gpus_per_node,
                                     for_rent=act.for_rent, for_sale=act.for_sale), user)
        result = f"cluster {c['id']}"
    else:
        result = "noted (advice only, nothing to change automatically)"
    rec = {"proposal": prop["id"], "run_time": last["time"], "status": "applied", "result": result, "action": act.model_dump(), "time": time.time()}
    STORE.append_doc("advisor_applied", sid, rec)
    STORE.audit(user["id"], "advisor_apply", session=sid, proposal=prop["id"], type=act.type, result=result)
    return rec


@app.get("/api/market/prices")
def market_prices(scope: str = "verified"):
    """Real advertised cloud rental rates for the GPU models listed here (GetDeploying, CC BY 4.0)."""
    scoped = _scoped_rows(scope)
    models = sorted({r["model"] for r in scoped})
    if not models:   # nothing listed in this view yet: still show real rates for the common models
        from .synth import MODELS as _COMMON
        models = sorted(_COMMON)
    out = []
    for m in models:
        x = prices.market(m, weeks=12)
        if x:
            listed = [r["rent"]["last"] for r in scoped if r["model"] == m]
            out.append({"model": m, "slug": x["slug"], "as_of": x["as_of"], "median": x["on_demand"]["median"],
                        "min": x["on_demand"]["min"], "max": x["on_demand"]["max"], "providers": x["on_demand"]["providers"],
                        "spot": x["spot"]["median"] if x["spot"] else None, "change_12w_pct": x["change_12w_pct"],
                        "series": [p["median"] for p in x["series"]],
                        "listed_median": round(sorted(listed)[len(listed) // 2], 3) if listed else None, "listings": len(listed)})
    return {"rows": out, "source": prices.ATTRIBUTION}


# ---------------- what a real GPU needs before it is listed ----------------

AGENT_FRESH_S = 7 * 86400      # telemetry must have arrived within a week
NETWORK_FRESH_S = 24 * 3600    # FlowMind must have seen the machine on the network within a day
SERVE_FRESH_S = 15 * 60        # the access agent must have checked in within 15 minutes to take rentals


def listing_checks(gid: str) -> list[dict] | None:
    """Real GPUs are listed only after the owner has done the setup. None for synthetic demo GPUs."""
    x = GPUS[gid]; g = x["gpu"]; rep = x["report"]
    if g.get("synthetic", True):
        return None
    a = _agent_of_gpu(gid)
    lvl = eff_level(g) or 0
    now = time.time()
    seen = (a or {}).get("last_seen") or 0
    batches = (g.get("verification") or {}).get("batches", 0)
    serve = (a or {}).get("last_serve") or 0
    rate = g["listing"].get("rent_per_hr") or 0
    def c(key, ok, label, detail, needed="list"):
        return {"key": key, "ok": bool(ok), "label": label, "detail": detail, "needed_for": needed}
    own = json.loads(a["meta"]).get("ownership") if a else None
    basis = (own or {}).get("basis")
    block, review = _platform_flags(a) if a else (None, None)
    own_ok = basis in ("own", "lease_allows") and not block and (not review or (own or {}).get("review") == "approved")
    own_detail = {"own": "Owner confirmed they own this machine.", "lease_allows": "Owner confirmed they lease this physical hardware and the contract allows renting it out.",
                  "test": "Marked as a test machine: verified, but it cannot be rented or bought."}.get(basis,
                  "Confirm under My GPUs > Verified agents that you own this machine or are allowed to rent it out.")
    if block and basis != "test":
        own_detail = f"This machine is on {block}. It belongs to that provider and can only be a test machine."
    elif review and basis in ("own", "lease_allows") and (own or {}).get("review") != "approved":
        own_detail = (f"An admin is checking that it is your own hardware: {review}."
                      if (own or {}).get("review") != "rejected" else f"An admin did not accept the ownership statement: {(own or {}).get('review_note', '')}")
    return [
        c("ownership", own_ok, "Owner may rent or sell this machine", own_detail) | {"test_machine": basis == "test"},
        c("agent", a is not None, "GPUProof agent installed", "The machine was enrolled with its own signing key." if a else "Enroll the machine under My GPUs > Verified agents."),
        c("signed", lvl >= 1, "Signed live telemetry (L1)", f"{batches} signed batches received." if lvl >= 1 else "Run the agent's collect command with --push."),
        c("consistent", lvl >= 2, "Consistency checks pass (L2)", "Signals, timing and chain checks passed." if lvl >= 2 else "Collect at least 3 batches; every check must pass."),
        c("fresh", a is not None and (now - seen < AGENT_FRESH_S or batches > 0 and lvl >= 2 and not seen),
          "Agent reported recently", f"Last report {int((now - seen) / 3600)} h ago." if seen else "No signed check-in recorded yet (older enrollment)."),
        c("report", rep is not None and rep["verdict"] != "failing", "Health report, not failing",
          f"AI verdict: {rep['verdict']} ({rep['score']}%)." if rep else "Run the health check (Reports > Analyze my GPUs)."),
        c("terms", g.get("sla_id") and rate > 0, "Price and SLA set", f"{rate:.2f} $/hr under {g.get('sla_id')}." if rate > 0 else "Set a price and an SLA."),
        *([c("network", (a or {}).get("network_seen") and now - a["network_seen"] < NETWORK_FRESH_S, "Network witness connected (sFlow)",
             f"FlowMind saw this machine's traffic {int((now - a['network_seen']) / 60)} min ago." if (a or {}).get("network_seen")
             else "Connect your network under My GPUs > Verified agents: run hsflowd on the machine and the FlowMind edge collector.")]
          if FM.url() and not g.get("synthetic", True) else []),
        c("access", now - serve < SERVE_FRESH_S, "Access agent online (for rentals)",
          "The serve command checked in within 15 minutes, so renters get real SSH access." if now - serve < SERVE_FRESH_S
          else "Run: sudo python gpuproof_agent.py serve ... on the machine. Without it the GPU can be bought but not rented.", "rent"),
    ]


def is_listed(gid: str, for_what: str = "list") -> bool:
    checks = listing_checks(gid)
    return checks is None or all(c["ok"] for c in checks if c["needed_for"] == "list" or c["needed_for"] == for_what)


def _require_listed(gid: str, for_what: str) -> None:
    _gpu(gid)
    checks = listing_checks(gid)
    if checks is None:
        return
    bad = [c for c in checks if not c["ok"] and c["needed_for"] in ("list", for_what)]
    if bad:
        raise HTTPException(409, f"This GPU is not ready to {for_what}: {bad[0]['label'].lower()} is missing. {bad[0]['detail']}")


def _scoped_rows(scope: str) -> list[dict]:
    if scope == "demo":
        return [r for r in ROWS if r["synthetic"]]
    if scope == "all":
        return [r for r in ROWS if r["synthetic"] or is_listed(r["id"])]
    return [r for r in ROWS if not r["synthetic"] and is_listed(r["id"])]


# ---------------- continuous monitoring and alerts ----------------

import hashlib as _hashlib

from . import monitor as MON
from .sla import draft_terms, Terms as SlaTermsModel
from . import flowmind as FM

MONITOR_EVERY = int(os.environ.get("GPUPROOF_MONITOR_EVERY", "60"))


def _gid_for(owner_ref: str, key: str) -> str:
    return "real-" + _hashlib.sha256((owner_ref + key).encode()).hexdigest()[:8]


def _parse_batch(b: dict):
    try:
        return parse_any(b["payload"])
    except IngestError:
        return None


def _active_rental_for(gid: str) -> dict | None:
    for r in STORE.q("SELECT * FROM rentals WHERE status='active'"):
        if gid in (json.loads(r["gpu_ids"]) or [r["gpu_id"]]):
            return r
    return None


def _terms_for(gid: str, rental: dict | None) -> dict:
    if rental:
        s = STORE.q("SELECT terms FROM slas WHERE rental_id=? ORDER BY created DESC", (rental["id"],), one=True)
        if s:
            return json.loads(s["terms"])
    return draft_terms(GPUS[gid]["gpu"]).model_dump()


def _alert_upsert(gid: str, rule: str, f: dict, rental: dict | None, terms: dict) -> None:
    now = time.time()
    cur = STORE.q("SELECT * FROM alerts WHERE gpu_id=? AND rule=? AND status IN ('open','acked')", (gid, rule), one=True)
    if cur:
        worse = MON.SEV_RANK[f["severity"]] > MON.SEV_RANK[cur["severity"]]
        STORE.q("UPDATE alerts SET severity=?, title=?, detail=?, evidence=?, sla_breach=?, updated=?, status=? WHERE id=?",
                (f["severity"] if worse else cur["severity"], f["title"], f["detail"], json.dumps(f["evidence"]), int(f["sla_breach"]),
                 now, "open" if worse else cur["status"], cur["id"]))
        if worse:
            _explain_async(cur["id"], terms)
        return
    aid = "alr-" + uuid.uuid4().hex[:10]
    STORE.q("INSERT INTO alerts(id,gpu_id,owner_ref,rental_id,rule,severity,status,title,detail,evidence,sla_breach,opened,updated)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, gid, GPUS[gid]["gpu"]["listing"]["owner"], rental["id"] if rental else None, rule, f["severity"], "open",
             f["title"], f["detail"], json.dumps(f["evidence"]), int(f["sla_breach"]), now, now))
    STORE.audit(None, "alert_open", alert=aid, gpu=gid, rule=rule, severity=f["severity"])
    if rental and f["sla_breach"]:   # breaches during a rental open an incident automatically (opened_by 0 = monitor)
        STORE.q("INSERT INTO incidents(id,rental_id,opened_by,opened,text) VALUES(?,?,?,?,?)",
                ("inc-" + uuid.uuid4().hex[:8], rental["id"], 0, now, f"[automatic] {f['title']}. {f['detail']}"))
    _explain_async(aid, terms)


def _resolve(gid: str, rules) -> None:
    for a in STORE.q("SELECT id, rule FROM alerts WHERE gpu_id=? AND status IN ('open','acked')", (gid,)):
        if a["rule"] in rules:
            STORE.q("UPDATE alerts SET status='resolved', resolved=?, updated=? WHERE id=?", (time.time(), time.time(), a["id"]))


def _explain_async(alert_id: str, terms: dict) -> None:
    def run():
        a = STORE.q("SELECT * FROM alerts WHERE id=?", (alert_id,), one=True)
        if not a:
            return
        alert = dict(a) | {"evidence": json.loads(a["evidence"])}
        g = GPUS.get(a["gpu_id"], {}).get("gpu", {})
        ctx = {"gpu": g.get("model"), "rented": bool(a["rental_id"]), "health": (GPUS.get(a["gpu_id"], {}).get("report") or {}).get("verdict")}
        try:
            ai = MON.explain(CLIENT, alert, terms, ctx) | {"model": "mock" if CLIENT.is_mock else getattr(CLIENT, "model", "ember"), "time": time.time()}
        except Exception as e:
            ai = {"error": f"AI explanation unavailable: {str(e)[:120]}"}
        STORE.q("UPDATE alerts SET ai=? WHERE id=?", (json.dumps(ai), alert_id))
    if os.environ.get("GPUPROOF_MONITOR_SYNC") == "1":
        run()
    else:
        threading.Thread(target=run, daemon=True).start()


def monitor_batches(a: dict) -> None:
    """Run the batch rules on this agent's newest batch, per GPU."""
    batches = STORE.docs("batch", a["agent_id"])
    if not batches:
        return
    new, prev = _parse_batch(batches[-1]), _parse_batch(batches[-2]) if len(batches) > 1 else None
    if not new:
        return
    keys = {s.gpu for s in new.samples} | {e.gpu for e in new.events}
    for key in keys:
        gid = _gid_for(a["owner_ref"], key)
        if gid not in GPUS:
            continue
        samples = [(s.t.isoformat(), s.metrics) for s in new.samples if s.gpu == key]
        events = [(e.t.isoformat(), e.xid, e.msg) for e in new.events if e.gpu == key]
        prev_c = {}
        if prev:
            last = [s.metrics for s in prev.samples if s.gpu == key]
            if last:
                prev_c = {k: v for k, v in last[-1].items() if k.endswith("_total")}
        rental = _active_rental_for(gid)
        terms = _terms_for(gid, rental)
        found = MON.batch_findings(samples, events, float(terms.get("max_temp_c", 88)), prev_c)
        for rule, f in found.items():
            _alert_upsert(gid, rule, f, rental, terms)
        _resolve(gid, [r for r in MON.BATCH_RULES if r not in found])


def monitor_tick() -> int:
    now, n = time.time(), 0
    for a in STORE.q("SELECT * FROM agents"):
        for gid in json.loads(a["gpu_ids"] or "[]"):
            if gid not in GPUS:
                continue
            rental = _active_rental_for(gid)
            found = MON.clock_findings(now, a.get("last_seen"), a.get("last_serve"), bool(rental), is_listed(gid), bool(a.get("last_serve")))
            if found:
                terms = _terms_for(gid, rental)
                for rule, f in found.items():
                    _alert_upsert(gid, rule, f, rental, terms)
                    n += 1
            _resolve(gid, [r for r in MON.CLOCK_RULES if r not in found])
    return n


def _monitor_loop():
    while True:
        time.sleep(MONITOR_EVERY)
        try:
            monitor_tick()
        except Exception as e:
            print("monitor tick failed:", e)


if os.environ.get("GPUPROOF_SCHEDULER", "1") == "1" and MONITOR_EVERY > 0:
    threading.Thread(target=_monitor_loop, daemon=True, name="monitor").start()


def _visible_gpus(user: dict) -> set[str] | None:
    if user["role"] == "admin":
        return None
    mine = {r["id"] for r in ROWS if user.get("owner_ref") and r["owner"] == user["owner_ref"]}
    for r in STORE.q("SELECT gpu_ids, gpu_id FROM rentals WHERE renter_id=? AND status IN ('active','awaiting_sla','ended')", (user["id"],)):
        mine |= set(json.loads(r["gpu_ids"]) or [r["gpu_id"]])
    return mine


def _alert_out(a: dict, user: dict) -> dict:
    ai = json.loads(a["ai"]) if a.get("ai") else None
    is_owner = user.get("owner_ref") and a["owner_ref"] == user["owner_ref"]
    if ai and not ai.get("error"):
        ai = {k: v for k, v in ai.items() if k != ("audience_renter" if is_owner else "audience_owner")}
    g = GPUS.get(a["gpu_id"], {}).get("gpu", {})
    return {"id": a["id"], "gpu_id": a["gpu_id"], "model": g.get("model"), "rule": a["rule"], "severity": a["severity"],
            "status": a["status"], "title": a["title"], "detail": a["detail"], "evidence": json.loads(a["evidence"] or "{}"),
            "sla_breach": bool(a["sla_breach"]), "rental_id": a["rental_id"], "opened": a["opened"], "updated": a["updated"],
            "resolved": a["resolved"], "ai": ai, "read": user["id"] in json.loads(a["acked_by"] or "[]"), "you_own": bool(is_owner)}


@app.get("/api/alerts")
def list_alerts(status: str = "open", gpu: str = "", limit: int = 100, user=Depends(need())):
    vis = _visible_gpus(user)
    q = "SELECT * FROM alerts" + (" WHERE status IN ('open','acked')" if status == "open" else "") + " ORDER BY updated DESC LIMIT 500"
    my_rentals = {r["id"] for r in STORE.q("SELECT id FROM rentals WHERE renter_id=?", (user["id"],))}
    def can_see(a):
        if vis is None:
            return True
        if user.get("owner_ref") and a["owner_ref"] == user["owner_ref"]:
            return True
        return a["rental_id"] in my_rentals          # renters: only alerts raised during their own rentals
    rows = [a for a in STORE.q(q) if can_see(a) and (not gpu or a["gpu_id"] == gpu)]
    rows.sort(key=lambda a: (a["status"] == "resolved", -MON.SEV_RANK[a["severity"]], -a["updated"]))
    return {"alerts": [_alert_out(a, user) for a in rows[:max(1, min(limit, 300))]],
            "unread": sum(1 for a in rows if a["status"] != "resolved" and user["id"] not in json.loads(a["acked_by"] or "[]"))}


@app.post("/api/alerts/{alert_id}/ack")
def ack_alert(alert_id: str, user=Depends(need())):
    a = STORE.q("SELECT * FROM alerts WHERE id=?", (alert_id,), one=True)
    vis = _visible_gpus(user)
    if not a or (vis is not None and a["gpu_id"] not in vis):
        raise HTTPException(404, "No such alert.")
    acked = set(json.loads(a["acked_by"] or "[]")) | {user["id"]}
    is_owner = user.get("owner_ref") and a["owner_ref"] == user["owner_ref"]
    status = "acked" if (is_owner or user["role"] == "admin") and a["status"] == "open" else a["status"]
    STORE.q("UPDATE alerts SET acked_by=?, status=? WHERE id=?", (json.dumps(sorted(acked)), status, alert_id))
    return _alert_out(STORE.q("SELECT * FROM alerts WHERE id=?", (alert_id,), one=True), user)


@app.get("/api/gpus/{gid}/live")
def gpu_live(gid: str, user=Depends(need())):
    """Latest readings straight from the newest signed batches, for the live view.
    Renters see it only during their active rental, and only readings from after it started."""
    _gpu(gid)
    role, rental = _viewer_role(gid, user)
    if not role:
        raise HTTPException(403, "Only the owner, an admin, or the current renter can see live data.")
    a = _agent_of_gpu(gid)
    if not a:
        return {"real": False, "points": [], "alerts": []}
    points = []
    for b in STORE.docs("batch", a["agent_id"])[-6:]:
        r = _parse_batch(b)
        if not r:
            continue
        for s_ in r.samples:
            if _gid_for(a["owner_ref"], s_.gpu) == gid:
                points.append({"t": s_.t.isoformat(), **{k: s_.metrics.get(k) for k in ("temp_c", "power_w", "util_pct", "ecc_corr_total")}})
    if role == "renter":
        from datetime import datetime as _dt
        start = rental["activated"] or time.time()
        points = [p for p in points if _dt.fromisoformat(p["t"]).timestamp() >= start - 60]
    terms = _terms_for(gid, rental)
    al = [_alert_out(x, user) for x in STORE.q("SELECT * FROM alerts WHERE gpu_id=? AND status IN ('open','acked')", (gid,))
          if role != "renter" or x["rental_id"] == rental["id"]]
    return {"real": True, "points": points[-240:], "last_data": a.get("last_seen"), "access_agent": a.get("last_serve"),
            "limit_c": terms.get("max_temp_c"), "alerts": al, "rented": bool(rental)}


class OwnershipIn(BaseModel):
    basis: str = Field(pattern="^(own|lease_allows|test)$")
    confirm: bool = False


OWNERSHIP_TEXT = {
    "own": "I own this machine and its GPUs, and I am allowed to rent them out or sell them.",
    "lease_allows": "I lease or finance this physical hardware (it is not a cloud server), and my contract allows me to rent it out to others.",
    "test": "This is a test machine. It must not be rented or sold.",
}


@app.post("/api/owner/agents/{aid}/ownership")
def set_ownership(aid: str, body: OwnershipIn, user=Depends(need_owner)):
    a = _agent(aid, user)
    block, review = _platform_flags(a)
    if body.basis != "test":
        if not body.confirm:
            raise HTTPException(422, "Tick the box to confirm the statement.")
        if block:
            raise HTTPException(409, f"This machine is on {block}. It belongs to that provider, whose terms do not allow "
                                     "reselling it, so it can only be a test machine.")
    rec = {"basis": body.basis, "statement": OWNERSHIP_TEXT[body.basis], "by": user["id"], "time": time.time()}
    if review and body.basis != "test":
        rec |= {"review": "pending", "review_reason": review}
    meta = json.loads(a["meta"]) | {"ownership": rec}
    STORE.q("UPDATE agents SET meta=? WHERE agent_id=?", (json.dumps(meta), aid))
    STORE.audit(user["id"], "ownership_statement", agent=aid, basis=body.basis)
    return {"basis": body.basis, "statement": OWNERSHIP_TEXT[body.basis], "listed": [g for g in json.loads(a["gpu_ids"]) if g in GPUS and is_listed(g)]}


# ---------------- SLA as a document: templates, clauses, GPU-based recommendations, PDF ----------------

from . import sla_doc
from fastapi.responses import Response as _Resp

DOWN_RULES = ("silent", "access_offline", "xid", "ecc_uncorrected")


def _rental_downtime(rid: str) -> dict | None:
    """Downtime during a rental, from GPUProof's own alert records. None before the rental starts."""
    r = STORE.q("SELECT * FROM rentals WHERE id=?", (rid,), one=True)
    if not r or not r["activated"]:
        return None
    start = r["activated"]
    end = min(time.time(), r["ended"] or time.time(), start + r["hours"] * 3600)
    gids = json.loads(r["gpu_ids"]) or [r["gpu_id"]]
    intervals, ids = [], []
    for a in STORE.q("SELECT * FROM alerts WHERE rule IN ('silent','access_offline','xid','ecc_uncorrected')"):
        if a["gpu_id"] not in gids or a["severity"] not in ("serious", "critical"):
            continue
        a0, a1 = max(a["opened"], start), min(a["resolved"] or time.time(), end)
        if a1 > a0:
            intervals.append(round((a1 - a0) / 60, 1)); ids.append(a["id"])
    return {"period_min": max(1, round((end - start) / 60)), "intervals_min": intervals, "alerts": ids}


def _sla_ctx(s: dict) -> dict:
    r = STORE.q("SELECT * FROM rentals WHERE id=?", (s["rental_id"],), one=True) or {}
    gids = json.loads(r.get("gpu_ids") or "[]") or [s["gpu_id"]]
    g = GPUS.get(s["gpu_id"], {}).get("gpu", {})
    renter = STORE.get_user(s["renter_id"])
    a = _agent_of_gpu(s["gpu_id"])
    models = {}
    for gid in gids:
        m = GPUS.get(gid, {}).get("gpu", {}).get("model", "GPU")
        models[m] = models.get(m, 0) + 1
    outages = STORE.q("SELECT COUNT(*) n FROM alerts WHERE gpu_id=? AND rule='silent'", (s["gpu_id"],), one=True)["n"]
    return {"sla_id": s["id"], "rental": s["rental_id"], "owner": s["owner_ref"], "renter": renter["username"] if renter else "renter",
            "gpus": ", ".join(f"{n} x {m}" for m, n in models.items()) + f" ({', '.join(gids[:4])}{'…' if len(gids) > 4 else ''})",
            "hours": r.get("hours", 0), "rate": f"${r.get('rate', 0):.2f}", "level": eff_level(g) or 0,
            "protection": protection_state(a)["state"] if a else ("demo" if g.get("synthetic", True) else "unknown"),
            "multi_node": len({(GPUS.get(x, {}).get("gpu", {}).get("cluster") or {}).get("node") for x in gids}) > 1,
            "access_agent": bool(a and a.get("last_serve") and time.time() - a["last_serve"] < SERVE_FRESH_S) or g.get("synthetic", True),
            "outage_alerts": outages, "synthetic": g.get("synthetic", True)}


@app.get("/api/sla/library")
def sla_library():
    return {"templates": {k: {"label": v["label"], "who": v["who"], "min_level": v["min_level"], "set": v["set"]} for k, v in sla_doc.TEMPLATES.items()},
            "clauses": {k: {"title": c["title"], "why": c["why"], "text": c["text"], "params": c["params"]} for k, c in sla_doc.CLAUSES.items()},
            "benchmarks": sla_doc.BENCHMARKS,
            "sections": {"base": [{"id": i, "title": t, "template": tp} for i, t, tp in sla_doc.BASE_SECTIONS],
                         "end": [{"id": i, "title": t, "template": tp} for i, t, tp in sla_doc.END_SECTIONS]}}


@app.get("/api/slas/{sid}/document")
def sla_document(sid: str, user=Depends(need())):
    s = _sla(sid, user)
    t = Terms(**json.loads(s["terms"])).model_dump()
    ctx = _sla_ctx(s)
    g = GPUS.get(s["gpu_id"], {}).get("gpu", {})
    return {"sections": sla_doc.sections(t, ctx), "recommendations": sla_doc.recommendations(t, g, ctx),
            "compare": sla_doc.compare(t), "context": ctx}


@app.get("/api/slas/{sid}/pdf")
def sla_pdf(sid: str, user=Depends(need())):
    s = _sla(sid, user)
    t = Terms(**json.loads(s["terms"])).model_dump()
    ctx = _sla_ctx(s)
    data = sla_doc.pdf(t, ctx, [("Owner", s["owner_ref"], s["owner_signed"]), ("Renter", ctx["renter"], s["renter_signed"])], s["terms_hash"])
    STORE.audit(user["id"], "sla_pdf", sla=sid)
    return _Resp(data, media_type="application/pdf",
                 headers={"Content-Disposition": f'attachment; filename="{sla_doc.safe_filename("GPUProof-SLA-" + sid)}.pdf"'})



CLOUD_INIT_CLOUDS = {"aws": "AWS", "ec2": "AWS", "gce": "Google Cloud", "azure": "Microsoft Azure", "oracle": "Oracle Cloud",
                     "digitalocean": "DigitalOcean", "hetzner": "Hetzner Cloud", "vultr": "Vultr", "linode": "Linode / Akamai",
                     "akamai": "Linode / Akamai", "openstack": "an OpenStack cloud", "aliyun": "Alibaba Cloud", "ibmcloud": "IBM Cloud",
                     "scaleway": "Scaleway", "exoscale": "Exoscale", "upcloud": "UpCloud", "cloudstack": "a CloudStack cloud",
                     "gridscale": "gridscale", "brightbox": "Brightbox", "e24cloud": "e24cloud", "nwcs": "NWCS", "cloudsigma": "CloudSigma"}


def _platform_flags(a: dict) -> tuple[str | None, str | None]:
    """(blocked: provider whose machine this is, review: reason an admin must check the ownership statement)."""
    caps = json.loads(a["capabilities"]) if a.get("capabilities") else {}
    if caps.get("hosted_notebook"):
        return f"{caps['hosted_notebook']} (detected on the machine)", None
    sig = caps.get("host_signals") or {}
    if sig.get("metadata_service"):
        return f"{sig['metadata_service']} (its cloud metadata service answered on the machine)", None
    ci = str(sig.get("cloud_init") or "").lower()
    if ci in CLOUD_INIT_CLOUDS:
        return f"{CLOUD_INIT_CLOUDS[ci]} (the machine's setup tool says so)", None
    cloud_nic = next((n["kind"] for n in sig.get("nics") or [] if "Amazon" in n.get("kind", "") or "Google" in n.get("kind", "")), None)
    if cloud_nic:
        return f"a cloud network card: {cloud_nic}", None
    if sig.get("default_route_tunnel"):
        return None, f"its internet traffic leaves through a tunnel or VPN ({sig.get('default_route_if')}), so its real network cannot be checked"
    res = (json.loads(a["ip_check"]) if a.get("ip_check") else {}).get("result")
    if res and res["kind"] == "cloud":
        return f"the {res['provider']} network (from its IP address)", None
    if res and res["kind"] == "datacenter":
        return None, f"it connects from {res['provider']}"
    return None, None


@app.get("/api/admin/ownership-reviews")
def ownership_reviews(status: str = "pending", user=Depends(need("admin"))):
    out = []
    for a in STORE.q("SELECT * FROM agents"):
        own = json.loads(a["meta"]).get("ownership") or {}
        if own.get("review") and (status == "all" or own["review"] == status):
            ipc = json.loads(a["ip_check"]) if a.get("ip_check") else {}
            out.append({"agent_id": a["agent_id"], "label": a["label"], "owner": a["owner_ref"], "statement": own.get("statement"),
                        "basis": own.get("basis"), "review": own["review"], "reason": own.get("review_reason"),
                        "ip_checks": ipc.get("checks", []), "gpus": json.loads(a["gpu_ids"] or "[]"), "time": own.get("time")})
    return out


class ReviewIn(BaseModel):
    approve: bool
    note: str = Field("", max_length=300)


@app.post("/api/admin/ownership-reviews/{aid}")
def decide_ownership(aid: str, body: ReviewIn, user=Depends(need("admin"))):
    a = STORE.q("SELECT * FROM agents WHERE agent_id=?", (aid,), one=True)
    own = (json.loads(a["meta"]).get("ownership") or {}) if a else {}
    if not own.get("review"):
        raise HTTPException(404, "Nothing to review for this machine.")
    own |= {"review": "approved" if body.approve else "rejected", "review_note": body.note, "reviewed_by": user["id"], "reviewed": time.time()}
    STORE.q("UPDATE agents SET meta=? WHERE agent_id=?", (json.dumps(json.loads(a["meta"]) | {"ownership": own}), aid))
    STORE.audit(user["id"], "ownership_review", agent=aid, approve=body.approve)
    return {"review": own["review"]}


# ---------------- FlowMind: the network's own view of each machine (sFlow via MCP) ----------------

_WITNESS_CACHE: dict[str, tuple[float, dict]] = {}
NETWORK_EVERY = int(os.environ.get("GPUPROOF_NETWORK_EVERY", "300"))


def _machine_ips(a: dict) -> list[str]:
    from . import ipowner
    ips = [a["last_ip"]] if a.get("last_ip") else []
    meta = json.loads(a["meta"])
    for h in [meta.get("public_host")] + list(meta.get("network_ips") or []):
        if h:
            ips += [h] if re.fullmatch(r"[0-9a-fA-F.:]+", h) else ipowner.resolve(h)
    return list(dict.fromkeys(ips))[:6]


def _witness(a: dict, max_age: float = 60) -> dict:
    if not FM.url():
        return {"enabled": False}
    hit = _WITNESS_CACHE.get(a["agent_id"])
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    ips = _machine_ips(a)
    if not ips:
        return {"enabled": True, "error": "No address known for this machine yet; it appears after the agent checks in."}
    key = _owner_reader_key(a["owner_ref"])
    if FM.api_url() and not key:
        return {"enabled": True, "connected": False, "ips": ips,
                "error": "The owner has not connected this network to FlowMind yet (My GPUs > Verified agents > Connect network)."}
    try:
        w = FM.witness(ips, window_minutes=15, tenant_key=key)
    except FM.FlowMindError as e:
        w = {"enabled": True, "error": str(e)[:200], "ips": ips}
    if w.get("seen"):
        STORE.q("UPDATE agents SET network_seen=? WHERE agent_id=?", (time.time(), a["agent_id"]))
    _WITNESS_CACHE[a["agent_id"]] = (time.time(), w)
    return w


def _viewer_role(gid: str, user: dict) -> tuple[str | None, dict | None]:
    """('admin' | 'owner' | 'renter', active rental). Renters count only while their rental is active."""
    rental = _active_rental_for(gid)
    if user["role"] == "admin":
        return "admin", rental
    if user.get("owner_ref") and GPUS[gid]["gpu"]["listing"]["owner"] == user["owner_ref"]:
        return "owner", rental
    if rental and rental["renter_id"] == user["id"]:
        return "renter", rental
    return None, rental


def _evidence_versions(gid: str, user: dict) -> list[dict]:
    """Every document checked for this GPU that this user may see, oldest first, numbered as versions.
    The GPU's owner and admins see all; anyone else sees the ones they uploaded."""
    owner = GPUS.get(gid, {}).get("gpu", {}).get("listing", {}).get("owner")
    rows = [d for d in STORE.docs("evidence") if d.get("gpu_id") == gid and
            (user["role"] == "admin" or user.get("owner_ref") == owner or d.get("by") in (None, user["id"]))]
    rows.sort(key=lambda d: d.get("time", 0))
    for i, d in enumerate(rows, 1):
        d.setdefault("version", i)
        d.setdefault("key", d.get("id"))
    return rows


@app.get("/api/gpus/{gid}/evidence")
def evidence_history(gid: str, user=Depends(need())):
    _gpu(gid)
    vs = _evidence_versions(gid, user)
    return {"versions": [{k: v.get(k) for k in ("id", "version", "previous", "time", "filename", "kind", "verdict", "counts", "summary",
                                                 "history", "history_summary", "model")} for v in reversed(vs)],
            "reference": {"spec": EV_spec(gid), "xid_source": __import__("gpuproof.evidence", fromlist=["REF"]).REF["xid_source"]}}


def EV_spec(gid: str) -> dict | None:
    from .evidence import spec
    return spec(GPUS[gid]["gpu"]["model"]) if gid in GPUS else None


class EvidenceIn(BaseModel):
    filename: str = Field("document", max_length=200)
    mime: str = Field("text/plain", max_length=100)
    data_b64: str = Field("", max_length=8_200_000)
    text: str = Field("", max_length=60_000)


@app.post("/api/gpus/{gid}/evidence")
def check_evidence(gid: str, body: EvidenceIn, user=Depends(need())):
    """Drop in anything: a screenshot, photo, log or PDF about this GPU is read by Ember, every claim is
    re-read by an Ember skeptic, and code compares the surviving claims with the GPU's signed record."""
    from . import evidence as EV
    x = _gpu(gid)
    if body.data_b64:
        try:
            data = base64.b64decode(body.data_b64, validate=True)
        except Exception:
            raise HTTPException(422, "The file could not be read.")
    else:
        data = body.text.encode()
    if not data.strip():
        raise HTTPException(422, "Add a file or paste some text.")
    if len(data) > EV.MAX_BYTES:
        raise HTTPException(413, "File is larger than 6 MB.")
    mime = body.mime.lower()
    if mime not in EV.IMAGE_TYPES | {"application/pdf"} and not mime.startswith("text/") and mime not in ("application/json", "application/octet-stream", ""):
        raise HTTPException(415, "Use an image (PNG, JPEG, WebP), a PDF, or a text log.")
    if mime in ("application/octet-stream", "", "application/json"):
        mime = "text/plain"
    key = hashlib.sha256(gid.encode() + data).hexdigest()
    earlier = _evidence_versions(gid, user)
    same = [v for v in earlier if v.get("key") == key]
    if same:
        return same[-1]
    try:
        res = EV.check_document(CLIENT, x["gpu"], EV.content_parts(mime, data, body.filename[:200]))
    except (BudgetExceeded, LLMError) as e:
        _model_error(e)
    except Exception as e:
        raise HTTPException(502, f"The AI answer could not be read: {str(e)[:150]}")
    out = res | {"id": key[:16], "key": key, "gpu_id": gid, "filename": body.filename[:200], "mime": mime, "bytes": len(data), "time": time.time(),
                 "by": user["id"], "version": len(earlier) + 1, "previous": earlier[-1]["id"] if earlier else None,
                 "note": "Ember read the document, an Ember skeptic re-checked every reading, and code compared each claim with the signed record."}
    out["history"] = EV.compare_history(earlier, out)
    out["history_summary"] = EV.explain_history(CLIENT, out["history"]) if out["history"] else ""
    STORE.append_doc("evidence", key, out)
    STORE.audit(user["id"], "evidence_check", gpu=gid, verdict=out["verdict"], **out["counts"])
    return out


@app.get("/api/gpus/{gid}/network")
def gpu_network(gid: str, user=Depends(need())):
    """Owner: totals and anomalies; during a rental the renter's peer addresses are hidden.
    Renter: full detail, only while their rental is active. Admin: everything."""
    _gpu(gid)
    role, rental = _viewer_role(gid, user)
    if not role:
        raise HTTPException(403, "Only the owner, an admin, or the current renter can see network data.")
    a = _agent_of_gpu(gid)
    if not a:
        return {"enabled": bool(FM.url()), "error": "Demo GPU: no machine on a network."}
    w = dict(_witness(a))
    if role == "owner" and rental and w.get("peers"):
        mine = set(w.get("ips") or [])
        w["peers"] = [p | {"src": p["src"] if p["src"] in mine else "renter's peer (hidden)",
                           "dst": p["dst"] if p["dst"] in mine else "renter's peer (hidden)"} for p in w["peers"]]
        w["privacy_note"] = "The machine is rented: the addresses it talks to are hidden from the owner. Totals and anomalies stay visible."
    if role == "renter":
        mins = max(1, int((time.time() - (rental["activated"] or time.time())) / 60))
        if mins < (w.get("window_minutes") or 15):
            w["note"] = f"Your rental started {mins} min ago; earlier traffic in this window may not be yours."
    w["viewer"] = role
    return w


def network_tick() -> int:
    """Every few minutes: ask FlowMind about machines with live rentals; open/resolve network alerts."""
    if not FM.url():
        return 0
    n = 0
    for a in STORE.q("SELECT * FROM agents"):
        gids = [g for g in json.loads(a["gpu_ids"] or "[]") if g in GPUS]
        rentals = {g: _active_rental_for(g) for g in gids}
        basis = (json.loads(a["meta"]).get("ownership") or {}).get("basis")
        if not any(rentals.values()):
            if basis in ("own", "lease_allows"):      # keep the listing's network check fresh
                _witness(a, max_age=NETWORK_EVERY / 2)
            continue
        w = _witness(a, max_age=NETWORK_EVERY / 2)
        fresh = bool(a.get("last_seen") and time.time() - a["last_seen"] < 900)
        for gid in gids:
            found = MON.network_findings(w, bool(rentals[gid]), fresh)
            if found:
                terms = _terms_for(gid, rentals[gid])
                for rule, f in found.items():
                    _alert_upsert(gid, rule, f, rentals[gid], terms)
                    n += 1
            if not w.get("error"):
                _resolve(gid, [r for r in MON.NETWORK_RULES if r not in found])
    return n


def _network_loop():
    while True:
        time.sleep(NETWORK_EVERY)
        try:
            network_tick()
        except Exception as e:
            print("network tick failed:", e)


if os.environ.get("GPUPROOF_SCHEDULER", "1") == "1" and NETWORK_EVERY > 0:
    threading.Thread(target=_network_loop, daemon=True, name="network").start()



# ---------------- owners connect their network to FlowMind (one tenant each) ----------------

def _fernet():
    import base64
    from cryptography.fernet import Fernet
    from .verify import _secret
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"flowmind-keys" + _secret(DATA)).digest()))


def _owner_reader_key(owner_ref: str) -> str | None:
    raw = STORE.kv_get(f"flowmind:{owner_ref}")
    if not raw:
        return None
    try:
        return _fernet().decrypt(json.loads(raw)["reader"].encode()).decode()
    except Exception:
        return None


@app.get("/api/owner/network")
def owner_network(user=Depends(need_owner)):
    raw = STORE.kv_get(f"flowmind:{user['owner_ref']}")
    info = json.loads(raw) if raw else None
    machines = [{"agent_id": a["agent_id"], "label": a["label"], "ips": _machine_ips(a),
                 "network_seen": a.get("network_seen")} for a in STORE.q("SELECT * FROM agents WHERE owner_ref=?", (user["owner_ref"],))]
    return {"enabled": bool(FM.url()), "configured": bool(FM.api_url()), "connected": bool(info),
            "tenant": info and info.get("tenant_id"), "connected_at": info and info.get("time"),
            "api_url": FM.api_url(), "machines": machines}


@app.post("/api/owner/network/connect")
def owner_network_connect(user=Depends(need_owner)):
    """Create (or re-key) this owner's FlowMind tenant. The edge key is shown once; GPUProof keeps the read key, encrypted."""
    slug = re.sub(r"[^a-z0-9-]", "-", f"gpuproof-{user['owner_ref']}".lower())[:60]
    try:
        t = FM.provision_tenant(slug, f"GPUProof owner {user['owner_ref']}")
    except FM.FlowMindError as e:
        raise HTTPException(503, str(e))
    STORE.kv_set(f"flowmind:{user['owner_ref']}", json.dumps({"tenant_id": t["tenant_id"], "slug": slug, "time": time.time(),
                                                               "reader": _fernet().encrypt(t["reader_key"].encode()).decode()}))
    for a in STORE.q("SELECT agent_id FROM agents WHERE owner_ref=?", (user["owner_ref"],)):
        _WITNESS_CACHE.pop(a["agent_id"], None)
    STORE.audit(user["id"], "flowmind_connect", tenant=t["tenant_id"])
    return {"edge_key": t["edge_key"], "tenant": t["tenant_id"], "api_url": FM.api_url(),
            "note": "Copy this key now. It is shown once; connecting again issues a new key and turns the old one off."}
