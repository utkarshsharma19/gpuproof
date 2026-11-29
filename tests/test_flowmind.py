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
