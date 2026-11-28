import pytest

from gpuproof.llm import Budget
from gpuproof.mock import MockClient
from gpuproof.rules import (Peer, Rule, effective_policy, explain_conflicts, find_conflicts,
                            narrow, overlap, parse_ports, parse_rules, render_preview)


def R(action="deny", direction="inbound", protocol="tcp", ports="22", peer=("any", "any"),
      party="owner", id="x"):
    return Rule(id=id, party=party, action=action, direction=direction, protocol=protocol,
                ports=ports, peer=Peer(type=peer[0], value=peer[1]))


# ---- overlap cases ----

def test_cidr_contains():
    ov = overlap(R(peer=("cidr", "10.0.0.0/8")), R(peer=("cidr", "10.1.2.0/24")))
    assert ov and ov["peer"]["value"] == "10.1.2.0/24"


def test_cidr_disjoint():
    assert overlap(R(peer=("cidr", "10.0.0.0/8")), R(peer=("cidr", "192.168.0.0/16"))) is None


def test_single_ip_becomes_cidr32():
    p = Peer(type="host", value="203.0.113.7")
    assert p.type == "cidr" and p.value == "203.0.113.7/32"


def test_port_ranges_intersect():
    ov = overlap(R(ports="8000-8010"), R(ports="8005-9000"))
    assert ov["ports"] == "8005-8010"


def test_port_ranges_disjoint():
    assert overlap(R(ports="8000-8010"), R(ports="8011-8020")) is None


def test_port_list_vs_range():
    assert overlap(R(ports="22,443"), R(ports="400-500"))["ports"] == "443"


def test_any_port_any_protocol_any_peer():
    ov = overlap(R(protocol="any", ports="any"), R(protocol="udp", ports="53", peer=("cidr", "1.1.1.1/32")))
    assert ov["protocol"] == "udp" and ov["ports"] == "53" and ov["peer"]["value"] == "1.1.1.1/32"


def test_protocol_mismatch():
    assert overlap(R(protocol="tcp"), R(protocol="udp")) is None


def test_direction_mismatch():
    assert overlap(R(direction="inbound"), R(direction="outbound")) is None


def test_two_different_hosts_do_not_intersect():
    assert overlap(R(peer=("host", "a.example.com")), R(peer=("host", "b.example.com"))) is None


def test_same_host_intersects():
    assert overlap(R(peer=("host", "A.example.com")), R(peer=("host", "a.example.com"))) is not None


def test_host_vs_cidr_unresolved():
    ov = overlap(R(peer=("cidr", "10.0.0.0/8")), R(peer=("host", "office.example.com")))
    assert ov["unresolved_host"] is True


def test_icmp_ports_forced_any():
    assert R(protocol="icmp", ports="22").ports == "any"


def test_parse_ports_merges():
    assert parse_ports("22, 20-25, 443") == [(20, 25), (443, 443)]
    with pytest.raises(ValueError):
        parse_ports("70000")


# ---- conflicts and policy ----

def test_renter_allow_vs_owner_deny_conflict_owner_wins():
    owner = [R(id="owner-1", action="deny", ports="22")]
    renter = [R(id="renter-1", party="renter", action="allow", ports="22")]
    cs = find_conflicts(owner, renter)
    assert len(cs) == 1 and cs[0]["resolution"] == "owner_wins"
    assert cs[0]["proposal"] == []  # nothing left to allow
    pol = effective_policy(owner, renter)
    assert not any(r["origin"].startswith("renter") for r in pol["rules"])


def test_narrow_by_ports():
    r = R(id="renter-1", party="renter", action="allow", ports="8000-8010")
    out = narrow(r, R(action="deny", ports="8005"))
    assert [x.ports for x in out] == ["8000-8004,8006-8010"]


def test_narrow_by_cidr():
    r = R(id="renter-1", party="renter", action="allow", peer=("cidr", "10.0.0.0/23"))
    out = narrow(r, R(action="deny", peer=("cidr", "10.0.1.0/24")))
    assert [x.peer.value for x in out] == ["10.0.0.0/24"]


