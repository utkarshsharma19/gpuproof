"""Readiness check: is this rental or purchase set up correctly? One GPU, a cluster, or a multi-owner pool.

Code decides every check from facts the server gathers. The model only writes the plain-English
analysis, and only when the set of results changes (cached by fingerprint), so automated re-checks
cost nothing unless something actually changed.
"""
from __future__ import annotations

import hashlib
import json
import time

import ipaddress

from .llm import parse_json
from .netpolicy import PUBLIC_IP, decide

RISKY_PORTS = {22: "SSH", 3389: "RDP", 8888: "Jupyter", 5900: "VNC", 6379: "Redis", 2375: "Docker API", 9090: "admin UI"}
METADATA_IP = "169.254.169.254"
ACCESS_PORTS = {22: "SSH", 8888: "Jupyter"}


def security_checks(out: list, rules: list[dict], scope: dict | None, renter_rules: list[dict]) -> None:
    """Evaluate the real effective firewall with the same simulator the Docker sandbox is checked against."""
    pkt = lambda d, port, ip, proto="tcp": {"direction": d, "proto": proto, "port": port, "ip": ip}
    open_world = [f"{name} ({p})" for p, name in RISKY_PORTS.items() if decide(rules, pkt("inbound", p, PUBLIC_IP))[0] == "accept"]
    _c(out, "security", "nothing sensitive open to the internet", "fail" if open_world else "pass",
       f"Open to anyone on the internet: {', '.join(open_world)}." if open_world else "No admin or access port is open to the whole internet.",
       "Allow these ports only from named networks." if open_world else "")
    md, by = decide(rules, pkt("outbound", 80, METADATA_IP))
    _c(out, "security", "cloud metadata blocked", "warn" if md == "accept" else "pass",
       "Renter workloads can reach 169.254.169.254, where cloud hosts keep instance credentials." if md == "accept"
       else f"Outbound to {METADATA_IP} is blocked ({by}).",
       "Owner adds: block outbound to 169.254.169.254/32." if md == "accept" else "")
    if scope:
        loose = []
        if not scope.get("require_specific_source"):
            loose.append("renters may open ports to the whole internet")
        if scope.get("min_prefix", 32) < 16:
            loose.append(f"renters may allow networks as wide as /{scope['min_prefix']}")
        if scope.get("renter_may_change_outbound"):
            loose.append("renters may change outbound rules")
        _c(out, "security", "renter limits are tight", "warn" if loose else "pass",
           ("; ".join(loose) + ".") if loose else "Renters can only open listed ports to named networks of /16 or smaller.",
           "Tighten the renter limits on the GPU's Network security tab." if loose else "")
    # access promised by the rental must actually be reachable from the renter's own networks
    if renter_rules is None:      # checked before renting: no renter rules exist yet
        return
    sources = []
    for r in renter_rules:
        if r.get("action") == "allow" and r.get("direction") == "inbound" and r.get("peer", {}).get("type") == "cidr":
            net = ipaddress.ip_network(r["peer"]["value"])
            sources.append(str(net.network_address + (1 if net.num_addresses > 2 else 0)))
    if not sources:
        _c(out, "network", "renter can reach the machine", "warn", "The renter has not opened access from any network yet.",
           "Renter adds e.g. 'Allow SSH from <your office range>'.")
    else:
        blocked = sorted({f"{name} from {ip}" for ip in sources for p, name in ACCESS_PORTS.items()
                          if decide(rules, pkt("inbound", p, ip))[0] != "accept"})
        reach = sorted({f"{name}" for ip in sources for p, name in ACCESS_PORTS.items() if decide(rules, pkt("inbound", p, ip))[0] == "accept"})
        _c(out, "network", "renter can reach the machine", "pass" if reach else "fail",
           (f"Reachable: {', '.join(reach)}." + (f" Blocked: {', '.join(blocked)}." if blocked else "")) if reach
           else f"None of the promised access works: {', '.join(blocked)}.",
           "" if reach else "The owner's rules block the access the rental promises; owner relaxes them or renter changes networks.")

RANK = {"pass": 0, "warn": 1, "fail": 2}


def _c(out, area, name, status, detail, fix=""):
    out.append({"area": area, "check": name, "status": status, "detail": detail, "fix": fix})


