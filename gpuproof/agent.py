"""Health agent: Ember reads one GPU, code checks every number it cites."""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .llm import BudgetExceeded, LLMError, parse_json
from .synth import DAY_FIELDS, render_for_model

VERDICTS = ["healthy", "watch", "risky", "failing"]
CATEGORIES = ["thermal", "memory", "bus", "pcie", "power", "wear", "sla_age"]
SEVERITIES = ["low", "med", "high"]
FIT_FOR = ["inference", "training", "dev"]

ANALYZE_SYSTEM = """You check the health of one used GPU for a buyer. Read the telemetry, events, age and SLA.
Return one JSON object only.

Rules (apply exactly, overall verdict = worst issue found, else healthy):
- bus: an event with Xid 79 (fallen off the bus) -> failing.
- memory: sum of ecc_uncorr over all days >= 10, or remapped_rows >= 8 on any day -> failing.
  Else ecc_uncorr > 0 on any day or remapped_rows > 0 on any day -> risky.
  Else ecc_corr > 50 on any day -> watch.
- thermal: temp_max >= 92 or thr_thermal_min >= 60 on any day -> risky.
  Else temp_max >= 87 or thr_thermal_min >= 10 on any day -> watch.
- pcie: pcie_width < 16 on any day -> risky. Else pcie_replays >= 50 on any day -> watch.
- power: thr_power_min >= 30 on any day -> watch.
- wear: power_on_hours >= 20000 -> watch.
- sla_age: age_months greater than the SLA warranty months -> watch.
Values below these limits are normal. Do not report them.

Evidence: every issue cites 1 to 3 exact values copied from the data.
ref is "dN.field" (N = day 1..7, field = a column name), "En" (event id), "age_months" or "power_on_hours".
value is the number from the data. For an event, value is the event day.

score: 0-100 health (healthy 85-100, watch 60-84, risky 30-59, failing 0-29).
fit_for: subset of ["inference","training","dev"]. healthy -> all three; watch -> inference, dev;
risky -> dev; failing -> [].
summary: two short plain sentences a non-expert buyer understands.

Schema:
{"verdict":"healthy|watch|risky|failing","score":0,"fit_for":[],
 "issues":[{"category":"thermal|memory|bus|pcie|power|wear|sla_age","severity":"low|med|high",
   "claim":"short sentence","evidence":[{"ref":"d6.temp_max","value":93.4}]}],
 "sla":{"in_warranty":true,"violations":["short text"]},
 "summary":"..."}"""

SECOND_SYSTEM = """You are a second reviewer of a used-GPU health report. You see the raw data and the
first report. Check whether the verdict follows these rules (worst issue wins):
bus Xid 79 -> failing. memory: ecc_uncorr total >= 10 or remapped_rows >= 8 -> failing; any ecc_uncorr or
remapped_rows -> risky; ecc_corr > 50 -> watch. thermal: temp_max >= 92 or thr_thermal_min >= 60 -> risky;
temp_max >= 87 or thr_thermal_min >= 10 -> watch. pcie: width < 16 -> risky; replays >= 50 -> watch.
power: thr_power_min >= 30 -> watch. wear: power_on_hours >= 20000 -> watch.
sla_age: age_months > warranty months -> watch.
Return JSON only: {"agree":true,"reason":"one short sentence","suggested_verdict":"healthy|watch|risky|failing"}"""

ANALYZE_MAX_TOKENS = 1400
SECOND_MAX_TOKENS = 1500


# ---------- evidence check ----------

_REF_DAY = re.compile(r"^d([1-7])\.([a-z_]+)$")
_REF_EVENT = re.compile(r"^E(\d+)$")


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 0.51 or abs(a - b) <= 0.01 * abs(b)


def lookup_ref(ref: str, g: dict):
    """Return the true value behind a ref, or None if the ref is not valid."""
    ref = (ref or "").strip()
    m = _REF_DAY.match(ref)
    if m:
        n, field = int(m.group(1)), m.group(2)
        if field not in DAY_FIELDS or n > len(g["days"]):
            return None
        return float(g["days"][n - 1][field])
    m = _REF_EVENT.match(ref)
    if m:
        for e in g["events"]:
            if e["id"] == ref:
                return float(e["day"])
        return None
    if ref in ("age_months", "power_on_hours"):
        return float(g[ref])
    return None


def warranty_months(sla_text: str) -> int | None:
    m = re.search(r"warranty (\d+) months", sla_text)
    return int(m.group(1)) if m else None


