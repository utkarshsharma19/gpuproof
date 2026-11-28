"""Grouping and allocating GPUs at scale, across one or many owners.

Placement
  site -> fabric (one low-latency interconnect, e.g. an InfiniBand domain) -> node (one machine) -> GPU.
  Only GPUs on the same fabric can run one multi-node training job. GPUs on different fabrics or sites
  can be pooled and sold together as a fleet, but never promised as one training cluster.

Pools
  Several owners (friends, two companies, a reseller and its suppliers) put GPUs into one listing.
  Each member keeps ownership of their GPUs. All members sign one agreement (fingerprinted; any change
  clears the signatures). Revenue is split per GPU by each GPU's own rate, minus the manager's fee.

Everything here is pure and O(n log n): 10,000 GPUs group in milliseconds.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

GOOD = {"healthy", "watch"}


@dataclass
class G:
    """A GPU as the planner sees it."""
    id: str
    owner: str
    model: str
    verdict: str | None
    score: int | None
    level: int | None
    synthetic: bool
    site: str
    fabric: str | None
    node: str
    rate: float
    price: float
    free: bool = True


@dataclass
class Unit:
    kind: str                     # "cluster" (one fabric, training-ready) or "fleet"
    model: str
    gpu_ids: list[str]
    nodes: list[str]
    owners: list[str]
    sites: list[str]
    fabric: str | None
    min_level: int | None
    avg_score: float
    rate_per_hr: float
    price: float

    def size(self) -> int:
        return len(self.gpu_ids)


def usable(g: G, min_level: int | None = None) -> bool:
    if not g.free or g.verdict not in GOOD:
        return False
    if min_level is not None and (g.synthetic or (g.level or 0) < min_level):
        return False
    return True


def _unit(kind: str, gs: list[G], fabric: str | None) -> Unit:
    lv = [g.level for g in gs if g.level is not None]
    return Unit(kind=kind, model=gs[0].model, gpu_ids=[g.id for g in gs], nodes=sorted({g.node for g in gs}),
                owners=sorted({g.owner for g in gs}), sites=sorted({g.site for g in gs}), fabric=fabric,
                min_level=min(lv) if lv and len(lv) == len(gs) else None,
                avg_score=round(sum(g.score or 0 for g in gs) / len(gs), 1),
                rate_per_hr=round(sum(g.rate for g in gs), 2), price=round(sum(g.price for g in gs), 2))


def plan_units(gpus: list[G], min_level: int | None = None) -> list[Unit]:
    """Split a fleet into sellable units: training clusters per fabric (whole clean nodes), then fleets."""
    by_fabric: dict[tuple, dict[str, list[G]]] = defaultdict(lambda: defaultdict(list))
    loose: dict[tuple, list[G]] = defaultdict(list)
    for g in gpus:
        if g.fabric:
            by_fabric[(g.model, g.fabric)][g.node].append(g)
        elif usable(g, min_level):
            loose[(g.model, g.site)].append(g)
    units = []
    for (model, fabric), nodes in by_fabric.items():
        clean = [n for n, gs in nodes.items() if all(usable(x, min_level) for x in gs)]
        if len(clean) >= 2:
            units.append(_unit("cluster", [g for n in sorted(clean) for g in nodes[n]], fabric))
        else:  # a fabric with one clean node is not a cluster; its good cards join the fleet
            for gs in nodes.values():
                for g in gs:
                    if usable(g, min_level):
                        loose[(model, g.site)].append(g)
    for (model, site), gs in loose.items():
        gs.sort(key=lambda g: -(g.score or 0))
        units.append(_unit("fleet", gs, None))
    units.sort(key=lambda u: (u.kind != "cluster", -u.size(), u.model))
    return units


def allocate(gpus: list[G], count: int, *, model: str | None = None, need_fabric: bool = False,
             min_level: int | None = None, min_score: int = 0) -> tuple[list[str], str]:
    """Pick `count` GPUs. Returns (ids, explanation); empty ids when it cannot be satisfied.

    need_fabric: all GPUs must share one fabric (multi-node training). Best fit: the smallest fabric that
    can hold the job, so big fabrics stay free for big jobs. Within it: whole clean nodes first,
    fewest owners, healthiest cards.
    """
    cand = [g for g in gpus if usable(g, min_level) and (g.score or 0) >= min_score and (not model or g.model == model)]
    if need_fabric:
        doms: dict[tuple, list[G]] = defaultdict(list)
        for g in cand:
            if g.fabric:
                doms[(g.model, g.fabric)].append(g)
        fits = sorted((d for d in doms.values() if len(d) >= count), key=len)
        if not fits:
            biggest = max((len(d) for d in doms.values()), default=0)
            return [], f"No single fabric has {count} usable GPUs (largest has {biggest}). Split the job or relax the filters."
        dom = fits[0]
        by_node: dict[str, list[G]] = defaultdict(list)
        for g in dom:
            by_node[g.node].append(g)
        node_order = sorted(by_node.values(), key=lambda ns: (-len(ns), -min(x.score or 0 for x in ns)))
        picked = [g for ns in node_order for g in sorted(ns, key=lambda x: -(x.score or 0))][:count]
        return [g.id for g in picked], (f"{count} GPUs on fabric {dom[0].fabric} ({len({g.node for g in picked})} nodes, "
                                        f"{len({g.owner for g in picked})} owner(s)); smallest fabric that fits.")
    owner_n: dict[str, int] = defaultdict(int)
    for g in cand:
        owner_n[g.owner] += 1
    node_n: dict[str, int] = defaultdict(int)
    for g in cand:
        node_n[g.node] += 1
    cand.sort(key=lambda g: (-owner_n[g.owner], -node_n[g.node], g.node, -(g.score or 0)))
    picked = cand[:count]
    if len(picked) < count:
        return [], f"Only {len(picked)} usable GPUs match."
    return [g.id for g in picked], (f"{count} GPUs across {len({g.node for g in picked})} node(s), "
                                    f"{len({g.owner for g in picked})} owner(s) — fleet: separate jobs, no shared fabric.")


def split_revenue(amount: float, gpu_ids: list[str], owner_of: dict[str, str], rate_of: dict[str, float],
                  manager: str | None = None, fee_pct: float = 0.0) -> dict[str, float]:
    """Each GPU earns in proportion to its own rate; the pool manager takes fee_pct off the top.
    Rounded to cents with the remainder given to the largest share, so the split always sums exactly."""
    if not gpu_ids or amount <= 0:
        return {}
    cents = round(amount * 100)
    fee = round(cents * fee_pct / 100) if manager else 0
    total_rate = sum(rate_of[g] for g in gpu_ids) or len(gpu_ids)
    shares: dict[str, float] = defaultdict(float)
    for g in gpu_ids:
        shares[owner_of[g]] += (rate_of[g] or 1) / total_rate * (cents - fee)
    out = {o: int(v) for o, v in shares.items()}
    if manager and fee:
        out[manager] = out.get(manager, 0) + fee
    rest = cents - sum(out.values())
    if rest:
        top = max(shares, key=shares.get)
        out[top] += rest
    return {o: c / 100 for o, c in out.items()}


# ---------------- pool agreement ----------------

class PoolTerms(BaseModel):
    split: str = Field("by_gpu_rate", pattern="^by_gpu_rate$")
    manager_fee_pct: float = Field(5, ge=0, le=20)
    exit_notice_days: int = Field(14, ge=0, le=180)
    min_level_to_join: int = Field(1, ge=0, le=4)
    breach_policy: str = Field("SLA credits are charged to the member whose GPU caused the breach.", max_length=300)
    sale_rule: str = Field("Every member whose GPUs are in a sale must accept the price.", max_length=300)
    governing_law: str = Field("State of Delaware, USA", max_length=120)
    dispute_resolution: str = Field("Good-faith talks for 14 days, then binding arbitration.", max_length=300)


def pool_hash(terms: dict, members: dict[str, list[str]]) -> str:
    """Fingerprint of the terms AND who contributes which GPUs: any change clears all signatures."""
    body = {"terms": terms, "members": {k: sorted(v) for k, v in sorted(members.items())}}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def pool_kind(gpus: list[G]) -> str:
    fabrics = {g.fabric for g in gpus}
    return "cluster" if len(fabrics) == 1 and None not in fabrics and len({g.node for g in gpus}) >= 2 else "fleet"
