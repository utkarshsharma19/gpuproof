"""API security and flow tests on a throwaway data dir (mock model only)."""
import importlib
import os

import pytest


@pytest.fixture(scope="module")
def srv(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    os.environ["GPUPROOF_DATA_DIR"] = str(d)
    os.environ["GPUPROOF_DB"] = str(d / "app.db")
    os.environ["GPUPROOF_TRACE_DIR"] = str(d / "traces")
    from gpuproof import cli, llm, synth
    importlib.reload(llm)
    importlib.reload(cli)
    fleet = synth.generate(80, seed=7)
    synth.write_fleet(d / "fleet.jsonl", fleet)
    import gpuproof.server as server
    server = importlib.reload(server)
    from fastapi.testclient import TestClient
    owner_ref = fleet[0]["listing"]["owner"]
    server.STORE.create_user("own1", "owner-pass-123", "owner", owner_ref)
    server.STORE.create_user("rent1", "renter-pass-123", "renter")
    server.STORE.create_user("rent2", "renter-pass-456", "renter")
    yield server, TestClient, fleet
    for k in ("GPUPROOF_DATA_DIR", "GPUPROOF_DB", "GPUPROOF_TRACE_DIR"):
        os.environ.pop(k, None)


H = {"X-GPUProof": "1"}


def login(srv, user, pw):
    server, TC, _ = srv
    c = TC(server.app)
    r = c.post("/api/auth/login", json={"username": user, "password": pw}, headers=H)
    assert r.status_code == 200, r.text
    return c


def test_csrf_header_required(srv):
    server, TC, _ = srv
    r = TC(server.app).post("/api/auth/login", json={"username": "own1", "password": "owner-pass-123"})
    assert r.status_code == 403


def test_wrong_password_and_lockout(srv):
    server, TC, _ = srv
    c = TC(server.app)
    for _ in range(5):
        assert c.post("/api/auth/login", json={"username": "rent2", "password": "nope-nope-nope"}, headers=H).status_code == 401
    r = c.post("/api/auth/login", json={"username": "rent2", "password": "renter-pass-456"}, headers=H)
    assert r.status_code == 429


def test_cookie_is_httponly_strict(srv):
    server, TC, _ = srv
    r = TC(server.app).post("/api/auth/login", json={"username": "rent1", "password": "renter-pass-123"}, headers=H)
    ck = r.headers["set-cookie"].lower()
    assert "httponly" in ck and "samesite=strict" in ck


def test_security_headers(srv):
    server, TC, _ = srv
    r = TC(server.app).get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"] and r.headers["x-frame-options"] == "DENY"


def test_full_rent_rules_sla_flow_and_isolation(srv):
    server, TC, fleet = srv
    gid = fleet[0]["id"]
    anon = TC(server.app)
    assert anon.post(f"/api/gpus/{gid}/rent", json={"hours": 5}, headers=H).status_code == 401
    owner = login(srv, "own1", "owner-pass-123")
    assert owner.post(f"/api/gpus/{gid}/rent", json={"hours": 5}, headers=H).status_code == 403  # owners don't rent

    # owner sets security rules and renter scope
    r = owner.post(f"/api/owner/gpus/{gid}/policy", headers=H, json={
        "text": "Block inbound port 3389. Block all traffic from 10.0.0.0/8.",
        "scope": {"inbound_ports": "22,8000-8999", "protocols": ["tcp"], "require_specific_source": True,
                  "min_prefix": 16, "renter_may_change_outbound": False}})
    assert r.status_code == 200 and len(r.json()["owner_rules"]) == 2

    renter = login(srv, "rent1", "renter-pass-123")
    rid = renter.post(f"/api/gpus/{gid}/rent", json={"hours": 5}, headers=H).json()["id"]
    r = renter.post(f"/api/rentals/{rid}/rules", headers=H, json={
        "text": "Allow SSH from 203.0.113.0/24. Allow port 3389 from 203.0.113.0/24. Allow port 8888 from anywhere"})
    res = [d["result"] for d in r.json()["decisions"]]
    assert res == ["accepted", "refused", "refused"]

    # another renter cannot see or touch this rental
    other = login(srv, "rent2", "renter-pass-456") if False else None
    stranger = TC(server.app)
    server.STORE.create_user("rent3", "renter-pass-789", "renter")
    stranger.post("/api/auth/login", json={"username": "rent3", "password": "renter-pass-789"}, headers=H)
    assert stranger.get(f"/api/rentals/{rid}").status_code == 404
    assert stranger.post(f"/api/rentals/{rid}/rules", json={"text": "allow ssh from 1.2.3.4"}, headers=H).status_code == 404
    # owner cannot write renter rules; renter cannot write owner rules
    assert owner.post(f"/api/rentals/{rid}/rules", json={"text": "x"}, headers=H).status_code == 403
    assert renter.post(f"/api/owner/gpus/{gid}/policy", json={"text": "x"}, headers=H).status_code == 403

    # SLA: both sign the same hash, then it locks
    sla = renter.get("/api/slas").json()[0]
    assert sla["status"] == "draft"
    r = renter.post(f"/api/slas/{sla['id']}/sign", json={"terms_hash": "wrong", "agree": True}, headers=H)
    assert r.status_code == 409
    renter.post(f"/api/slas/{sla['id']}/sign", json={"terms_hash": sla["terms_hash"], "agree": True}, headers=H)
    r = owner.post(f"/api/slas/{sla['id']}/sign", json={"terms_hash": sla["terms_hash"], "agree": True}, headers=H)
    assert r.json()["status"] == "active"
    t = dict(sla["terms"], max_temp_c=70)
    assert owner.post(f"/api/slas/{sla['id']}/terms", json={"terms": t}, headers=H).status_code == 409
    chk = renter.post(f"/api/slas/{sla['id']}/check", headers=H).json()
    assert chk["result"]["status"] in ("compliant", "in_breach") and chk["explanation"]["source"] == "mock"
    assert stranger.post(f"/api/slas/{sla['id']}/check", headers=H).status_code == 404


def test_owner_upload_real_logs_and_earnings(srv):
    from tests.test_ingest import CSV, KERNEL
    owner = login(srv, "own1", "owner-pass-123")
    r = owner.post("/api/owner/upload", headers=H, json={
        "files": [{"name": "t.csv", "text": CSV}, {"name": "k.log", "text": KERNEL}],
        "age_months": 10, "power_on_hours": 3000, "sla_id": "STD-24", "buy_usd": 900,
        "rent_per_hr": 0.25, "region": "tx", "attest": True})
    assert r.status_code == 200, r.text
    gid = r.json()[0]["id"]
    assert owner.post(f"/api/owner/gpus/{gid}/check", headers=H).json()["verdict"] == "failing"  # Xid 79
    e = owner.get(f"/api/owner/earnings?gid={gid}").json()
    assert e["inputs"]["power_source"].startswith("real") and set(e["series"]) == {"lend", "sell_now", "lend_then_sell", "idle"}
    mine = {g["id"] for g in owner.get("/api/owner/gpus").json()["gpus"]}
    assert gid in mine
