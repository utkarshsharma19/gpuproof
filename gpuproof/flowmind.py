"""FlowMind network witness: GPUProof asks the owner's or the platform's FlowMind MCP server (sFlow from hosts and
switches) about a machine's network. The data comes from the network, not from GPUProof's agent, so it can confirm
or contradict what the agent reports.

Transport: MCP over streamable HTTP (JSON responses). Read-only tools only.
Config: FLOWMIND_MCP_URL (e.g. https://flowmind-mcp.onrender.com/mcp; unset = feature off),
        FLOWMIND_MCP_TOKEN (bearer token the hosted MCP server requires).
Each owner has their own FlowMind tenant; GPUProof sends that owner's read key (X-FlowMind-Key) so the
MCP server reads only that owner's network data.
"""
from __future__ import annotations

import json
import os
import time

import httpx

TOOLS = ("get_top_talkers", "get_interface_utilization", "get_recent_anomalies", "summarize_protocol_mix",
         "detect_fabric_imbalance", "get_rdma_health")


class FlowMindError(RuntimeError):
    pass


def url() -> str | None:
    return os.environ.get("FLOWMIND_MCP_URL") or None


class Client:
    def __init__(self, base: str, timeout: float = 15, tenant_key: str | None = None):
        self.base = base
        h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if os.environ.get("FLOWMIND_MCP_TOKEN"):
            h["Authorization"] = f"Bearer {os.environ['FLOWMIND_MCP_TOKEN']}"
        if tenant_key:
            h["X-FlowMind-Key"] = tenant_key
        self.http = httpx.Client(timeout=timeout, headers=h)
        self.session = None
        self._id = 0

    def _rpc(self, method: str, params: dict | None = None, notify: bool = False):
        self._id += 1
        body = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {}), **({} if notify else {"id": self._id})}
        h = {"mcp-session-id": self.session} if self.session else {}
        try:
            r = self.http.post(self.base, json=body, headers=h)
        except httpx.HTTPError as e:
            raise FlowMindError(f"FlowMind not reachable: {e}") from e
        if r.headers.get("mcp-session-id"):
            self.session = r.headers["mcp-session-id"]
        if notify:
            return None
        if r.status_code != 200:
            raise FlowMindError(f"FlowMind HTTP {r.status_code}: {r.text[:200]}")
        text = r.text
        if r.headers.get("content-type", "").startswith("text/event-stream"):   # take the last data: line
            text = [l[5:].strip() for l in text.splitlines() if l.startswith("data:")][-1]
        d = json.loads(text)
        if "error" in d:
            raise FlowMindError(str(d["error"])[:200])
        return d["result"]

    def init(self):
        self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "gpuproof", "version": "0.1"}})
        self._rpc("notifications/initialized", notify=True)
        return self

    def tools(self) -> list[str]:
        return [t["name"] for t in self._rpc("tools/list", {})["tools"]]

    def call(self, name: str, **args) -> dict:
        if name not in TOOLS:
            raise FlowMindError(f"tool {name} not allowed")
        res = self._rpc("tools/call", {"name": name, "arguments": args})
        if res.get("structuredContent") is not None:
            out = res["structuredContent"]
            return out.get("result", out) if isinstance(out, dict) and set(out) == {"result"} else out
        for c in res.get("content", []):
            if c.get("type") == "text":
                try:
                    return json.loads(c["text"])
                except json.JSONDecodeError:
                    return {"text": c["text"]}
        return {}


def witness(ips: list[str], window_minutes: int = 15, base: str | None = None, tenant_key: str | None = None) -> dict:
    """What the network says about these machine addresses: traffic, top peers, link load, anomalies."""
    base = base or url()
    if not base:
        return {"enabled": False}
    c = Client(base, tenant_key=tenant_key).init()
    t0 = time.time()
    talkers = c.call("get_top_talkers", window_minutes=window_minutes, limit=50)
    anomalies = c.call("get_recent_anomalies", since_minutes=max(30, window_minutes))
    try:
        mix = c.call("summarize_protocol_mix", window_minutes=window_minutes)
    except FlowMindError:
        mix = None
    rows = talkers.get("top_pairs") or talkers.get("talkers") or talkers.get("results") or []
    secs = window_minutes * 60
    def bps(r):
        return float(r.get("bps") or (r.get("bytes_estimated") or r.get("bytes") or 0) * 8 / secs)
    src = lambda r: r.get("src_ip") or r.get("src")
    dst = lambda r: r.get("dst_ip") or r.get("dst")
    mine = [r for r in rows if src(r) in ips or dst(r) in ips]
    out_bps = sum(bps(r) for r in mine if src(r) in ips)
    in_bps = sum(bps(r) for r in mine if dst(r) in ips)
    an = anomalies.get("anomalies") or anomalies.get("results") or []
    return {"enabled": True, "source": base, "time": time.time(), "took_s": round(time.time() - t0, 2), "window_minutes": window_minutes,
            "ips": ips, "seen": bool(mine), "out_bps": round(out_bps), "in_bps": round(in_bps),
            "peers": [{"src": src(r), "dst": dst(r), "bps": round(bps(r)), "protocol": r.get("protocol"), "pct": r.get("pct_of_total")}
                      for r in sorted(mine, key=bps, reverse=True)[:10]],
            "anomalies": [a for a in an if any(ip in json.dumps(a) for ip in ips)][:10],
            "anomaly_summary": anomalies.get("plain_summary"),
            "confidence_note": talkers.get("confidence_note"), "protocol_mix": mix,
            "raw_counts": {"talkers": len(rows), "anomalies": len(an)}}


def api_url() -> str | None:
    return os.environ.get("FLOWMIND_API_URL") or None


def provision_tenant(slug: str, name: str) -> dict:
    """Create (or re-key) this owner's FlowMind tenant. Returns tenant_id, edge_key, reader_key."""
    base, tok = api_url(), os.environ.get("FLOWMIND_PLATFORM_TOKEN", "")
    if not base or not tok:
        raise FlowMindError("FlowMind is not configured on this server (FLOWMIND_API_URL / FLOWMIND_PLATFORM_TOKEN).")
    try:
        r = httpx.post(base.rstrip("/") + "/platform/tenants", json={"slug": slug, "name": name},
                       headers={"X-Platform-Token": tok}, timeout=60)
    except httpx.HTTPError as e:
        raise FlowMindError(f"FlowMind not reachable: {e}") from e
    if r.status_code != 200:
        raise FlowMindError(f"FlowMind refused: HTTP {r.status_code} {r.text[:150]}")
    return r.json()