def verify_evidence(report: dict, g: dict) -> dict:
    """Mark each evidence item verified or not, drop what the data does not back.

    Issues with no verified evidence are removed. A non-healthy verdict left with
    no supported issue is downgraded to watch. Warranty status is computed here,
    not trusted from the model.
    """
    checked = bad = 0
    kept_issues = []
    for issue in report.get("issues") or []:
        good = []
        for ev in issue.get("evidence") or []:
            checked += 1
            truth = lookup_ref(str(ev.get("ref", "")), g)
            claimed = _num(ev.get("value"))
            if truth is not None and claimed is not None and _close(claimed, truth):
                good.append({"ref": ev["ref"], "value": truth, "verified": True})
            else:
                bad += 1
        if good:
            issue["evidence"] = good
            kept_issues.append(issue)
    report["issues"] = kept_issues
    report["evidence_checked"] = checked
    report["evidence_bad"] = bad
    report["downgraded"] = False
    if report["verdict"] != "healthy" and not kept_issues:
        report["verdict"] = "watch"
        report["downgraded"] = True

    months = warranty_months(g["sla_text"])
    sla = report.get("sla") if isinstance(report.get("sla"), dict) else {}
    if months is not None:
        sla["in_warranty"] = g["age_months"] <= months
        sla["warranty_months"] = months
    sla["violations"] = [str(v) for v in (sla.get("violations") or [])][:5]
    report["sla"] = sla
    return report


def normalize(raw: dict) -> dict:
    """Coerce model output to the section 5.2 shape. Raises ValueError if hopeless."""
    verdict = str(raw.get("verdict", "")).lower().strip()
    if verdict not in VERDICTS:
        raise ValueError(f"bad verdict {verdict!r}")
    try:
        score = int(round(float(raw.get("score", 0))))
    except (TypeError, ValueError):
        score = 0
    issues = []
    for it in raw.get("issues") or []:
        if not isinstance(it, dict):
            continue
        cat = str(it.get("category", "")).lower()
        if cat not in CATEGORIES:
            continue
        sev = str(it.get("severity", "med")).lower()
        issues.append({
            "category": cat,
            "severity": sev if sev in SEVERITIES else "med",
            "claim": str(it.get("claim", ""))[:240],
            "evidence": [e for e in (it.get("evidence") or []) if isinstance(e, dict)][:4],
        })
    return {
        "verdict": verdict,
        "score": max(0, min(100, score)),
        "fit_for": [f for f in (raw.get("fit_for") or []) if f in FIT_FOR],
        "issues": issues,
        "sla": raw.get("sla") if isinstance(raw.get("sla"), dict) else {},
        "summary": str(raw.get("summary", ""))[:600],
    }


# ---------- model calls ----------

def analyze_one(client, g: dict, second_opinion: bool = True) -> dict:
    user = render_for_model(g)
    last_err = None
    for attempt in range(2):
        reply = client.chat("analyze", ANALYZE_SYSTEM, user, ANALYZE_MAX_TOKENS + attempt * 600)
        try:
            report = normalize(parse_json(reply.text))
            break
        except (ValueError, json.JSONDecodeError, AttributeError) as e:
            last_err = e
    else:
        raise LLMError(f"unparseable output after retry: {last_err}")

    verify_evidence(report, g)
    report["model_source"] = "mock" if getattr(client, "is_mock", False) else getattr(client, "model", "ember")
    report["analyzed_at"] = time.time()
    if second_opinion and report["verdict"] != "healthy":
        report["second_opinion"] = get_second_opinion(client, g, report)
    else:
        report["second_opinion"] = None
    return report


def get_second_opinion(client, g: dict, report: dict) -> dict:
    first = {"verdict": report["verdict"],
             "issues": [{"category": i["category"], "claim": i["claim"],
                         "evidence": [e["ref"] + "=" + str(e["value"]) for e in i["evidence"]]}
                        for i in report["issues"]]}
    user = render_for_model(g) + "\n\nFirst report:\n" + json.dumps(first)
    try:
        for attempt in range(2):     # one retry with more room if the answer was cut off
            reply = client.chat("second_opinion", SECOND_SYSTEM, user, SECOND_MAX_TOKENS + attempt * 1000)
            try:
                raw = parse_json(reply.text)
                break
            except (ValueError, json.JSONDecodeError):
                if attempt:
                    raise
        sv = str(raw.get("suggested_verdict", report["verdict"])).lower()
        if sv not in VERDICTS:
            sv = report["verdict"]
        agree = bool(raw.get("agree", sv == report["verdict"])) and sv == report["verdict"]
        return {"agree": agree, "reason": str(raw.get("reason", ""))[:300], "suggested_verdict": sv}
    except BudgetExceeded:
        raise
    except Exception as e:  # second opinion is best effort
        return {"agree": None, "reason": f"second opinion failed: {e}"[:300],
                "suggested_verdict": None}


