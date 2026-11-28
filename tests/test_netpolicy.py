"""Network policy: compile to nftables, simulate, probe; real Docker sandbox when available."""
import pytest

from gpuproof.netpolicy import compile_nft, decide, make_probes
from gpuproof.nettest import docker_available, run_sandbox, simulate
from gpuproof.rules import Peer, Rule, effective_policy


def R(id, action, direction="inbound", protocol="tcp", ports="any", peer=("any", "any"), party="owner"):
    return Rule(id=id, party=party, action=action, direction=direction, protocol=protocol, ports=ports,
                peer=Peer(type=peer[0], value=peer[1]))


OWNER = [R("owner-1", "deny", ports="3389"),
         R("owner-2", "deny", protocol="any", peer=("cidr", "10.0.0.0/8")),
         R("owner-3", "deny", direction="outbound", ports="25")]
RENTER = [R("renter-1", "allow", ports="22", peer=("cidr", "203.0.113.0/24"), party="renter"),
          R("renter-2", "allow", ports="8000-8010", peer=("cidr", "203.0.113.0/24"), party="renter")]


def policy():
    return effective_policy(OWNER, RENTER)["rules"]


def test_compile_has_ordered_rules_and_defaults():
    out = compile_nft(policy())
    t = out["text"]
    assert "policy drop;" in t and "policy accept;" in t and "ct state established,related accept" in t
    assert t.index("tcp dport 3389 drop") < t.index("ip saddr 203.0.113.0/24 tcp dport 22 accept")
    assert "ip saddr 10.0.0.0/8 drop" in t and "tcp dport 25 drop" in t
    assert "tcp dport 8000-8010 accept" in t and out["rule_count"] == 5


def test_compile_port_lists_any_protocol_and_hosts_skipped():
    rules = [dict(r.model_dump(), origin="owner") for r in
             [R("a", "allow", protocol="any", ports="22,443", peer=("cidr", "198.51.100.0/24")),
              R("b", "deny", peer=("host", "evil.example.com"))]]
    out = compile_nft(rules)
    assert "meta l4proto { tcp, udp } th dport { 22, 443 } accept" in out["text"]
    assert out["skipped"] and "host names" in out["skipped"][0]


def test_comment_cannot_inject():
    r = dict(R("x", "deny").model_dump(), origin="owner", id='x" accept; flush ruleset; #')
    assert 'flush ruleset; #' not in compile_nft([r])["text"].split("flush ruleset", 1)[1]


def test_decide_first_match_and_defaults():
    p = policy()
    d = lambda **k: decide(p, {"direction": "inbound", "proto": "tcp", **k})[0]
    assert d(port=22, ip="203.0.113.10") == "accept"
    assert d(port=22, ip="198.51.100.7") == "drop"          # not the renter's network
    assert d(port=3389, ip="203.0.113.10") == "drop"        # owner block wins
    assert d(port=8005, ip="203.0.113.10") == "accept"
    assert d(port=22, ip="10.1.2.3") == "drop"
    assert decide(p, {"direction": "outbound", "proto": "tcp", "port": 25, "ip": "198.51.100.77"})[0] == "drop"
    assert decide(p, {"direction": "outbound", "proto": "tcp", "port": 443, "ip": "198.51.100.77"})[0] == "accept"


def test_probes_cover_rules_edges_and_both_outcomes():
    probes = make_probes(policy())
    assert {p["expect"] for p in probes} == {"accept", "drop"}
    assert any(p["port"] == 8011 and p["expect"] == "drop" for p in probes)   # just past the allowed range
    assert any(p["ip"].startswith("203.0.114") or p["ip"].startswith("203.0.113.") for p in probes)
    assert all(not p["ip"].startswith("172.1") for p in probes)  # avoid Docker's own ranges


def test_simulated_mode_is_labeled():
    s = simulate(policy())
    assert s["mode"] == "simulated" and s["ok"] is None and all(p["status"] == "not_run" for p in s["probes"])


@pytest.mark.skipif(not docker_available(), reason="Docker not running")
def test_real_sandbox_enforces_policy():
    r = run_sandbox(policy())
    bad = [p for p in r["probes"] if p["status"] != "pass"]
    assert r["mode"] == "docker" and r["ok"], bad
    assert r["total"] >= 8


def _vms():
    try:
        from gpuproof.nettest_vm import vms_ready
        return vms_ready()
    except Exception:
        return False


@pytest.mark.skipif(not _vms(), reason="Multipass VMs gp-host/gp-client not running")
def test_real_vms_enforce_policy():
    from gpuproof.nettest_vm import run, sh, HOST
    r = run(policy())
    assert r["mode"] == "vm" and r["ok"], [p for p in r["probes"] if p["status"] != "pass"]
    assert r["host_still_managed"] and "gpuproof" not in sh(HOST, "nft list tables")   # cleaned up
