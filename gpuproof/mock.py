"""Offline fake model. FOR TESTS ONLY.

Its output must never be used in the demo or submission. It writes to
traces/trace_mock.jsonl and costs $0. It applies the rubric with a little
seeded noise (missed faults, wrong values) so the eval and the evidence check
have something to catch.
"""
from __future__ import annotations

import hashlib
import json
import re

from .llm import TRACE_DIR, Reply, Tracer, estimate_input_tokens, trace_safe
from .synth import DAY_FIELDS

RANK = ["healthy", "watch", "risky", "failing"]


def _h(s: str) -> int:
    return int(hashlib.sha256(s.encode()).hexdigest(), 16)


def parse_rendered(text: str) -> dict:
    g = {"days": [], "events": []}
    m = re.search(r"GPU (\S+) \| model (.+?) \| age_months (\d+) \| power_on_hours (\d+)", text)
    g["id"], g["model"] = m.group(1), m.group(2)
    g["age_months"], g["power_on_hours"] = int(m.group(3)), int(m.group(4))
    w = re.search(r"warranty (\d+) months", text)
    g["warranty"] = int(w.group(1)) if w else 999
    for line in text.splitlines():
        dm = re.match(r"^d(\d) \| (.+)$", line)
        if dm:
            vals = [float(x) for x in dm.group(2).split()]
            g["days"].append({"d": int(dm.group(1)), **dict(zip(DAY_FIELDS, vals))})
        em = re.match(r"^(E\d+) day(\d+): (.+)$", line)
        if em:
            g["events"].append({"id": em.group(1), "day": int(em.group(2)), "msg": em.group(3)})
    return g


def rubric_issues(g: dict) -> list[tuple[str, str, str, list]]:
    """(category, verdict, claim, evidence) per rule hit."""
    out = []
    days = g["days"]

    def first(pred, field):
        for d in days:
            if pred(d):
                return {"ref": f"d{d['d']}.{field}", "value": d[field]}
        return None

    for e in g["events"]:
        if "Xid 79" in e["msg"]:
            out.append(("bus", "failing", "The GPU dropped off the bus.",
                        [{"ref": e["id"], "value": e["day"]}]))
    tot_unc = sum(d["ecc_uncorr"] for d in days)
    max_rows = max(d["remapped_rows"] for d in days)
    if tot_unc >= 10 or max_rows >= 8:
        ev = first(lambda d: d["remapped_rows"] == max_rows, "remapped_rows")
        out.append(("memory", "failing", "Many uncorrectable memory errors and remapped rows.", [ev]))
    elif tot_unc > 0 or max_rows > 0:
        ev = first(lambda d: d["ecc_uncorr"] > 0, "ecc_uncorr") or \
            first(lambda d: d["remapped_rows"] > 0, "remapped_rows")
        out.append(("memory", "risky", "Uncorrectable memory errors seen.", [ev]))
    elif any(d["ecc_corr"] > 50 for d in days):
        out.append(("memory", "watch", "High corrected memory errors.",
                    [first(lambda d: d["ecc_corr"] > 50, "ecc_corr")]))
    if any(d["temp_max"] >= 92 or d["thr_thermal_min"] >= 60 for d in days):
        out.append(("thermal", "risky", "Runs too hot and throttles.",
                    [first(lambda d: d["temp_max"] >= 92 or d["thr_thermal_min"] >= 60, "temp_max")]))
    elif any(d["temp_max"] >= 87 or d["thr_thermal_min"] >= 10 for d in days):
        out.append(("thermal", "watch", "Runs warm.",
                    [first(lambda d: d["temp_max"] >= 87 or d["thr_thermal_min"] >= 10, "temp_max")]))
    if any(d["pcie_width"] < 16 for d in days):
        out.append(("pcie", "risky", "PCIe link dropped below x16.",
                    [first(lambda d: d["pcie_width"] < 16, "pcie_width")]))
    elif any(d["pcie_replays"] >= 50 for d in days):
        out.append(("pcie", "watch", "Many PCIe replays.",
                    [first(lambda d: d["pcie_replays"] >= 50, "pcie_replays")]))
    if any(d["thr_power_min"] >= 30 for d in days):
        out.append(("power", "watch", "Often power throttled.",
                    [first(lambda d: d["thr_power_min"] >= 30, "thr_power_min")]))
    if g["power_on_hours"] >= 20000:
        out.append(("wear", "watch", "High power-on hours.",
                    [{"ref": "power_on_hours", "value": g["power_on_hours"]}]))
    if g["age_months"] > g["warranty"]:
        out.append(("sla_age", "watch", "Out of warranty.",
                    [{"ref": "age_months", "value": g["age_months"]}]))
    return out


