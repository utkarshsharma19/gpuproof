"""Turn an effective policy into a real nftables ruleset, and predict what it should do.

compile_nft(rules)   -> nftables config text (first match wins, same order as the preview)
decide(rules, pkt)   -> "accept" | "drop", a pure-Python model of the same ruleset
make_probes(rules)   -> test connections with the expected result for each

The sandbox in nettest.py applies compile_nft() for real and checks every probe.
Every value written into the config comes from validated fields (enums, parsed ports,
ipaddress networks), and comments use only the rule id, so text cannot inject config.
"""
from __future__ import annotations

import ipaddress
import re

from .rules import parse_ports

PUBLIC_IP = "198.51.100.77"  # documentation range: stands in for "anywhere on the internet"
# "Open to the internet" is judged from several unrelated addresses, so a rule that allows one
# specific network (which may happen to contain one probe address) is not mistaken for "anyone".
INTERNET_PROBES = ("198.51.100.77", "203.0.113.77", "192.0.2.77", "100.100.100.100")
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def _rules(policy_rules: list[dict]) -> list[dict]:
    return [r for r in policy_rules if r.get("origin") != "default"]


def _ports_expr(ports: str) -> str | None:
    if ports == "any":
        return None
    rs = parse_ports(ports)
    items = [str(a) if a == b else f"{a}-{b}" for a, b in rs]
    return items[0] if len(items) == 1 else "{ " + ", ".join(items) + " }"


def _rule_line(r: dict) -> tuple[str | None, str | None]:
    """One nft statement, or (None, reason) when the rule cannot be enforced by IP."""
    parts = []
    peer = r["peer"]
    if peer["type"] == "host":
        return None, f"{r['id']}: host names cannot be enforced in a firewall; rule skipped"
    if peer["type"] == "cidr":
        net = ipaddress.ip_network(peer["value"])
        fam = "ip" if net.version == 4 else "ip6"
        parts.append(f"{fam} {'saddr' if r['direction'] == 'inbound' else 'daddr'} {net}")
    proto, ports = r["protocol"], _ports_expr(r["ports"])
    if proto == "icmp":
        parts.append("meta l4proto { icmp, icmpv6 }")
    elif proto in ("tcp", "udp"):
        parts.append(f"{proto} dport {ports}" if ports else f"meta l4proto {proto}")
    elif ports:
        parts.append(f"meta l4proto {{ tcp, udp }} th dport {ports}")
    parts.append("accept" if r["action"] == "allow" else "drop")
    parts.append(f'comment "{_SAFE.sub("", r["id"])[:40]}"')
    return " ".join(parts), None


def compile_nft(policy_rules: list[dict]) -> dict:
    inbound, outbound, skipped = [], [], []
    for r in _rules(policy_rules):
        line, why = _rule_line(r)
        if line is None:
            skipped.append(why)
            continue
        (inbound if r["direction"] == "inbound" else outbound).append(line)
    ind = "    "
    text = "\n".join([
        "# GPUProof effective network policy. Generated; do not edit by hand.",
        "flush ruleset",
        "table inet gpuproof {",
        "  chain input {",
        f"{ind}type filter hook input priority 0; policy drop;",
        f"{ind}ct state established,related accept",
        f'{ind}iif "lo" accept',
        *[ind + l for l in inbound],
        "  }",
        "  chain output {",
        f"{ind}type filter hook output priority 0; policy accept;",
        f"{ind}ct state established,related accept",
        *[ind + l for l in outbound],
        "  }",
        "}",
        "",
    ])
    return {"text": text, "skipped": skipped, "rule_count": len(inbound) + len(outbound)}


