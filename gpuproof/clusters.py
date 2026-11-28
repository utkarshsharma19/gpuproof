"""GPU clusters: nodes of GPUs plus the network fabric between them.

A cluster is only as good as its weakest part: one failing card or one flapping link can
stall a training job across every node. The report is computed by code from telemetry:
  - GPU health from each card's own report (weakest card, spread of verdicts)
  - fabric health per node from 7 days of link telemetry
  - one measured number buyers trust: NCCL all-reduce bus bandwidth vs what the fabric should give
Synthetic clusters carry hidden truth for scoring, like synthetic GPUs.
"""
from __future__ import annotations

import random

from .synth import MODELS, make_gpu

FABRICS = {  # kind: expected all-reduce bus bandwidth per GPU, GB/s (rough public figures)
    "InfiniBand NDR 400G": 180.0,
    "InfiniBand HDR 200G": 90.0,
    "RoCE v2 200G": 80.0,
    "Ethernet 100G": 35.0,
}
CLUSTER_MODELS = ["H100 SXM 80GB", "A100 SXM 80GB", "L40S 48GB"]
FABRIC_FIELDS = ["link_errors", "link_flaps", "pfc_pause_per_min", "ecn_marks_per_min", "drops"]
RANK = ["healthy", "watch", "risky", "failing"]


def _fabric_days(rng: random.Random, fault: str | None) -> list[dict]:
    days = []
    for d in range(1, 8):
        days.append({"d": d, "link_errors": rng.choice([0, 0, 0, 1, 2]), "link_flaps": 0,
                     "pfc_pause_per_min": round(rng.uniform(5, 120)), "ecn_marks_per_min": round(rng.uniform(0, 40)),
                     "drops": 0})
    start = rng.randint(2, 6)
    for x in days[start - 1:]:
        if fault == "flap":
            x["link_flaps"] = rng.randint(1, 6); x["link_errors"] = rng.randint(80, 900)
        elif fault == "congestion":
            x["pfc_pause_per_min"] = rng.randint(1500, 9000); x["ecn_marks_per_min"] = rng.randint(400, 3000)
        elif fault == "drops":
            x["drops"] = rng.randint(5, 400)
    return days


def generate_clusters(n: int = 10, seed: int = 11) -> tuple[list[dict], list[dict]]:
    """Returns (clusters, gpus). Cluster GPUs are full GPU records and go into the fleet."""
    rng = random.Random(seed)
    clusters, gpus = [], []
    # A planned mix so every kind of cluster problem appears.
    plans = ["clean", "clean", "clean", "one_failing", "two_watch", "flap", "congestion", "slow_fabric",
             "one_failing_flap", "drops"]
    for c in range(1, n + 1):
        plan = plans[(c - 1) % len(plans)]
        model = rng.choice(CLUSTER_MODELS)
        nodes_n = rng.choice([2, 4, 4, 8])
        fabric = rng.choice(list(FABRICS)[:3] if model != "L40S 48GB" else list(FABRICS)[2:])
        owner = f"owner-{rng.choice([42, 42, 7, 19, 88]):03d}"
        region = rng.choice(["TX", "VA", "OR", "AZ"])
        cid = f"cl{c:02d}"
        bad_node = rng.randrange(nodes_n)
        nodes, truth_issues = [], []
        for nn in range(nodes_n):
            gids = []
            for k in range(8):
                fv = ("none", "healthy")
                if plan in ("one_failing", "one_failing_flap") and nn == bad_node and k == 3:
                    fv = rng.choice([("bus", "failing"), ("memory", "failing")])
                    truth_issues.append(f"{cid}-n{nn + 1}-g{k + 1} {fv[0]} failing")
                elif plan == "two_watch" and nn == bad_node and k in (1, 6):
                    fv = rng.choice([("thermal", "watch"), ("memory", "watch"), ("power", "watch")])
                    truth_issues.append(f"{cid}-n{nn + 1}-g{k + 1} {fv[0]} watch")
                g = make_gpu(0, rng, model=model, fault_verdict=fv, sla_id="ENT-36",
                             gid=f"{cid}-n{nn + 1}-g{k + 1}", owner=owner, region=region)
                g["cluster"] = {"id": cid, "node": f"n{nn + 1}"}
                gpus.append(g); gids.append(g["id"])
            ffault = None
            if nn == bad_node and plan in ("flap", "one_failing_flap"): ffault = "flap"
            if nn == bad_node and plan == "congestion": ffault = "congestion"
            if nn == bad_node and plan == "drops": ffault = "drops"
            if ffault:
                truth_issues.append(f"{cid}-n{nn + 1} fabric {ffault}")
            nodes.append({"id": f"n{nn + 1}", "gpus": gids, "fabric_days": _fabric_days(rng, ffault)})
        expected = FABRICS[fabric]
        ratio = rng.uniform(0.9, 1.0)
        if plan == "slow_fabric": ratio = rng.uniform(0.45, 0.65); truth_issues.append(f"{cid} all-reduce slow")
        if plan in ("flap", "one_failing_flap", "congestion"): ratio = min(ratio, rng.uniform(0.6, 0.8))
        price_new, rent_new, _, _ = MODELS[model]
        n_gpus = nodes_n * 8
        clusters.append({
            "id": cid, "name": f"{model.split()[0]} x{n_gpus} · {fabric}", "model": model, "owner": owner,
            "region": region, "nodes": nodes,
            "fabric": {"kind": fabric, "expected_busbw_gbps": expected, "measured_busbw_gbps": round(expected * ratio, 1),
                       "test": "NCCL all_reduce_perf, 8 GB message, all GPUs"},
            "synthetic": True,
            "truth": {"plan": plan, "issues": truth_issues,
                      "training_ok": plan in ("clean", "two_watch")},
        })
    return clusters, gpus


