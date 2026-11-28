from gpuproof.agent import analyze_one
from gpuproof.clusters import cluster_report, generate_clusters, lot_price, pick_gpus
from gpuproof.llm import Budget
from gpuproof.mock import MockClient

CLUSTERS, GPUS = generate_clusters(10, seed=11)
BY_ID = {g["id"]: g for g in GPUS}


def reports_for(c, client):
    return {gid: analyze_one(client, BY_ID[gid], second_opinion=False) for n in c["nodes"] for gid in n["gpus"]}


def test_generator_shape_and_ids_unique():
    assert len(CLUSTERS) == 10
    ids = [g["id"] for g in GPUS]
    assert len(ids) == len(set(ids)) and all(g["synthetic"] and g["cluster"]["id"] for g in GPUS)
    for c in CLUSTERS:
        assert all(len(n["gpus"]) == 8 for n in c["nodes"]) and len(c["nodes"][0]["fabric_days"]) == 7


def test_reports_match_hidden_truth(tmp_path):
    client = MockClient(Budget(path=tmp_path / "s.json"))
    agree = 0
    for c in CLUSTERS:
        r = cluster_report(c, reports_for(c, client))
        agree += r["training_at_scale"] == c["truth"]["training_ok"]
        if c["truth"]["plan"] == "clean":
            assert r["verdict"] in ("healthy", "watch")
        if c["truth"]["plan"] in ("flap", "drops"):
            assert any("Node" in f["text"] for f in r["findings"])
        if c["truth"]["plan"] == "slow_fabric":
            assert r["fabric_verdict"] != "healthy"
    assert agree >= 9  # the mock misses ~5% of GPU faults on purpose


def test_weakest_link_and_picking(tmp_path):
    client = MockClient(Budget(path=tmp_path / "s.json"))
    c = next(x for x in CLUSTERS if x["truth"]["plan"] == "one_failing")
    r = cluster_report(c, reports_for(c, client))
    bad_gpu = c["truth"]["issues"][0].split()[0]
    if r["counts"]["failing"]:
        assert r["weakest_gpu"]["id"] == bad_gpu and not r["training_at_scale"]
        bad_node = bad_gpu.split("-")[1]
        assert bad_node not in r["usable_nodes"]
    picked = pick_gpus(r, 8, busy=set())
    assert bad_gpu not in picked and len(picked) == 8
    assert len({g.split("-")[1] for g in picked}) == 1  # a whole clean node first
    picked2 = pick_gpus(r, 8, busy=set(picked))
    assert not set(picked) & set(picked2)
    lp = lot_price(r, {g["id"]: 100.0 for g in r["gpu_rows"]}, picked)
    assert lp == {"gpus": 8, "total": 800.0, "per_gpu": 100.0}