# ---------- scan ----------

def load_verdicts(path: Path) -> dict[str, dict]:
    out = {}
    if path.exists():
        for line in path.open():
            if line.strip():
                row = json.loads(line)
                out[row["id"]] = row
    return out


def scan(client, fleet: list[dict], out_path: Path, limit: int | None = None,
         workers: int = 4, second_opinion: bool = True, log=print) -> dict:
    done = load_verdicts(out_path)
    # Failed rows are retried on the next run.
    done = {k: v for k, v in done.items() if v.get("status") == "ok"}
    todo = [g for g in fleet if g["id"] not in done]
    if limit is not None:
        todo = todo[:limit]
    log(f"{len(done)} already done, {len(todo)} to scan, workers={workers}, "
        f"mode={'MOCK' if client.is_mock else 'LIVE ' + getattr(client, 'model', '')}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    stats = {"ok": 0, "failed": 0, "stopped": False}
    stop = threading.Event()
    t0 = time.time()

    def work(g):
        if stop.is_set():
            return None
        try:
            rep = analyze_one(client, g, second_opinion)
            return {"id": g["id"], "status": "ok", "report": rep}
        except BudgetExceeded as e:
            stop.set()
            return {"id": g["id"], "status": "budget", "error": str(e)}
        except Exception as e:
            return {"id": g["id"], "status": "failed", "error": str(e)[:500]}

    with ThreadPoolExecutor(max_workers=workers) as pool, out_path.open("a") as f:
        futs = [pool.submit(work, g) for g in todo]
        for n, fut in enumerate(as_completed(futs), 1):
            row = fut.result()
            if row is None:
                continue
            if row["status"] == "budget":
                if not stats["stopped"]:
                    log(f"BUDGET GUARD STOPPED THE SCAN: {row['error']}")
                stats["stopped"] = True
                continue
            with lock:
                f.write(json.dumps(row) + "\n")
                f.flush()
            stats["ok" if row["status"] == "ok" else "failed"] += 1
            if n % 20 == 0 or n == len(todo):
                log(f"  {n}/{len(todo)}  ok={stats['ok']} failed={stats['failed']}  "
                    f"spend=${client.budget.spent:.4f}  {time.time() - t0:.0f}s")
    stats["seconds"] = round(time.time() - t0, 1)
    stats["spent_usd"] = client.budget.spent
    return stats


# ---------- eval ----------

def evaluate(fleet: list[dict], verdicts: dict[str, dict]) -> dict:
    rank = {v: i for i, v in enumerate(VERDICTS)}
    n = exact = within = failed = 0
    faulty = caught = 0
    healthy_total = false_alarm = 0
    ev_checked = ev_bad = shown = shown_unverified = 0
    so_total = so_disagree = 0
    confusion = {t: {p: 0 for p in VERDICTS} for t in VERDICTS}
    for g in fleet:
        row = verdicts.get(g["id"])
        if row is None:
            continue
        n += 1
        if row.get("status") != "ok":
            failed += 1
            continue
        rep, truth = row["report"], g["truth"]
        pv, tv = rep["verdict"], truth["verdict"]
        confusion[tv][pv] += 1
        exact += pv == tv
        within += abs(rank[pv] - rank[tv]) <= 1
        ev_checked += rep.get("evidence_checked", 0)
        ev_bad += rep.get("evidence_bad", 0)
        for i in rep["issues"]:
            for e in i["evidence"]:
                shown += 1
                shown_unverified += e.get("verified") is not True
        if tv == "healthy":
            healthy_total += 1
            false_alarm += pv != "healthy"
        else:
            faulty += 1
            cats = {i["category"] for i in rep["issues"]}
            caught += pv != "healthy" and truth["category"] in cats
        so = rep.get("second_opinion")
        if so and so.get("agree") is not None:
            so_total += 1
            so_disagree += not so["agree"]
    ok = n - failed
    pct = lambda a, b: round(100 * a / b, 1) if b else None
    return {
        "scanned": n, "parsed_ok": ok, "failure_rate_pct": pct(failed, n),
        "exact_verdict_pct": pct(exact, ok), "within_one_pct": pct(within, ok),
        "fault_recall_pct": pct(caught, faulty), "false_alarm_pct": pct(false_alarm, healthy_total),
        "evidence_checked": ev_checked, "evidence_dropped": ev_bad,
        "evidence_dropped_pct": pct(ev_bad, ev_checked),
        "evidence_shown": shown,
        "unverified_evidence_shown_pct": pct(shown_unverified, shown) if shown else 0.0,
        "second_opinion_calls": so_total, "second_opinion_disagree": so_disagree,
        "confusion_truth_by_pred": confusion,
    }