def test_renter_deny_is_never_a_conflict():
    owner = [R(id="owner-1", action="allow", ports="22")]
    renter = [R(id="renter-1", party="renter", action="deny", ports="22")]
    assert find_conflicts(owner, renter) == []
    pol = effective_policy(owner, renter)
    origins = [r["origin"] for r in pol["rules"]]
    assert origins.index("renter") < origins.index("owner")  # restricting more goes first


def test_defaults_last():
    pol = effective_policy([], [])
    assert [r["id"] for r in pol["rules"]] == ["default-in", "default-out"]
    assert "Block inbound" in render_preview(pol)


def test_mock_parse_and_explain_roundtrip(tmp_path):
    c = MockClient(Budget(path=tmp_path / "s.json"))
    owner = parse_rules(c, "owner", "Block SSH from anywhere. Allow https.")
    renter = parse_rules(c, "renter", "Allow ssh from 203.0.113.0/24")
    assert owner[0].action == "deny" and owner[0].ports == "22"
    assert renter[0].peer.value == "203.0.113.0/24"
    cs = explain_conflicts(c, find_conflicts(owner, renter))
    assert len(cs) == 1 and cs[0]["explanation"]


class BadThenGood:
    is_mock = True

    def __init__(self):
        self.n = 0

    def chat(self, task, system, user, max_tokens=900):
        from gpuproof.llm import Reply
        self.n += 1
        text = '{"rules":[{"action":"maybe"}]}' if self.n == 1 else \
            '{"rules":[{"action":"deny","direction":"inbound","protocol":"tcp","ports":"22",' \
            '"peer":{"type":"any","value":"any"}}]}'
        return Reply(text, 0, 0, 0, 0.0)


def test_bad_output_retried_once():
    c = BadThenGood()
    rules = parse_rules(c, "owner", "no ssh")
    assert c.n == 2 and rules[0].ports == "22"


def test_broad_renter_allow_keeps_owner_block_as_exception():
    r = R(id="renter-1", party="renter", action="allow", ports="8888")
    out = narrow(r, R(action="deny", protocol="any", ports="any", peer=("cidr", "10.0.0.0/8")))
    from gpuproof.rules import describe
    assert len(out) == 1 and describe(out[0]).endswith("from anywhere except 10.0.0.0/8")


# ---- renter scope ----
from gpuproof.rules import Scope, check_renter_rule


def test_scope_accepts_inside():
    out = check_renter_rule(R(party="renter", action="allow", ports="8888", peer=("cidr", "203.0.113.0/24")), Scope())
    assert out["result"] == "accepted"


def test_scope_refuses_whole_internet():
    out = check_renter_rule(R(party="renter", action="allow", ports="8888"), Scope())
    assert out["result"] == "refused"


def test_scope_refuses_wide_network():
    out = check_renter_rule(R(party="renter", action="allow", ports="22", peer=("cidr", "10.0.0.0/8")), Scope())
    assert out["result"] == "refused" and "too wide" in out["reasons"][0]


def test_scope_narrows_ports_and_protocol():
    out = check_renter_rule(R(party="renter", action="allow", protocol="any", ports="8000-9500",
                              peer=("cidr", "203.0.113.0/24")), Scope())
    assert out["result"] == "narrowed" and out["rule"].ports == "8000-8999" and out["rule"].protocol == "tcp"


def test_scope_refuses_ports_outside():
    out = check_renter_rule(R(party="renter", action="allow", ports="3389", peer=("cidr", "203.0.113.5/32")), Scope())
    assert out["result"] == "refused"


def test_renter_block_always_ok_and_outbound_locked():
    assert check_renter_rule(R(party="renter", action="deny", ports="any"), Scope())["result"] == "accepted"
    assert check_renter_rule(R(party="renter", action="allow", direction="outbound"), Scope())["result"] == "refused"


def test_scope_refuses_host():
    out = check_renter_rule(R(party="renter", action="allow", peer=("host", "my.example.com")), Scope())
    assert out["result"] == "refused"