def run_checks(f: dict) -> list[dict]:
    """f: facts. Keys: intent, gpus[], need_fabric, cluster, pool, rental, deal, now."""
    out: list[dict] = []
    now = f.get("now") or time.time()
    gpus = f.get("gpus") or []
    intent = f.get("intent", "rent")
    n = len(gpus)
    if not n:
        _c(out, "scope", "GPUs selected", "fail", "Nothing selected.", "Pick GPUs, a cluster or a pool.")
        return out

    # availability and ownership
    busy = [g for g in gpus if g.get("busy") and not g.get("busy_is_self")]
    _c(out, "availability", "GPUs are free", "fail" if busy else "pass",
       f"{len(busy)} of {n} are already rented or reserved ({busy[0]['busy']})." if busy else f"All {n} GPUs are free.",
       "Choose other GPUs or wait for the current rental to end." if busy else "")
    owners = {g["owner"] for g in gpus}
    pool = f.get("pool")
    if len(owners) > 1 and not pool:
        _c(out, "ownership", "single owner or a pool", "fail", f"GPUs belong to {len(owners)} owners and are not in a pool.",
           "Multi-owner groups must be sold or rented through a signed pool.")
    if pool:
        unsigned = [m for m in pool["members"] if not m["signed"]]
        _c(out, "ownership", "pool agreement signed by every member", "fail" if pool["status"] != "active" else "pass",
           f"{len(unsigned)} member(s) still need to sign: {', '.join(m['owner'] for m in unsigned)}." if unsigned
           else f"All {len(pool['members'])} members signed the current agreement.",
           "Members sign on the pool page; any change to terms or contributed GPUs needs new signatures." if unsigned else "")

    # health
    bad = [g for g in gpus if g.get("verdict") == "failing"]
    risky = [g for g in gpus if g.get("verdict") == "risky"]
    none = [g for g in gpus if not g.get("verdict")]
    _c(out, "health", "no failing GPUs", "fail" if bad else "pass",
       f"{len(bad)} failing: {', '.join(g['id'] for g in bad[:4])}{'…' if len(bad) > 4 else ''}." if bad else "No failing GPUs.",
       "Remove failing GPUs; a failing card crashes any job scheduled on it." if bad else "")
    if risky:
        _c(out, "health", "risky GPUs", "warn", f"{len(risky)} risky GPU(s), e.g. {risky[0]['id']}.", "Exclude them or price them lower.")
    if none:
        _c(out, "health", "every GPU has a report", "fail", f"{len(none)} GPU(s) have no health report.", "Run a health check first.")
    dis = [g for g in gpus if g.get("second_opinion_disagrees")]
    if dis:
        _c(out, "health", "second opinion agrees", "warn", f"The second AI review disagrees on {len(dis)} GPU(s).",
           "Look at those reports before committing.")
    hot = [g for g in gpus if f.get("sla_max_temp") and (g.get("max_temp") or 0) > f["sla_max_temp"]]
    if hot:
        _c(out, "sla", "telemetry fits the SLA", "warn",
           f"{len(hot)} GPU(s) already ran hotter than the SLA limit of {f['sla_max_temp']} C (e.g. {hot[0]['id']} at {hot[0]['max_temp']} C).",
           "Expect a breach: lower the limit only if the owner improves cooling, or choose other GPUs.")

    # data trust
    synth = [g for g in gpus if g.get("synthetic")]
    if synth:
        _c(out, "trust", "real verified telemetry", "warn", f"{len(synth)} GPU(s) are synthetic demo data.", "Demo only.")
    real = [g for g in gpus if not g.get("synthetic")]
    low = [g for g in real if (g.get("level") or 0) < 2]
    if real:
        _c(out, "trust", "telemetry verified (level 2+)", ("fail" if intent == "buy" else "warn") if low else "pass",
           f"{len(low)} real GPU(s) below level 2." if low else f"All {len(real)} real GPU(s) at level 2 or higher.",
           "Owner should upload signed agent batches and pass consistency checks." if low else "")
    if f.get("need_confidential"):
        not4 = [g for g in gpus if (g.get("level") or 0) < 4]
        _c(out, "trust", "hardware-attested (level 4)", "fail" if not4 else "pass",
           f"{len(not4)} GPU(s) are not hardware-attested." if not4 else "Every GPU is hardware-attested.",
           "Choose L4 GPUs or ask the owner to attest inside a confidential VM." if not4 else "")
    capable = [g for g in gpus if g.get("protection") == "capable_not_protected"]
    if capable:
        _c(out, "trust", "protection turned on where possible", "warn",
           f"{len(capable)} GPU(s) could run fully protected (level 4) but the owner has not turned it on.",
           "Ask the owner to enable protection, or choose GPUs that are already protected.")
    soon = [g for g in gpus if g.get("attested_until") and 0 < g["attested_until"] - now < 2 * 3600]
    if soon:
        _c(out, "trust", "attestation stays valid", "warn", f"{len(soon)} GPU(s) lose level 4 within 2 hours.", "Owner should re-attest.")

    # placement
    fabrics = {g.get("fabric") for g in gpus}
    if f.get("need_fabric"):
        ok = len(fabrics) == 1 and None not in fabrics
        _c(out, "placement", "one shared fabric for training", "pass" if ok else "fail",
           f"All GPUs share fabric {next(iter(fabrics))}." if ok else f"GPUs span {len(fabrics)} fabric(s): they cannot run one training job.",
           "" if ok else "Use the planner's training allocation, or rent as a fleet for separate jobs.")
    cl = f.get("cluster")
    if cl:
        r = cl["fabric_ratio"]
        _c(out, "placement", "fabric bandwidth", "fail" if r < 0.7 else "warn" if r < 0.85 else "pass",
           f"All-reduce at {round(r * 100)}% of expected.", "Ask the owner to fix the fabric; multi-node jobs will be slow." if r < 0.85 else "")
        flappy = [x for x in cl.get("node_rows", []) if x["fabric"]["verdict"] != "healthy"]
        if flappy:
            _c(out, "placement", "network links stable", "warn", f"Link problems on node(s) {', '.join(x['id'] for x in flappy)}.",
               "Avoid those nodes for training.")

    # rental setup
    r = f.get("rental")
    if r:
        sla = r.get("sla") or {}
        _c(out, "sla", "SLA signed by both sides", "pass" if sla.get("status") == "active" else "fail",
           "SLA is active." if sla.get("status") == "active" else f"SLA is {sla.get('status', 'missing')}; access is not given until both sign.",
           "" if sla.get("status") == "active" else "Owner and renter sign the SLA.")
        if sla.get("compliance") == "in_breach":
            _c(out, "sla", "SLA currently met", "fail", f"Last check found a breach; {sla.get('credit_pct')}% credit owed.", "Owner fixes or replaces hardware.")
        _c(out, "network", "owner security rules set", "pass" if r.get("owner_rules") else "warn",
           f"{r.get('owner_rules')} owner rule(s) in force." if r.get("owner_rules") else "No owner security rules; only the defaults protect the host.",
           "" if r.get("owner_rules") else "Owner adds security rules (e.g. block RDP, block internal ranges).")
        if r.get("refused_rules"):
            _c(out, "network", "renter rules accepted", "warn", f"{r['refused_rules']} renter rule(s) were refused by the owner's limits.",
               "Renter rewrites them inside the allowed ports and networks.")
        if r.get("conflicts"):
            _c(out, "network", "rule conflicts resolved", "warn", f"{r['conflicts']} renter rule(s) overlap owner blocks; the owner's rule wins.",
               "Review the narrowed rules.")
        t = r.get("network_test")
        if not t:
            _c(out, "network", "rules proven in sandbox", "warn", "The network rules have never been tested.", "Run the network test.")
        elif t.get("mode") not in ("docker", "vm"):
            _c(out, "network", "rules proven in sandbox", "warn", "Only a prediction ran (Docker was off).", "Run the test with Docker on.")
        elif not t.get("ok"):
            _c(out, "network", "rules proven in sandbox", "fail", f"{t['passed']}/{t['total']} probes behaved as expected.", "Fix the rules and test again.")
        elif t.get("policy_hash") and t["policy_hash"] != r.get("policy_hash"):
            _c(out, "network", "rules proven in sandbox", "warn", "Rules changed since the last test.", "Run the network test again.")
        else:
            _c(out, "network", "rules proven in sandbox", "pass", f"{t['passed']}/{t['total']} probes passed with real connections"
               + (" on real machines." if t.get("mode") == "vm" else " in the container sandbox."))
        if r.get("open_incidents"):
            _c(out, "support", "no open problems", "warn", f"{r['open_incidents']} open problem report(s)"
               + (f", {r['late_incidents']} past the response deadline" if r.get("late_incidents") else "") + ".", "Owner responds.")

    # security and network settings, evaluated on the real effective firewall
    if f.get("policy_rules") is not None:
        security_checks(out, f["policy_rules"], f.get("scope"), f.get("renter_rules"))

    # SLA against the network: multi-node work depends on the fabric, so the SLA should cover it
    terms = f.get("sla_terms")
    if terms and len({g.get("node") for g in gpus}) > 1 and cl:
        want = terms.get("min_fabric_bandwidth_pct") or 0
        if not want:
            _c(out, "sla", "SLA covers network bandwidth", "warn", "This is a multi-node rental, but the SLA has no fabric bandwidth term.",
               "Add a minimum all-reduce bandwidth (% of expected) to the SLA.")
        else:
            ok = cl["fabric_ratio"] * 100 >= want
            _c(out, "sla", "fabric meets the SLA", "pass" if ok else "fail",
               f"All-reduce at {round(cl['fabric_ratio'] * 100)}% vs SLA minimum {want}%.",
               "" if ok else "Owner fixes the fabric or the SLA breach credit applies.")
    if terms:
        if terms.get("response_hours", 24) > 72:
            _c(out, "sla", "owner response time", "warn", f"Owner has {terms['response_hours']} hours to respond to problems.", "Ask for 24 hours or less.")
        if not terms.get("credit_pct_per_breach"):
            _c(out, "sla", "breaches have a remedy", "warn", "The SLA gives no credit for breaches.", "Set a credit per breach.")

    # purchase setup
    d = f.get("deal")
    if d:
        ins = d.get("inspection")
        if ins:
            _c(out, "purchase", "pre-sale inspection", "pass" if ins["ok"] else "fail",
               "Inspection passed; snapshot frozen." if ins["ok"] else "; ".join(ins["problems"])[:240],
               "" if ins["ok"] else "Renegotiate, exclude the bad GPUs, or cancel.")
        else:
            _c(out, "purchase", "pre-sale inspection", "warn", "Not inspected yet; it runs when the price is agreed.")
        price, asking = d.get("price") or d.get("offer"), d.get("asking")
        if price and asking and price > asking * 1.2:
            _c(out, "purchase", "price fits health", "warn", f"Price {price:,.0f} is {price / asking:.0%} of the health-adjusted asking {asking:,.0f}.",
               "Check you are not overpaying.")
        pending = [s for s in d.get("sellers", []) if s not in d.get("accepted_by", [])]
        if d.get("status") == "offered" and len(d.get("sellers", [])) > 1:
            _c(out, "purchase", "every seller accepted", "warn", f"Waiting on {len(pending)} of {len(d['sellers'])} sellers.")
    return out