def _match(r: dict, pkt: dict) -> bool:
    if r["direction"] != pkt["direction"]:
        return False
    if r["protocol"] != "any" and r["protocol"] != pkt["proto"]:
        return False
    if pkt["proto"] != "icmp" and r["ports"] != "any":
        if not any(a <= pkt["port"] <= b for a, b in parse_ports(r["ports"])):
            return False
    peer = r["peer"]
    if peer["type"] == "host":
        return False  # not enforceable by IP, so never matches
    if peer["type"] == "cidr":
        ip = ipaddress.ip_address(pkt["ip"])
        net = ipaddress.ip_network(peer["value"])
        if ip.version != net.version or ip not in net:
            return False
    return True


def open_to_internet(policy_rules: list[dict], port: int, proto: str = "tcp") -> bool:
    """True only if every probe address on the internet would be let in on this port."""
    return all(decide(policy_rules, {"direction": "inbound", "proto": proto, "port": port, "ip": ip})[0] == "accept"
               for ip in INTERNET_PROBES)


def decide(policy_rules: list[dict], pkt: dict) -> tuple[str, str]:
    """(verdict, rule id that decided). pkt: direction, proto, port, ip (the remote side)."""
    for r in _rules(policy_rules):
        if _match(r, pkt):
            return ("accept" if r["action"] == "allow" else "drop"), r["id"]
    return ("drop", "default-in") if pkt["direction"] == "inbound" else ("accept", "default-out")


def _usable(ip: ipaddress.IPv4Address) -> bool:
    return not (ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_link_local
                or ip in ipaddress.ip_network("172.16.0.0/12")  # Docker's own default ranges
                or int(ip) & 0xFF in (0, 1, 2, 255))


def _inside(net: ipaddress.IPv4Network) -> ipaddress.IPv4Address | None:
    for off in (10, 5, 3, 0):
        if off < net.num_addresses:
            ip = net.network_address + off
            if _usable(ip):
                return ip
    return None


def _outside(net: ipaddress.IPv4Network) -> ipaddress.IPv4Address | None:
    try:
        ip = net.broadcast_address + 11
    except ipaddress.AddressValueError:
        return None
    return ip if _usable(ip) else None


def make_probes(policy_rules: list[dict], cap: int = 48) -> list[dict]:
    """Test connections that exercise each rule, its port edges and its address edges."""
    seen, out = set(), []

    def add(direction, proto, port, ip, why):
        if ip is None:
            return
        key = (direction, proto, port, str(ip))
        if key in seen or len(out) >= cap:
            return
        seen.add(key)
        pkt = {"direction": direction, "proto": proto, "port": port, "ip": str(ip)}
        verdict, by = decide(policy_rules, pkt)
        out.append({**pkt, "expect": verdict, "decided_by": by, "why": why})

    for r in _rules(policy_rules):
        if r["peer"]["type"] == "host":
            continue
        proto = "tcp" if r["protocol"] == "any" else r["protocol"]
        ports = [None] if proto == "icmp" else []
        if proto != "icmp":
            rs = parse_ports(r["ports"])
            ports = [rs[0][0] or 1]
            if rs != [(0, 65535)]:
                if rs[-1][1] < 65535: ports.append(rs[-1][1] + 1)
                if rs[0][0] > 1: ports.append(rs[0][0] - 1)
            ports = [p if p != 0 else 1 for p in ports]
        ips = [ipaddress.ip_address(PUBLIC_IP)]
        if r["peer"]["type"] == "cidr":
            net = ipaddress.ip_network(r["peer"]["value"])
            if net.version != 4:
                continue  # sandbox tests IPv4 only
            ips = [_inside(net), _outside(net)]
        for i, ip in enumerate(ips):
            for j, port in enumerate(ports):
                add(r["direction"], proto, port, ip,
                    f"{r['id']}: {'inside' if i == 0 else 'outside'} address, {'rule port' if j == 0 else 'edge port'}")
    add("inbound", "tcp", 9999, ipaddress.ip_address(PUBLIC_IP), "default: unknown inbound port is blocked")
    add("outbound", "tcp", 443, ipaddress.ip_address(PUBLIC_IP), "default: outbound web traffic")
    return out
