import random
import time

from gpuproof.pools import G, allocate, plan_units, pool_hash, pool_kind, split_revenue


def fleet(n_fabrics=4, nodes=8, owners=("a", "b"), bad_every=17, seed=1):
    rnd = random.Random(seed)
    gs = []
    for f in range(n_fabrics):
        owner = owners[f % len(owners)]
        for n in range(nodes):
            for k in range(8):
                i = len(gs)
                bad = i % bad_every == 0
                gs.append(G(id=f"f{f}n{n}g{k}", owner=owner, model="H100", verdict="failing" if bad else "healthy",
                            score=10 if bad else rnd.randint(80, 95), level=2, synthetic=False, site=f"site{f % 2}",
                            fabric=f"fab{f}", node=f"f{f}n{n}", rate=2.5, price=20000))
    return gs


def test_plan_units_clusters_exclude_nodes_with_bad_cards():
    gs = fleet()
    units = plan_units(gs)
    clusters = [u for u in units if u.kind == "cluster"]
    assert clusters and all(u.fabric for u in clusters)
    bad_nodes = {g.node for g in gs if g.verdict == "failing"}
    for u in clusters:
        assert not set(u.nodes) & bad_nodes          # a node with a failing card is never in a cluster
        assert len(u.gpu_ids) == 8 * len(u.nodes)    # whole nodes only
    fleets = [u for u in units if u.kind == "fleet"]
    assert all(g.verdict != "failing" for u in fleets for g in gs if g.id in u.gpu_ids)


def test_allocate_training_job_uses_one_fabric_best_fit():
    gs = fleet(n_fabrics=3, nodes=8)
    gs += [G(id=f"s{n}g{k}", owner="c", model="H100", verdict="healthy", score=90, level=2, synthetic=False,
             site="site9", fabric="small", node=f"s{n}", rate=2.5, price=1) for n in range(2) for k in range(8)]
    ids, why = allocate(gs, 16, need_fabric=True)
    assert len(ids) == 16 and all(i.startswith("s") for i in ids), why   # smallest fabric that fits
    ids, why = allocate(gs, 40, need_fabric=True)
    fabs = {next(g.fabric for g in gs if g.id == i) for i in ids}
    assert len(ids) == 40 and len(fabs) == 1
    ids, why = allocate(gs, 1000, need_fabric=True)
    assert ids == [] and "No single fabric" in why


def test_allocate_fleet_prefers_fewer_owners_and_respects_level():
    gs = fleet(owners=("a", "b", "c", "d"))
    ids, _ = allocate(gs, 10)
    assert len({next(g.owner for g in gs if g.id == i) for i in ids}) == 1
    gs[0].level = 4
    ids, why = allocate(gs, 2, min_level=4)
    assert ids == []


def test_split_revenue_exact_and_fair():
    gpu = ["x1", "x2", "y1"]
    owner = {"x1": "alice", "x2": "alice", "y1": "bob"}
    rate = {"x1": 2.0, "x2": 2.0, "y1": 1.0}
    s = split_revenue(100.0, gpu, owner, rate, manager="mgr", fee_pct=5)
    assert s == {"alice": 76.0, "bob": 19.0, "mgr": 5.0} and round(sum(s.values()), 2) == 100.0
    s = split_revenue(10.01, gpu, owner, rate)
    assert round(sum(s.values()), 2) == 10.01


def test_pool_hash_changes_with_members_and_kind():
    t = {"manager_fee_pct": 5}
    assert pool_hash(t, {"a": ["1", "2"]}) == pool_hash(t, {"a": ["2", "1"]})
    assert pool_hash(t, {"a": ["1"]}) != pool_hash(t, {"a": ["1"], "b": ["9"]})
    gs = fleet(n_fabrics=1, nodes=2, bad_every=10**9)
    assert pool_kind(gs) == "cluster"
    gs[0].fabric = "other"
    assert pool_kind(gs) == "fleet"


def test_ten_thousand_gpus_fast():
    gs = fleet(n_fabrics=160, nodes=8, owners=tuple("abcdefghij"))   # 10,240 GPUs, 10 owners
    t = time.perf_counter()
    units = plan_units(gs)
    ids, _ = allocate(gs, 512, need_fabric=False)
    ids2, _ = allocate(gs, 56, need_fabric=True)
    dt = time.perf_counter() - t
    assert len(gs) == 10240 and units and len(ids) == 512 and len(ids2) == 56
    assert dt < 1.0, dt