# ---------------- report (pure code) ----------------

def _fabric_node_check(node: dict) -> dict:
    days = node["fabric_days"]
    findings = []

    def worst(field):
        return max(days, key=lambda d: d[field])

    w = worst("link_flaps")
    if w["link_flaps"] > 0:
        findings.append({"severity": "risky", "text": f"Link went down {sum(d['link_flaps'] for d in days)} times this week.",
                         "ref": f"{node['id']}.d{w['d']}.link_flaps", "value": w["link_flaps"]})
    w = worst("drops")
    if w["drops"] > 0:
        findings.append({"severity": "risky", "text": f"Packets dropped on a lossless fabric ({sum(d['drops'] for d in days)} this week).",
                         "ref": f"{node['id']}.d{w['d']}.drops", "value": w["drops"]})
    errs = sum(d["link_errors"] for d in days)
    if errs > 50 and not any(f["ref"].endswith("link_flaps") for f in findings):
        w = worst("link_errors")
        findings.append({"severity": "watch", "text": f"{errs} link errors this week.", "ref": f"{node['id']}.d{w['d']}.link_errors", "value": w["link_errors"]})
    w = worst("pfc_pause_per_min")
    if w["pfc_pause_per_min"] > 1000:
        findings.append({"severity": "watch", "text": f"Heavy congestion: {w['pfc_pause_per_min']} pause frames per minute.",
                         "ref": f"{node['id']}.d{w['d']}.pfc_pause_per_min", "value": w["pfc_pause_per_min"]})
    sev = max((f["severity"] for f in findings), key=RANK.index, default="healthy")
    return {"node": node["id"], "verdict": sev, "findings": findings}


