"""Buying and selling GPUs or clusters: a deal is a small state machine.

offered --seller accept--> accepted --system inspect--> inspected | inspection_failed
offered --seller counter--> countered --buyer accept_counter--> accepted
inspected --buyer fund_escrow--> escrow_funded --seller ship--> shipped
shipped --buyer accept_delivery--> completed (ownership moves) | disputed (if the delivery check failed and buyer disputes)
disputed --admin release--> completed ; --admin refund--> refunded
offered/countered/accepted/inspected/inspection_failed --buyer or seller cancel--> cancelled
offered/countered --seller decline / buyer decline--> declined

Escrow and shipping are mock in this demo: no money or hardware moves.
Every step is appended to the deal's history with who did it and when.
"""
from __future__ import annotations

import hashlib
import json
import time

OPEN = {"offered", "countered", "accepted", "inspected", "inspection_failed", "escrow_funded", "shipped", "disputed"}

# (status, action) -> (who may do it, next status)
TRANSITIONS = {
    ("offered", "accept"): ("seller", "accepted"),
    ("offered", "counter"): ("seller", "countered"),
    ("offered", "decline"): ("seller", "declined"),
    ("countered", "accept_counter"): ("buyer", "accepted"),
    ("countered", "decline"): ("buyer", "declined"),
    ("countered", "counter"): ("buyer", "offered"),          # buyer counters back with a new offer
    ("inspected", "fund_escrow"): ("buyer", "escrow_funded"),
    ("inspection_failed", "fund_escrow"): ("buyer", "escrow_funded"),  # buyer may proceed knowingly
    ("escrow_funded", "ship"): ("seller", "shipped"),
    ("shipped", "accept_delivery"): ("buyer", "completed"),
    ("shipped", "dispute"): ("buyer", "disputed"),
    ("disputed", "release"): ("admin", "completed"),
    ("disputed", "refund"): ("admin", "refunded"),
}
CANCELLABLE = {"offered", "countered", "accepted", "inspected", "inspection_failed"}


class DealError(ValueError):
    pass


def new_deal(*, deal_id: str, kind: str, gpu_ids: list[str], cluster_id: str | None, seller_ref: str,
             buyer_id: int, asking: float, offer: float, note: str = "") -> dict:
    if not gpu_ids:
        raise DealError("Pick at least one GPU.")
    if offer <= 0:
        raise DealError("Offer must be more than zero.")
    now = time.time()
    return {"id": deal_id, "kind": kind, "gpu_ids": gpu_ids, "cluster_id": cluster_id, "seller_ref": seller_ref,
            "buyer_id": buyer_id, "asking": round(asking, 2), "offer": round(offer, 2), "price": None,
            "status": "offered", "created": now, "updated": now, "inspection": None, "delivery": None,
            "shipping": None, "history": [{"time": now, "by": "buyer", "action": "offer", "note": note[:300],
                                           "amount": round(offer, 2)}]}


def apply(deal: dict, action: str, role: str, *, amount: float | None = None, note: str = "") -> dict:
    """Move the deal. role is the caller's side in this deal: buyer, seller or admin."""
    st = deal["status"]
    if action == "cancel":
        if st not in CANCELLABLE or role not in ("buyer", "seller"):
            raise DealError(f"A deal that is {st.replace('_', ' ')} cannot be cancelled now.")
        nxt = "cancelled"
    else:
        rule = TRANSITIONS.get((st, action))
        if not rule:
            raise DealError(f"Cannot {action.replace('_', ' ')} a deal that is {st.replace('_', ' ')}.")
        who, nxt = rule
        if who != role:
            raise DealError(f"Only the {who} can {action.replace('_', ' ')} at this step.")
    d = json.loads(json.dumps(deal))
    if action == "counter":
        if not amount or amount <= 0:
            raise DealError("A counter offer needs an amount.")
        d["offer"] = round(amount, 2)
    if nxt == "accepted":
        d["price"] = d["offer"]
    if action == "ship":
        if not note.strip():
            raise DealError("Add a tracking number or handover note.")
        d["shipping"] = {"note": note[:200], "time": time.time()}
    d["status"], d["updated"] = nxt, time.time()
    d["history"].append({"time": d["updated"], "by": role, "action": action, "note": note[:300],
                         **({"amount": round(amount, 2)} if amount else {})})
    return d


def snapshot(gpu_states: dict[str, dict], cluster_report: dict | None) -> dict:
    """Freeze what the buyer is agreeing to buy. gpu_states: id -> {verdict, score, level, synthetic}."""
    body = {"gpus": gpu_states, "cluster": {k: cluster_report[k] for k in ("verdict", "score", "fabric_ratio", "counts")}
            if cluster_report else None, "time": time.time()}
    body["hash"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return body


def inspect(gpu_states: dict[str, dict], cluster_report: dict | None) -> dict:
    """Pre-sale inspection. Passes when every GPU has a report, none is failing unless priced in,
    and real GPUs carry verified telemetry (level 2+)."""
    problems = []
    for gid, s in gpu_states.items():
        if s["verdict"] is None:
            problems.append(f"{gid} has no health report.")
        elif s["verdict"] == "failing":
            problems.append(f"{gid} is failing.")
        if not s["synthetic"] and (s["level"] or 0) < 2:
            problems.append(f"{gid} telemetry is not verified (level {s['level'] or 0}).")
    if cluster_report and cluster_report["fabric_verdict"] == "risky":
        problems.append(f"Cluster fabric delivers only {cluster_report['fabric_ratio']:.0%} of expected bandwidth.")
    snap = snapshot(gpu_states, cluster_report)
    return {"ok": not problems, "problems": problems, "snapshot": snap,
            "note": "Synthetic GPUs are inspected from synthetic data." if all(s["synthetic"] for s in gpu_states.values()) else ""}


def delivery_check(snap: dict, now_states: dict[str, dict]) -> dict:
    """Compare health at delivery with the inspection snapshot."""
    rank = ["healthy", "watch", "risky", "failing"]
    worse = []
    for gid, before in snap["gpus"].items():
        now = now_states.get(gid)
        if now is None or now["verdict"] is None:
            worse.append({"gpu": gid, "before": before["verdict"], "now": None, "why": "no current report"})
        elif before["verdict"] and rank.index(now["verdict"]) > rank.index(before["verdict"]):
            worse.append({"gpu": gid, "before": before["verdict"], "now": now["verdict"], "why": "health got worse"})
    return {"ok": not worse, "worse": worse, "snapshot_hash": snap["hash"], "time": time.time()}
