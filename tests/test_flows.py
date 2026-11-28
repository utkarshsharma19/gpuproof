"""End-to-end flows through the API: cluster rentals, the rental lifecycle, and buying/selling."""
import importlib
import json
import os

import pytest

H = {"X-GPUProof": "1"}


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    d = tmp_path_factory.mktemp("flows")
    os.environ.update(GPUPROOF_DATA_DIR=str(d), GPUPROOF_DB=str(d / "app.db"), GPUPROOF_TRACE_DIR=str(d / "traces"))
    from gpuproof import cli, llm, synth
    from gpuproof.agent import scan
    from gpuproof.clusters import generate_clusters
    from gpuproof.mock import MockClient
    llm.TRACE_DIR = d / "traces"; importlib.reload(cli)
    fleet = synth.generate(40, seed=7)
    clusters, cg = generate_clusters(10, seed=11)
    synth.write_fleet(d / "fleet.jsonl", fleet + cg)
    synth.write_fleet(d / "clusters.jsonl", clusters)
    scan(MockClient(llm.Budget(path=d / "s.json")), fleet + cg, d / "verdicts_mock.jsonl", log=lambda *_: None)
    import gpuproof.server as server
    server = importlib.reload(server)
    from fastapi.testclient import TestClient
    st = server.STORE
    st.create_user("seller", "seller-pass-1", "owner", clusters[0]["owner"])
    for n in ("alice", "bob"):
        st.create_user(n, f"{n}-pass-123", "renter")
    st.create_user("root", "admin-pass-12", "admin")

    def login(u, p):
        c = TestClient(server.app)
        assert c.post("/api/auth/login", json={"username": u, "password": p}, headers=H).status_code == 200
        return c
    yield server, login, clusters
    for k in ("GPUPROOF_DATA_DIR", "GPUPROOF_DB", "GPUPROOF_TRACE_DIR"):
        os.environ.pop(k, None)


def post(c, url, body=None, code=200):
    r = c.post(url, json=body or {}, headers=H)
    assert r.status_code == code, (url, r.status_code, r.text)
    return r.json()


def test_cluster_listing_and_detail(app):
    server, login, clusters = app
    c = login("alice", "alice-pass-123")
    lst = c.get("/api/clusters").json()
    assert len(lst) == 10 and all("truth" not in x for x in lst)
    det = c.get(f"/api/clusters/{clusters[0]['id']}").json()
    assert det["report"]["gpus"] == len(det["report"]["gpu_rows"]) and det["nodes"][0]["fabric_days"]


def test_rental_lifecycle_cluster(app):
    server, login, clusters = app
    cid = clusters[0]["id"]
    seller = login("seller", "seller-pass-1")
    alice, bob = login("alice", "alice-pass-123"), login("bob", "bob-pass-123")
    r = post(alice, f"/api/clusters/{cid}/rent", {"hours": 10, "count": 8})
    assert r["state"] == "awaiting_sla" and len(r["gpu_ids"]) == 8 and r["access"] is None
    assert all(g["verdict"] != "failing" for g in r["gpus"])
    # the same GPUs cannot be rented twice
    post(bob, f"/api/gpus/{r['gpu_ids'][0]}/rent", {"hours": 1}, code=409)
    # renter cannot add keys / report problems before activation
    post(alice, f"/api/rentals/{r['id']}/incidents", {"reason": "too early"}, code=409)
    sla = alice.get(f"/api/slas/{r['sla']['id']}").json()
    post(alice, f"/api/slas/{sla['id']}/sign", {"terms_hash": sla["terms_hash"], "agree": True})
    assert alice.get(f"/api/rentals/{r['id']}").json()["state"] == "awaiting_sla"
    post(seller, f"/api/slas/{sla['id']}/sign", {"terms_hash": sla["terms_hash"], "agree": True})
    r = alice.get(f"/api/rentals/{r['id']}").json()
    assert r["state"] == "active" and r["access"]["jupyter"] and r["access"]["ssh"] is None
    post(alice, f"/api/rentals/{r['id']}/ssh-keys", {"key": "not a key"}, code=422)
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGq0b7pVqk3s0bqPz6l4yv0k8m3c0h1n2b3v4c5x6z7a alice@laptop"
    r = post(alice, f"/api/rentals/{r['id']}/ssh-keys", {"key": key})
    assert r["access"]["ssh"].startswith("ssh -p 2222") and r["access"]["ssh_keys"][0]["fingerprint"].startswith("SHA256:")
    # the owner sees the rental but never the renter's access details
    o = seller.get(f"/api/rentals/{r['id']}").json()
    assert o["access"] is None and o["state"] == "active"
    # incidents: renter opens, owner acknowledges within the SLA response window
    r = post(alice, f"/api/rentals/{r['id']}/incidents", {"reason": "GPU 3 keeps resetting"})
    inc = r["incidents"][0]
    assert inc["status"] == "open" and not inc["late"]
    post(alice, f"/api/incidents/{inc['id']}", {"action": "acknowledge"}, code=403)
    r = post(seller, f"/api/incidents/{inc['id']}", {"action": "resolve", "note": "swapped the card"})
    assert r["incidents"][0]["status"] == "resolved"
    # owner's per-renter view
    renters = seller.get("/api/owner/renters").json()
    a = next(x for x in renters if x["renter"] == "alice")
    assert a["active"] == 1 and len(a["gpus"]) == 8 and a["open_incidents"] == 0
    gpus = {g["id"]: g for g in seller.get("/api/owner/gpus").json()["gpus"]}
    assert gpus[r["gpu_ids"][0]]["current"]["renter"] == "alice"
    # extend, then end
    assert post(alice, f"/api/rentals/{r['id']}/extend", {"hours": 5})["hours"] == 15
    r = post(alice, f"/api/rentals/{r['id']}/end", {"reason": "job finished"})
    assert r["state"] == "ended" and r["access"] is None
    post(bob, f"/api/gpus/{r['gpu_ids'][0]}/rent", {"hours": 1})  # free again


