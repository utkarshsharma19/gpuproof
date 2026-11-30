"""End-to-end flows through the API: cluster rentals, the rental lifecycle, and buying/selling."""
import importlib
import json
import os

import pytest

H = {"X-GPUProof": "1"}


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    d = tmp_path_factory.mktemp("flows")
    os.environ.update(GPUPROOF_DATA_DIR=str(d), GPUPROOF_DB=os.environ.get("GPUPROOF_TEST_PG") or str(d / "app.db"), GPUPROOF_TRACE_DIR=str(d / "traces"), GPUPROOF_SCHEDULER="0")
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
    assert r["state"] == "active" and r["access"]["real"] is False and r["access"]["ssh"] is None
    post(alice, f"/api/rentals/{r['id']}/ssh-keys", {"key": "not a key"}, code=422)
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGq0b7pVqk3s0bqPz6l4yv0k8m3c0h1n2b3v4c5x6z7a alice@laptop"
    r = post(alice, f"/api/rentals/{r['id']}/ssh-keys", {"key": key})
    assert r["access"]["ssh"] is None and r["access"]["ssh_keys"][0]["fingerprint"].startswith("SHA256:")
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
    res = post(bob, f"/api/rentals/{rid}/network-test?where=docker")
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
    gid = next(g["id"] for g in alice.get("/api/listings?scope=demo&verdict=healthy&limit=50").json()["rows"]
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


def test_pool_two_owners_rent_and_split(app):
    """Two owners pool GPUs; renter rents across both; revenue splits by GPU rate minus manager fee."""
    server, login, clusters = app
    st = server.STORE
    # two owners, each with standalone healthy GPUs
    rows = [r for r in server.ROWS if r["verdict"] == "healthy" and r["id"].startswith("gpu-") and r["id"] not in server.busy_gpus()]
    from collections import Counter
    cnt = Counter(r["owner"] for r in rows)
    owners = sorted(o for o, n in cnt.items() if n >= 2)[:2]
    if len(owners) < 2:  # small test fleet: give the second owner two GPUs
        extra = [r for r in rows if r["owner"] != owners[0]][:2]
        for r in extra:
            r["owner"] = "owner-zz"; server.GPUS[r["id"]]["gpu"]["listing"]["owner"] = "owner-zz"
        owners = [owners[0], "owner-zz"]
    a_ids = [r["id"] for r in rows if r["owner"] == owners[0]][:2]
    b_ids = [r["id"] for r in rows if r["owner"] == owners[1]][:2]
    st.create_user("ownA", "ownA-pass-123", "owner", owners[0]); st.create_user("ownB", "ownB-pass-123", "owner", owners[1])
    A, B, alice = login("ownA", "ownA-pass-123"), login("ownB", "ownB-pass-123"), login("alice", "alice-pass-123")
    p = post(A, "/api/pools", {"name": "Friends pool", "gpu_ids": a_ids, "invite": ["ownB"], "for_rent": True, "for_sale": True})
    pid = p["id"]
    assert p["status"] == "forming" and len(p["members"]) == 2
    post(B, f"/api/pools/{pid}/contribute", {"gpu_ids": a_ids}, code=404)          # cannot contribute someone else's GPUs
    p = post(B, f"/api/pools/{pid}/contribute", {"gpu_ids": b_ids})
    h = p["terms_hash"]
    post(alice, f"/api/pools/{pid}/rent", {"count": 3, "hours": 2}, code=409)       # not signed yet
    post(A, f"/api/pools/{pid}/sign", {"terms_hash": h, "agree": True})
    p = post(B, f"/api/pools/{pid}/sign", {"terms_hash": h, "agree": True})
    assert p["status"] == "active" and p["kind"] == "fleet" and p["gpus"] == 4
    r = post(alice, f"/api/pools/{pid}/rent", {"count": 4, "hours": 2})
    assert len(r["gpu_ids"]) == 4 and "fleet" in r["allocation"]
    # pool manager signs the SLA for the pool; both members can see the rental
    sla = alice.get(f"/api/slas/{r['sla']['id']}").json()
    post(alice, f"/api/slas/{sla['id']}/sign", {"terms_hash": sla["terms_hash"], "agree": True})
    post(A, f"/api/slas/{sla['id']}/sign", {"terms_hash": sla["terms_hash"], "agree": True})
    assert B.get(f"/api/rentals/{r['id']}").status_code == 200
    # readiness ran automatically and can be run manually
    hist = alice.get(f"/api/readiness/rental/{r['id']}").json()
    assert hist and {h["trigger"] for h in hist} >= {"rental created", "SLA signed, rental active"}
    rep = post(alice, "/api/readiness", {"kind": "rental", "id": r["id"]})
    names = {c["check"]: c["status"] for c in rep["checks"]}
    assert names["SLA signed by both sides"] == "pass" and names["pool agreement signed by every member"] == "pass"
    assert rep["analysis"]["summary"]
    # end and check the ledger split
    server.STORE.q("UPDATE rentals SET activated=? WHERE id=?", (__import__("time").time() - 3600, r["id"]))
    post(alice, f"/api/rentals/{r['id']}/end", {"reason": "done"})
    la, lb = A.get("/api/owner/ledger").json(), B.get("/api/owner/ledger").json()
    total = server.STORE.q("SELECT total FROM rentals WHERE id=?", (r["id"],), one=True)["total"]
    assert la["total"] > 0 and lb["total"] > 0 and round(la["total"] + lb["total"], 2) == round(total, 2)
    # changing contributions clears signatures
    p = post(A, f"/api/pools/{pid}/contribute", {"gpu_ids": a_ids[:1]})
    assert p["status"] == "forming"


def test_pool_sale_needs_every_seller(app):
    server, login, clusters = app
    A, B, bob = login("ownA", "ownA-pass-123"), login("ownB", "ownB-pass-123"), login("bob", "bob-pass-123")
    pid = A.get("/api/pools").json()[0]["id"]
    p = A.get(f"/api/pools/{pid}").json()
    for c in (A, B):
        post(c, f"/api/pools/{pid}/sign", {"terms_hash": p["terms_hash"], "agree": True})
    d = post(bob, "/api/deals", {"pool_id": pid, "selection": "available"})
    assert len(d["sellers"]) == 2
    d = post(A, f"/api/deals/{d['id']}/act", {"action": "accept"})
    assert d["status"] == "offered"                              # one of two accepted
    post(B, f"/api/deals/{d['id']}/act", {"action": "counter", "amount": 5}, code=409)   # only the manager counters
    d = post(B, f"/api/deals/{d['id']}/act", {"action": "accept"})
    assert d["status"] in ("inspected", "inspection_failed")


def test_readiness_redacts_security_for_strangers(app):
    server, login, clusters = app
    alice = login("alice", "alice-pass-123")
    cid = clusters[3]["id"]
    owner_ref = clusters[3]["owner"]
    gid = clusters[3]["nodes"][0]["gpus"][0]
    server.STORE.q("INSERT OR REPLACE INTO gpu_policy(gpu_id,owner_rules,owner_text,scope,version,updated) VALUES(?,?,?,?,?,?)",
                   (gid, json.dumps([{"id": "o1", "party": "owner", "action": "allow", "direction": "inbound", "protocol": "tcp",
                                      "ports": "22", "peer": {"type": "any", "value": "any"}, "source_text": "ssh", "note": ""}]),
                    "ssh", json.dumps({"inbound_ports": "22", "protocols": ["tcp"], "require_specific_source": False,
                                       "min_prefix": 8, "renter_may_change_outbound": False}), 1, 0))
    rep = post(alice, "/api/readiness", {"kind": "cluster", "id": cid, "count": 8})
    sec = [c for c in rep["checks"] if c["area"] == "security" and c["status"] != "pass"]
    assert sec and all("details are shown to the owner" in c["detail"] for c in sec)


def test_sla_document_templates_clauses_pdf(app):
    """Template, + clause, GPU-based recommendations, measured uptime from alerts, and the PDF."""
    import json, time
    server, login, clusters = app
    bob = login("bob", "bob-pass-123")
    busy = server.busy_gpus()
    gid = next(g["id"] for g in reversed(bob.get("/api/listings?scope=demo&verdict=healthy&limit=80").json()["rows"])
               if g["id"].startswith("gpu-") and g["owner"] != "owner-u0" and g["id"] not in busy)
    rid = post(bob, f"/api/gpus/{gid}/rent", {"hours": 96})["id"]
    sla = next(x for x in bob.get("/api/slas").json() if x["rental"] == rid)
    assert sla["terms"]["template"] in ("starter", "production") and {c["key"] for c in sla["terms"]["clauses"]} >= {"data_wipe", "network_scope"}
    lib = bob.get("/api/sla/library").json()
    assert set(lib["templates"]) == {"starter", "production", "critical"} and "fabric" in lib["clauses"]
    doc = bob.get(f"/api/slas/{sla['id']}/document").json()
    titles = [x["title_n"] for x in doc["sections"]]
    assert titles[0].startswith("1. Parties") and any("Renter data" in t for t in titles)
    assert "alert records" in next(x["text"] for x in doc["sections"] if x["id"] == "availability")
    assert any(r["id"] == "replacement" for r in doc["recommendations"])          # 96-hour rental -> replacement clause suggested
    # switch to Critical and add a custom clause
    t = sla["terms"] | lib["templates"]["critical"]["set"] | {"template": "critical"}
    t["clauses"] = t["clauses"] + [{"key": "custom", "title": "Quiet hours", "params": {"text": "No maintenance 9am-6pm renter time."}}]
    s2 = post(bob, f"/api/slas/{sla['id']}/terms", {"terms": t})
    assert s2["terms"]["uptime_pct"] == 99.5 and s2["terms"]["clauses"][-1]["title"] == "Quiet hours"
    doc = bob.get(f"/api/slas/{sla['id']}/document").json()
    assert any("No maintenance 9am-6pm" in x["text"] for x in doc["sections"])
    assert doc["context"]["synthetic"] and not any(r["id"] == "level" for r in doc["recommendations"])   # demo GPU: no trust-level advice
    bad = dict(t, clauses=[{"key": "rm -rf", "params": {}}])
    assert bob.post(f"/api/slas/{sla['id']}/terms", json={"terms": bad}, headers=H).status_code == 422
    pdf = bob.get(f"/api/slas/{sla['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-" and len(pdf.content) > 2000
    # measured uptime: activate, record a 90-minute outage alert, check
    seller_ref = server.GPUS[gid]["gpu"]["listing"]["owner"]
    server.STORE.q("UPDATE rentals SET status='active', activated=? WHERE id=?", (time.time() - 10 * 3600, rid))
    server.STORE.q("INSERT INTO alerts(id,gpu_id,owner_ref,rental_id,rule,severity,status,title,detail,evidence,opened,updated,resolved)"
                   " VALUES('alr-test1',?,?,?,'silent','serious','resolved','quiet','x','{}',?,?,?)",
                   (gid, seller_ref, rid, time.time() - 5 * 3600, time.time(), time.time() - 3.5 * 3600))
    chk = post(bob, f"/api/slas/{sla['id']}/check")
    up = next(f for f in chk["result"]["findings"] if f["term"] == "uptime_pct")
    assert up["measured"] and up["status"] == "breach" and "90" in up["text"] and chk["result"]["credit_pct"] >= 50
    assert login("alice", "alice-pass-123").get(f"/api/slas/{sla['id']}/pdf").status_code == 404   # not her agreement


def test_old_sla_terms_get_new_defaults(app):
    """Agreements saved before templates/clauses existed must still open (the SLA page crashed on them)."""
    import json
    server, login, clusters = app
    bob = login("bob", "bob-pass-123")
    s = bob.get("/api/slas").json()[0]
    old = {k: v for k, v in s["terms"].items() if k not in ("template", "credit_tiers", "downtime_unit_min", "claim_days",
                                                            "replacement_hours", "maintenance_notice_hours", "maintenance_max_hours_month", "clauses")}
    server.STORE.q("UPDATE slas SET terms=? WHERE id=?", (json.dumps(old), s["id"]))
    got = bob.get(f"/api/slas/{s['id']}").json()["terms"]
    assert got["clauses"] == [] and got["credit_tiers"] and got["claim_days"] == 30
    assert bob.get(f"/api/slas/{s['id']}/document").status_code == 200