def verdict(checks: list[dict]) -> str:
    worst = max((RANK[c["status"]] for c in checks), default=0)
    return {0: "ready", 1: "ready_with_warnings", 2: "not_ready"}[worst]


def fingerprint(checks: list[dict]) -> str:
    return hashlib.sha256(json.dumps([(c["check"], c["status"], c["detail"]) for c in checks], sort_keys=True).encode()).hexdigest()


ANALYSIS_SYSTEM = """You review whether a GPU rental or purchase is set up correctly. You get a list of checks that
code already decided (pass, warn, fail). Do not change any result or invent new facts. Write a short plain-English
analysis: is it safe to proceed, what is the biggest risk, and the next 1-3 actions in order. Name GPUs, nodes or
members exactly as given. Return JSON only: {"summary":"two or three sentences","actions":["...","..."]}"""


def analyze(client, intent: str, checks: list[dict]) -> dict:
    v = verdict(checks)
    items = [{k: c[k] for k in ("area", "check", "status", "detail", "fix")} for c in checks if c["status"] != "pass"]
    if not items:
        return {"summary": f"Everything checked is in order for this {intent}.", "actions": [], "source": "code"}
    reply = client.chat("readiness", ANALYSIS_SYSTEM, json.dumps({"intent": intent, "verdict": v, "problems": items}), 600)
    raw = parse_json(reply.text)
    acts = [str(a)[:200] for a in (raw.get("actions") or [])][:3]
    return {"summary": str(raw.get("summary", ""))[:600], "actions": acts, "source": "mock" if client.is_mock else getattr(client, "model", "ember")}