def cluster_report(c: dict, reports: dict[str, dict | None]) -> dict:
    """reports: gpu id -> that GPU's verified health report (or None if not scanned)."""
    gpu_rows, node_rows = [], []
    counts = {v: 0 for v in RANK}
    unscanned = 0
    for node in c["nodes"]:
        fab = _fabric_node_check(node)
        node_gpus = []
        for gid in node["gpus"]:
            r = reports.get(gid)
            if r:
                counts[r["verdict"]] += 1
            else:
                unscanned += 1
            row = {"id": gid, "node": node["id"], "verdict": r["verdict"] if r else None, "score": r["score"] if r else None,
                   "issues": [i["claim"] for i in r["issues"]] if r else []}
            gpu_rows.append(row); node_gpus.append(row)
        scores = [g["score"] for g in node_gpus if g["score"] is not None]
        failing = sum(g["verdict"] == "failing" for g in node_gpus)
        usable = fab["verdict"] in ("healthy", "watch") and failing == 0 and not any(g["verdict"] is None for g in node_gpus)
        node_rows.append({"id": node["id"], "gpus": len(node_gpus), "min_score": min(scores) if scores else None,
                          "failing": failing, "fabric": fab, "usable_for_training": usable})
    scored = sorted(g["score"] for g in gpu_rows if g["score"] is not None)
    weakest = min((g for g in gpu_rows if g["score"] is not None), key=lambda g: g["score"], default=None)
    fab = c["fabric"]
    ratio = fab["measured_busbw_gbps"] / fab["expected_busbw_gbps"]
    bw_verdict = "healthy" if ratio >= 0.85 else "watch" if ratio >= 0.7 else "risky"
    findings = []
    if counts["failing"]:
        findings.append({"severity": "risky", "text": f"{counts['failing']} failing GPU(s): any job that lands on them will crash."})
    for n in node_rows:
        for f in n["fabric"]["findings"]:
            findings.append({"severity": f["severity"], "text": f"Node {n['id']}: {f['text']}", "ref": f["ref"], "value": f["value"]})
    if bw_verdict != "healthy":
        findings.append({"severity": bw_verdict, "text": f"All-reduce runs at {fab['measured_busbw_gbps']} GB/s, {ratio:.0%} of the "
                         f"{fab['expected_busbw_gbps']} GB/s this fabric should give.", "ref": "fabric.measured_busbw_gbps",
                         "value": fab["measured_busbw_gbps"]})
    if counts["watch"]:
        findings.append({"severity": "watch", "text": f"{counts['watch']} GPU(s) need watching."})
    verdict = max([f["severity"] for f in findings], key=RANK.index, default="healthy")
    usable_nodes = [n for n in node_rows if n["usable_for_training"]]
    p10 = scored[max(0, len(scored) // 10 - 1)] if scored else 0
    fabric_score = {"healthy": 100, "watch": 70, "risky": 40}[max([bw_verdict] + [n["fabric"]["verdict"] for n in node_rows], key=RANK.index)]
    score = round(0.6 * p10 + 0.4 * fabric_score) if scored else None
    n_gpus = len(gpu_rows)
    return {
        "verdict": verdict, "score": score, "gpus": n_gpus, "nodes": len(node_rows), "counts": counts, "unscanned": unscanned,
        "weakest_gpu": weakest, "p10_score": p10, "fabric_ratio": round(ratio, 2), "fabric_verdict": bw_verdict,
        "training_at_scale": verdict in ("healthy", "watch") and not counts["failing"] and unscanned == 0,
        "usable_gpus": sum(n["gpus"] for n in usable_nodes), "usable_nodes": [n["id"] for n in usable_nodes],
        "findings": findings, "node_rows": node_rows, "gpu_rows": gpu_rows,
        "summary": _summary(verdict, counts, n_gpus, usable_nodes, node_rows, ratio),
    }


def _summary(verdict, counts, n, usable_nodes, node_rows, ratio):
    if verdict == "healthy":
        return f"All {n} GPUs and the fabric look healthy. Good for multi-node training."
    parts = [f"{counts['healthy']} of {n} GPUs are healthy."]
    if counts["failing"]:
        parts.append(f"{counts['failing']} failing GPU(s) must be replaced or excluded before training.")
    bad = [r["id"] for r in node_rows if r["fabric"]["verdict"] != "healthy"]
    if bad:
        parts.append(f"Network problems on node(s) {', '.join(bad)}.")
    if ratio < 0.85:
        parts.append(f"The fabric delivers only {ratio:.0%} of expected all-reduce bandwidth.")
    parts.append(f"{sum(r['gpus'] for r in usable_nodes)} GPUs on {len(usable_nodes)} node(s) are clean enough for training.")
    return " ".join(parts)


def pick_gpus(report: dict, count: int, busy: set[str]) -> list[str]:
    """Choose `count` GPUs for a lot: whole usable nodes first, healthiest cards first, never failing or busy ones."""
    free = [g for g in report["gpu_rows"] if g["id"] not in busy and g["verdict"] not in ("failing", None)]
    usable = set(report["usable_nodes"])
    free.sort(key=lambda g: (g["node"] not in usable, g["node"], -(g["score"] or 0)))
    return [g["id"] for g in free[:count]]


def lot_price(report: dict, gpu_prices: dict[str, float], gpu_ids: list[str]) -> dict:
    total = sum(gpu_prices[g] for g in gpu_ids)
    return {"gpus": len(gpu_ids), "total": round(total, 2), "per_gpu": round(total / len(gpu_ids), 2) if gpu_ids else 0}
