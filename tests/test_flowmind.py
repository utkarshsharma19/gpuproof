"""FlowMind MCP client and network witness, against a fake MCP server (no Docker needed)."""
import json

import httpx

from gpuproof import flowmind as FM
from gpuproof.monitor import network_findings


def fake_transport(talkers, anomalies):
    def handle(req: httpx.Request):
        body = json.loads(req.content)
        if body["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"serverInfo": {"name": "FlowMind"}}},
                                  headers={"mcp-session-id": "s1"})
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        assert req.headers["mcp-session-id"] == "s1"
        name = body["params"]["name"]
        data = {"get_top_talkers": talkers, "get_recent_anomalies": anomalies, "summarize_protocol_mix": {"protocols": []}}[name]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": json.dumps(data)}]}})
    return httpx.MockTransport(handle)


def test_witness_and_findings(monkeypatch):
    talkers = {"top_pairs": [{"src_ip": "10.0.0.3", "dst_ip": "10.0.0.2", "protocol": "TCP", "bytes_estimated": 900_000_000, "pct_of_total": 99},
                             {"src_ip": "10.0.0.9", "dst_ip": "10.0.0.8", "protocol": "UDP", "bytes_estimated": 1000, "pct_of_total": 1}],
               "confidence_note": "Avg sampling rate 1:64."}
    anomalies = {"anomalies": [{"device": "10.0.0.2", "type": "traffic_spike", "severity": "high", "summary": "Inbound 9x baseline"}],
                 "plain_summary": "1 anomaly"}
    real = httpx.Client
    monkeypatch.setattr(FM.httpx, "Client", lambda **kw: real(transport=fake_transport(talkers, anomalies), **kw))
    w = FM.witness(["10.0.0.2"], window_minutes=15, base="http://flowmind/mcp")
    assert w["seen"] and w["in_bps"] == round(900_000_000 * 8 / 900) and len(w["peers"]) == 1 and w["anomalies"][0]["type"] == "traffic_spike"
    f = network_findings(w, rented=True, agent_fresh=True)
    assert f["network_anomaly"]["severity"] == "serious" and "network_unseen" not in f
    w2 = FM.witness(["10.0.0.77"], window_minutes=15, base="http://flowmind/mcp")
    assert not w2["seen"] and not w2["anomalies"]
    assert "network_unseen" in network_findings(w2, rented=True, agent_fresh=True)
    assert network_findings(w2, rented=False, agent_fresh=True) == {}


def test_only_read_tools_allowed():
    c = FM.Client("http://flowmind/mcp")
    try:
        c.call("delete_everything")
        raise AssertionError("should refuse")
    except FM.FlowMindError as e:
        assert "not allowed" in str(e)


def test_owner_connect_and_listing_requirement(monkeypatch, tmp_path):
    """Owner connects their network: GPUProof stores the read key encrypted, uses it for the witness,
    and a machine is only listed once FlowMind has seen it."""
    import importlib, os, time
    os.environ.update(GPUPROOF_DATA_DIR=str(tmp_path), GPUPROOF_DB=str(tmp_path / "app.db"), GPUPROOF_SCHEDULER="0")
    from gpuproof import llm
    llm.TRACE_DIR = tmp_path / "traces"
    import gpuproof.server as server
    server = importlib.reload(server)
    from fastapi.testclient import TestClient
    H = {"X-GPUProof": "1"}
    monkeypatch.setenv("FLOWMIND_MCP_URL", "http://fm/mcp"); monkeypatch.setenv("FLOWMIND_API_URL", "http://fm-api")
    calls = {}
    monkeypatch.setattr(server.FM, "provision_tenant", lambda slug, name: {"tenant_id": "t-1", "edge_key": "fm_live_EDGE", "reader_key": "fm_live_READ"})
    def fake_witness(ips, window_minutes=15, base=None, tenant_key=None):
        calls["key"] = tenant_key
        return {"enabled": True, "seen": True, "ips": ips, "in_bps": 10, "out_bps": 5, "peers": [], "anomalies": [], "window_minutes": 15}
    monkeypatch.setattr(server.FM, "witness", fake_witness)
    server.STORE.create_user("netown", "owner-pass-n1", "owner")
    c = TestClient(server.app); assert c.post("/api/auth/login", json={"username": "netown", "password": "owner-pass-n1"}, headers=H).status_code == 200
    assert c.get("/api/owner/network").json()["connected"] is False
    r = c.post("/api/owner/network/connect", headers=H).json()
    assert r["edge_key"] == "fm_live_EDGE" and "shown once" in r["note"]
    raw = server.STORE.kv_get(f"flowmind:{server.STORE.get_user_by_name('netown')['owner_ref']}")
    assert "fm_live_READ" not in raw                                   # stored encrypted
    a = {"agent_id": "agt-x", "owner_ref": server.STORE.get_user_by_name("netown")["owner_ref"], "last_ip": "203.0.113.9", "meta": "{}"}
    server.STORE.q("INSERT INTO agents(agent_id,owner_ref,public_key,label,created,meta,gpu_ids,last_seq,last_hash,last_ip) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   ("agt-x", a["owner_ref"], "pk", "box", time.time(), "{}", "[]", 0, "0" * 64, "203.0.113.9"))
    w = server._witness(server.STORE.q("SELECT * FROM agents WHERE agent_id='agt-x'", one=True), max_age=0)
    assert w["seen"] and calls["key"] == "fm_live_READ"
    assert server.STORE.q("SELECT network_seen FROM agents WHERE agent_id='agt-x'", one=True)["network_seen"]
    for k in ("GPUPROOF_DATA_DIR", "GPUPROOF_DB"):
        os.environ.pop(k, None)