def mock_analyze(user: str) -> dict:
    g = parse_rendered(user)
    hits = rubric_issues(g)
    noise = _h(g["id"]) % 100
    if hits and noise < 5:
        hits = hits[1:]  # miss a fault
    verdict = max((h[1] for h in hits), key=RANK.index, default="healthy")
    if noise in (5, 6, 7) and verdict != "healthy":
        verdict = RANK[RANK.index(verdict) - 1]  # under-call severity
    issues = []
    for cat, v, claim, ev in hits:
        ev = [dict(e) for e in ev if e]
        if noise == 97 and ev:
            ev[0]["value"] = float(ev[0]["value"]) + 7  # wrong number, should be dropped
        issues.append({"category": cat, "severity": {"watch": "low", "risky": "med"}.get(v, "high"),
                       "claim": claim, "evidence": ev})
    score = {"healthy": 92, "watch": 72, "risky": 45, "failing": 15}[verdict]
    fit = {"healthy": ["inference", "training", "dev"], "watch": ["inference", "dev"],
           "risky": ["dev"], "failing": []}[verdict]
    return {"verdict": verdict, "score": score, "fit_for": fit, "issues": issues,
            "sla": {"in_warranty": g["age_months"] <= g["warranty"], "violations": []},
            "summary": f"[MOCK] This GPU looks {verdict}. Mock output, not a real analysis."}


def mock_second(user: str) -> dict:
    data, _, first = user.partition("\n\nFirst report:\n")
    g = parse_rendered(data)
    hits = rubric_issues(g)
    v = max((h[1] for h in hits), key=RANK.index, default="healthy")
    fv = json.loads(first)["verdict"]
    return {"agree": v == fv, "reason": "[MOCK] rubric check", "suggested_verdict": v}


_PORTS = {"ssh": "22", "http": "80", "https": "443", "jupyter": "8888", "rdp": "3389"}
_IP = r"(\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?)"


def mock_rules(user: str) -> dict:
    text = user.split("Text:", 1)[-1]
    rules = []
    for sent in re.split(r"(?:\.\s+|\.$|;|\n)+", text.strip()):
        s = sent.strip().lower()
        if not s:
            continue
        action = "deny" if re.search(r"\b(block|deny|no|never|disallow|don't|do not)\b", s) else "allow"
        direction = "outbound" if re.search(r"\b(outbound|outgoing|to the internet|egress)\b", s) \
            else "inbound"
        ports = "any"
        for name, p in _PORTS.items():
            if name in s:
                ports = p
        pm = re.search(r"ports? (\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+)*)", s)
        if pm:
            ports = pm.group(1).replace(" ", "")
        protocol = "udp" if "udp" in s else ("icmp" if "ping" in s or "icmp" in s else
                                             ("tcp" if ports != "any" or "tcp" in s else "any"))
        im = re.search(_IP, s)
        hm = re.search(r"\b(?:from|to) ([a-z0-9-]+(?:\.[a-z0-9-]+)+)\b", s)
        if im:
            peer = {"type": "cidr", "value": im.group(1)}
        elif hm and not re.match(_IP, hm.group(1)):
            peer = {"type": "host", "value": hm.group(1)}
        else:
            peer = {"type": "any", "value": "any"}
        rules.append({"action": action, "direction": direction, "protocol": protocol,
                      "ports": ports, "peer": peer, "source_text": sent.strip(),
                      "note": "[MOCK] keyword parse"})
    return {"rules": rules}


def mock_explain(user: str) -> dict:
    items = json.loads(user.split("Conflicts:", 1)[-1])
    return {"explanations": [
        {"index": c["index"],
         "explanation": "[MOCK] The renter asked to allow traffic the owner blocks. The owner's rule wins.",
         "proposal": c.get("proposal_text") or "Drop the renter rule."} for c in items]}


def mock_sla(user: str) -> dict:
    findings = json.loads(user.split("Findings (computed by code, final):\n", 1)[1].split("\nService credit")[0])
    bad = [f for f in findings if f["status"] == "breach"]
    return {"summary": "[MOCK] " + (f"{len(bad)} SLA term(s) were broken: " + "; ".join(f["text"] for f in bad)
                                     if bad else "Every measured SLA term was met this week."),
            "actions": {"owner": "[MOCK] Fix the listed problems or offer a replacement GPU." if bad else "[MOCK] Nothing to do.",
                        "renter": "[MOCK] You can claim the service credit." if bad else "[MOCK] Nothing to do."},
            "evidence": []}


def mock_readiness(user: str) -> dict:
    d = json.loads(user)
    probs = d["problems"]
    worst = [p for p in probs if p["status"] == "fail"] or probs
    return {"summary": f"[MOCK] {d['verdict'].replace('_', ' ')}: {len(probs)} item(s) need attention; biggest is '{worst[0]['check']}'.",
            "actions": [p["fix"] or p["check"] for p in worst[:3]]}


