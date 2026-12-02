from gpuproof.readiness import run_checks, verdict
from gpuproof.rules import Peer, Rule, effective_policy

G = lambda i, **k: {"id": i, "owner": "o1", "verdict": "healthy", "score": 90, "level": 2, "synthetic": False,
                    "fabric": "fab1", "node": "n1", "max_temp": 70, **k}


def R(id, action, direction="inbound", protocol="tcp", ports="any", peer=("any", "any"), party="owner"):
    return Rule(id=id, party=party, action=action, direction=direction, protocol=protocol, ports=ports, peer=Peer(type=peer[0], value=peer[1]))


def st(checks, name):
    return next(c["status"] for c in checks if c["check"] == name)


def test_clean_setup_is_ready():
    owner = [R("o1", "deny", ports="3389"), R("o2", "deny", direction="outbound", protocol="any", peer=("cidr", "169.254.169.254/32"))]
    renter = [R("r1", "allow", ports="22,8888", peer=("cidr", "203.0.113.0/24"), party="renter")]
    pol = effective_policy(owner, renter)["rules"]
    f = {"gpus": [G("a"), G("b")], "policy_rules": pol, "renter_rules": [r.model_dump() for r in renter],
         "scope": {"require_specific_source": True, "min_prefix": 16},
         "rental": {"sla": {"status": "active"}, "owner_rules": 2, "network_test": {"mode": "docker", "ok": True, "passed": 9, "total": 9}}}
    c = run_checks(f)
    assert verdict(c) == "ready", [x for x in c if x["status"] != "pass"]


def test_security_problems_found():
    renter = [R("r1", "allow", ports="22", party="renter")]                 # SSH from anywhere
    pol = effective_policy([], renter)["rules"]
    c = run_checks({"gpus": [G("a")], "policy_rules": pol, "renter_rules": [r.model_dump() for r in renter],
                    "scope": {"require_specific_source": False, "min_prefix": 8}})
    assert st(c, "nothing sensitive open to the internet") == "fail"
    assert st(c, "cloud metadata blocked") == "warn"
    assert st(c, "renter limits are tight") == "warn"


def test_owner_blocks_promised_access():
    owner = [R("o1", "deny", protocol="any", peer=("cidr", "203.0.0.0/8"))]
    renter = [R("r1", "allow", ports="22,8888", peer=("cidr", "203.0.113.0/24"), party="renter")]
    pol = effective_policy(owner, renter)["rules"]
    c = run_checks({"gpus": [G("a")], "policy_rules": pol, "renter_rules": [r.model_dump() for r in renter]})
    assert st(c, "renter can reach the machine") == "fail"


def test_health_trust_placement_pool_and_sla_vs_network():
    gs = [G("a", verdict="failing"), G("b", synthetic=True, level=None, fabric="fab2", node="n2"), G("c", level=1, owner="o2", node="n3")]
    c = run_checks({"intent": "buy", "gpus": gs, "need_fabric": True,
                    "cluster": {"fabric_ratio": 0.62, "node_rows": []}, "sla_terms": {"min_fabric_bandwidth_pct": 0, "response_hours": 96},
                    "sla_max_temp": 65})
    names = {x["check"]: x["status"] for x in c}
    assert names["no failing GPUs"] == "fail" and names["single owner or a pool"] == "fail"
    assert names["one shared fabric for training"] == "fail" and names["fabric bandwidth"] == "fail"
    assert names["telemetry verified (level 2+)"] == "fail" and names["SLA covers network bandwidth"] == "warn"
    assert names["telemetry fits the SLA"] == "warn" and names["owner response time"] == "warn"
    assert verdict(c) == "not_ready"


def test_rental_network_test_states():
    base = {"gpus": [G("a")], "rental": {"sla": {"status": "draft"}, "owner_rules": 0, "policy_hash": "new",
                                         "network_test": {"mode": "docker", "ok": True, "passed": 5, "total": 5, "policy_hash": "old"}}}
    c = run_checks(base)
    assert st(c, "SLA signed by both sides") == "fail" and st(c, "rules proven in sandbox") == "warn"
    assert st(c, "owner security rules set") == "warn"


def test_office_range_containing_a_probe_is_not_open_to_internet():
    from gpuproof.netpolicy import open_to_internet
    office = [{"id": "r1", "party": "renter", "action": "allow", "direction": "inbound", "protocol": "tcp",
               "ports": "8888", "peer": {"type": "cidr", "value": "198.51.100.0/24"}, "source_text": "office"}]
    world = [dict(office[0], peer={"type": "any", "value": "any"})]
    assert not open_to_internet(office, 8888)
    assert open_to_internet(world, 8888)