def test_network_test_endpoint_simulated(app, monkeypatch):
    server, login, clusters = app
    monkeypatch.setattr(server, "test_policy", server.__dict__["test_policy"].__globals__["simulate"])
    bob = login("bob", "bob-pass-123")
    rid = bob.get("/api/rentals").json()[0]["id"]
    res = post(bob, f"/api/rentals/{rid}/network-test")
    assert res["mode"] == "simulated" and "table inet gpuproof" in res["nftables"]
    assert "policy drop" in bob.get(f"/api/rentals/{rid}/nftables").json()["text"]


def test_cluster_sale_full_flow_and_ownership(app):
    server, login, clusters = app
    cid = clusters[1]["id"]
    seller, bob, alice = login("seller", "seller-pass-1"), login("bob", "bob-pass-123"), login("alice", "alice-pass-123")
    if clusters[1]["owner"] != clusters[0]["owner"]:
        pytest.skip("seed puts cluster 2 with another owner")
    d = post(bob, "/api/deals", {"cluster_id": cid, "selection": "healthy", "offer": 1000, "note": "bulk buy"})
    gids = d["gpu_ids"]
    assert d["status"] == "offered" and d["you_are"] == "buyer" and d["asking"] > 0
    post(alice, f"/api/deals/{d['id']}/act", {"action": "accept"}, code=404)      # strangers can't see it
    post(bob, f"/api/deals/{d['id']}/act", {"action": "accept"}, code=409)        # buyer can't accept own offer
    post(alice, f"/api/gpus/{gids[0]}/rent", {"hours": 1}, code=409)               # reserved by the deal
    d = post(seller, f"/api/deals/{d['id']}/act", {"action": "counter", "amount": 1200})
    d = post(bob, f"/api/deals/{d['id']}/act", {"action": "accept_counter"})
    assert d["status"] == "inspected" and d["price"] == 1200 and d["inspection"]["snapshot"]["hash"]
    d = post(bob, f"/api/deals/{d['id']}/act", {"action": "fund_escrow"})
    post(bob, f"/api/deals/{d['id']}/act", {"action": "cancel"}, code=409)        # no cancelling with money in escrow
    d = post(seller, f"/api/deals/{d['id']}/act", {"action": "ship", "note": "freight PRO 12345"})
    d = post(bob, f"/api/deals/{d['id']}/act", {"action": "accept_delivery"})
    assert d["status"] == "completed" and d["delivery"]["ok"]
    assert [h["action"] for h in d["history"]][-2:] == ["accept_delivery", "transfer"]
    # bob now owns the GPUs and can manage and relist them
    me = bob.get("/api/me").json()["user"]
    assert me["owner_ref"]
    mine = {g["id"] for g in bob.get("/api/owner/gpus").json()["gpus"]}
    assert set(gids) <= mine
    assert seller.get(f"/api/clusters/{cid}").json()["sold"] == len(gids)


def test_delivery_mismatch_goes_to_dispute_and_refund(app):
    server, login, clusters = app
    alice, root = login("alice", "alice-pass-123"), login("root", "admin-pass-12")
    gid = next(g["id"] for g in alice.get("/api/listings?verdict=healthy&limit=50").json()["rows"]
               if g["owner"] != "owner-u0" and g["id"].startswith("gpu-"))
    owner_ref = server.GPUS[gid]["gpu"]["listing"]["owner"]
    server.STORE.create_user("seller2", "seller2-pass1", "owner", owner_ref)
    s2 = login("seller2", "seller2-pass1")
    d = post(alice, "/api/deals", {"gpu_id": gid})
    d = post(s2, f"/api/deals/{d['id']}/act", {"action": "accept"})
    d = post(alice, f"/api/deals/{d['id']}/act", {"action": "fund_escrow"})
    d = post(s2, f"/api/deals/{d['id']}/act", {"action": "ship", "note": "courier"})
    # the card degrades in transit
    rep = dict(server.GPUS[gid]["report"], verdict="failing", score=10)
    server.add_gpu(server.GPUS[gid]["gpu"], rep)
    post(alice, f"/api/deals/{d['id']}/act", {"action": "accept_delivery"}, code=409)
    d = post(alice, f"/api/deals/{d['id']}/act", {"action": "dispute", "note": "arrived dead"})
    post(s2, f"/api/deals/{d['id']}/act", {"action": "refund"}, code=409)
    d = post(root, f"/api/deals/{d['id']}/act", {"action": "refund"})
    assert d["status"] == "refunded" and server.GPUS[gid]["gpu"]["listing"]["owner"] == owner_ref