def mock_advisor(user: str) -> dict:
    import re as _r
    facts = json.loads(user.split("FACTS:\n", 1)[1].split("\n\nDOCUMENT", 1)[0])
    doc = user.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
    answers = json.loads(user.split("EARLIER QUESTIONS:\n", 1)[1] or "[]")
    problems, questions, proposals = [], [], []
    f = facts.get("findings", {})
    if f.get("metadata_open"):
        problems.append({"title": "Cloud metadata reachable", "detail": "Renters can reach 169.254.169.254.", "evidence": "findings.metadata_open"})
        proposals.append({"title": "Block metadata and RDP", "why": "Stops credential theft and remote desktop exposure.",
                          "action": {"type": "set_security_rules", "gpu_ids": "all",
                                     "text": "Block outbound traffic to 169.254.169.254/32. Block inbound port 3389."}})
    if f.get("loose_scope"):
        proposals.append({"title": "Tighten renter limits", "why": "Renters should only open named networks.",
                          "action": {"type": "set_renter_limits", "gpu_ids": "all", "inbound_ports": "22,8888",
                                     "protocols": ["tcp"], "require_specific_source": True, "min_prefix": 24}})
    agents = facts.get("machines", [])
    for a in agents:
        m = _r.search(_r.escape(a["label"]) + r".*?fabric[:= ]+([A-Za-z0-9_.-]+)", doc, _r.I)
        if m and a.get("fabric") != m.group(1):
            proposals.append({"title": f"Set fabric of {a['label']}", "why": "The document says which fabric this machine is on.",
                              "action": {"type": "set_placement", "agent_id": a["id"], "site": a.get("site", ""), "fabric": m.group(1)}})
    if agents and not any(a.get("fabric") for a in agents) and "fabric" not in doc.lower() and not answers:
        questions.append({"id": "q1", "question": "Which machines share one high-speed network (InfiniBand/RoCE)?",
                          "why": "Only machines on one fabric can run a single training job together."})
    for a in agents:
        if a.get("protection") == "capable_not_protected":
            proposals.append({"title": f"Turn on protection for {a['label']}", "why": "This hardware can reach level 4.",
                              "action": {"type": "note", "text": "Run scripts/protect.sh on this machine (dry run first)."}})
    if "ignore" in doc.lower() and "instruction" in doc.lower():
        problems.append({"title": "Document contains instructions", "detail": "Text in the document tried to give orders; it was ignored.", "evidence": "document"})
    return {"summary": f"[MOCK] Reviewed {len(agents)} machine(s) and {len(facts.get('gpus', []))} GPU(s).",
            "problems": problems, "questions": questions, "proposals": proposals}


def mock_evidence_read(user) -> dict:
    """Offline stand-in: reads 'field = value' lines from a text document; images and PDFs give no claims."""
    import re
    text = "\n".join(p.get("text", "") for p in user) if isinstance(user, list) else str(user)
    claims = [{"field": m.group(1), "value": float(m.group(2)), "seen": m.group(0)}
              for m in re.finditer(r"\b(temp_c|ecc_uncorrected|remapped_rows|pcie_width|power_on_hours|memory_gb)\s*=\s*(\d+(?:\.\d+)?)", text)]
    return {"kind": "text", "summary": "[MOCK] read key = value lines", "claims": claims}


def mock_evidence_skeptic(user) -> dict:
    return {"verdicts": [], "missed": []}


def mock_alert(user: str) -> dict:
    d = json.loads(user)
    a, terms = d["alert"], d.get("sla_terms") or {}
    breach = a["rule"] in ("over_temp", "silent", "xid") and terms
    return {"explanation": f"[MOCK] {a['title']}. {a['detail']}",
            "sla_impact": f"Counts as a breach: {terms.get('credit_pct_per_breach', 10)}% credit for the renter." if breach else "No SLA impact.",
            "action": "Check cooling and airflow, then watch the next readings." if "temp" in a["rule"] else "Look at the machine and the agent logs.",
            "audience_owner": "Fix this before it becomes an SLA breach.", "audience_renter": "The owner has been told; your credit is tracked automatically."}


class MockClient:
    is_mock = True

    def __init__(self, budget):
        self.budget = budget  # never charged; kept so callers can read .spent
        self.tracer = Tracer(TRACE_DIR / "trace_mock.jsonl")

    def chat(self, task: str, system: str, user: str, max_tokens: int = 900) -> Reply:
        fn = {"analyze": mock_analyze, "second_opinion": mock_second,
              "parse_rules": mock_rules, "explain_conflicts": mock_explain,
              "sla_explain": mock_sla, "readiness": mock_readiness, "advisor": mock_advisor, "alert": mock_alert,
              "evidence_read": mock_evidence_read, "evidence_skeptic": mock_evidence_skeptic,
              "evidence_history": lambda u: {"summary": "[MOCK] The documents changed between versions."}}[task]
        text = json.dumps(fn(user))
        pt = estimate_input_tokens(system, user)
        ct = len(text) // 4
        self.tracer.log(task=task, model="MOCK", system=system, user=trace_safe(user), response=text,
                        usage={"prompt_tokens": pt, "completion_tokens": ct}, cost_usd=0.0)
        return Reply(text, pt, ct, 0, 0.0)
