"""Test a network policy on REAL machines over a real network: two Ubuntu VMs (Multipass).

  gp-host    the rented GPU server: gets the real nftables firewall (Linux kernel netfilter)
  gp-client  the renter's side: sends real TCP/UDP/ICMP from each source address the rules name
  this Mac   a third, outside vantage point (macOS network stack)

Source addresses (e.g. 203.0.113.10) are added to gp-client's network card and routed from gp-host,
so packets really arrive from those addresses. Safety: SSH from this Mac to gp-host is always allowed
(so Multipass keeps control), and a 3-minute timer on gp-host deletes the firewall if anything crashes.
Everything is removed afterwards.

    python -m gpuproof.nettest_vm            # demo policy
"""
from __future__ import annotations

import json
import socket
import subprocess
import time
from pathlib import Path

from .netpolicy import compile_nft, make_probes

HOST, CLIENT = "gp-host", "gp-client"
PROBE = Path(__file__).resolve().parent.parent / "nettest" / "probe.py"


class VmError(RuntimeError):
    pass


def mp(*args, timeout=180, check=True, inp=None) -> str:
    r = subprocess.run(["multipass", *args], capture_output=True, text=True, timeout=timeout, input=inp)
    if check and r.returncode != 0:
        raise VmError(f"multipass {' '.join(args[:4])}: {r.stderr.strip()[:300]}")
    return r.stdout


def sh(vm: str, cmd: str, timeout=120, check=True, inp=None) -> str:
    return mp("exec", vm, "--", "sudo", "bash", "-c", cmd, timeout=timeout, check=check, inp=inp)


def vms_ready() -> bool:
    try:
        info = json.loads(mp("info", HOST, CLIENT, "--format", "json", timeout=30))["info"]
        return all(info[v]["state"] == "Running" for v in (HOST, CLIENT))
    except Exception:
        return False


def ip_of(vm: str) -> str:
    return json.loads(mp("info", vm, "--format", "json", timeout=30))["info"][vm]["ipv4"][0]


def iface(vm: str, toward: str) -> str:
    return json.loads(sh(vm, f"ip -j route get {toward}"))[0]["dev"]


def setup():
    for vm in (HOST, CLIENT):
        mp("transfer", str(PROBE), f"{vm}:/home/ubuntu/probe.py", timeout=60)
    sh(HOST, "command -v nft >/dev/null || (apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nftables)", timeout=600)


def run(policy_rules: list[dict]) -> dict:
    t0 = time.time()
    setup()
    h_ip, c_ip = ip_of(HOST), ip_of(CLIENT)
    mac_ip = json.loads(sh(HOST, "ip -j route show default"))[0]["gateway"]
    h_if, c_if = iface(HOST, c_ip), iface(CLIENT, h_ip)
    nft = compile_nft(policy_rules)
    probes = [p for p in make_probes(policy_rules) if p["ip"] not in (h_ip, c_ip, mac_ip)]
    srcs = sorted({p["ip"] for p in probes})
    inbound = [p for p in probes if p["direction"] == "inbound"]
    outbound = [p for p in probes if p["direction"] == "outbound"]
    # outside vantage: this Mac connects to ports the policy never opens to it
    mac_probes = [{"direction": "inbound", "proto": "tcp", "port": port, "ip": mac_ip, "expect": "drop",
                   "decided_by": "default-in", "why": "real macOS host, not in any allowed network"} for port in (8000, 9999)]
    listen_h = {"tcp": sorted({p["port"] for p in inbound if p["proto"] == "tcp"} | {8000, 9999}),
                "udp": sorted({p["port"] for p in inbound if p["proto"] == "udp"})}
    listen_c = {"tcp": sorted({p["port"] for p in outbound if p["proto"] == "tcp"}),
                "udp": sorted({p["port"] for p in outbound if p["proto"] == "udp"})}
    mgmt = f'    ip saddr {mac_ip} tcp dport 22 accept comment "harness-ssh"'
    rules_text = nft["text"].replace('    iif "lo" accept', '    iif "lo" accept\n' + mgmt)
    try:
        for ip in srcs:  # make the client really own each source address; route it from the host
            sh(CLIENT, f"ip addr add {ip}/32 dev {c_if} 2>/dev/null || true")
            sh(HOST, f"ip route replace {ip}/32 via {c_ip} dev {h_if}")
        sh(HOST, "pkill -f probe.py || true", check=False)
        sh(CLIENT, "pkill -f probe.py || true", check=False)
        sh(HOST, f"nohup python3 /home/ubuntu/probe.py listen '{json.dumps(listen_h)}' >/tmp/l.log 2>&1 &")
        sh(CLIENT, f"nohup python3 /home/ubuntu/probe.py listen '{json.dumps(listen_c)}' >/tmp/l.log 2>&1 &")
        time.sleep(1.5)

        def run_all():
            res = {}
            q = [{"proto": p["proto"], "port": p["port"], "host": h_ip, "src": p["ip"]} for p in inbound]
            if q:
                for p, r in zip(inbound, json.loads(sh(CLIENT, f"python3 /home/ubuntu/probe.py probe '{json.dumps(q)}'", timeout=120))):
                    res[id(p)] = r["reached"]
            q = [{"proto": p["proto"], "port": p["port"], "host": p["ip"]} for p in outbound]
            if q:
                for p, r in zip(outbound, json.loads(sh(HOST, f"python3 /home/ubuntu/probe.py probe '{json.dumps(q)}'", timeout=120))):
                    res[id(p)] = r["reached"]
            for p in mac_probes:
                try:
                    with socket.create_connection((h_ip, p["port"]), timeout=1.5) as s:
                        res[id(p)] = s.recv(8).startswith(b"ok")
                except OSError:
                    res[id(p)] = False
            return res

        baseline = run_all()
        # dead man's switch, then the real firewall
        sh(HOST, "systemctl stop gpuproof-rollback.timer 2>/dev/null; systemd-run --quiet --on-active=180 --unit gpuproof-rollback nft delete table inet gpuproof || true")
        sh(HOST, "nft -f -", inp=rules_text)
        applied = sh(HOST, "nft list table inet gpuproof")
        after = run_all()
        still_reachable = mp("exec", HOST, "--", "true", timeout=30, check=False) is not None
        rows = []
        for p in probes + mac_probes:
            got = "accept" if after[id(p)] else "drop"
            status = "sandbox_error" if not baseline[id(p)] else ("pass" if got == p["expect"] else "fail")
            rows.append({**p, "got": got, "status": status, "vantage": "mac" if p in mac_probes else
                         ("gp-client" if p["direction"] == "inbound" else "gp-host")})
        passed = sum(r["status"] == "pass" for r in rows)
        return {"mode": "vm", "ok": all(r["status"] == "pass" for r in rows), "passed": passed, "total": len(rows),
                "probes": rows, "nftables": rules_text, "skipped": nft["skipped"], "seconds": round(time.time() - t0, 1),
                "machines": {"host": h_ip, "client": c_ip, "mac": mac_ip}, "applied_lines": len(applied.splitlines()),
                "host_still_managed": still_reachable}
    finally:
        sh(HOST, "nft delete table inet gpuproof 2>/dev/null; systemctl stop gpuproof-rollback.timer 2>/dev/null; pkill -f probe.py; true", check=False)
        sh(CLIENT, "pkill -f probe.py; true", check=False)
        for ip in srcs:
            sh(CLIENT, f"ip addr del {ip}/32 dev {c_if} 2>/dev/null; true", check=False)
            sh(HOST, f"ip route del {ip}/32 2>/dev/null; true", check=False)


def demo_policy() -> list[dict]:
    from .rules import Peer, Rule, effective_policy
    R = lambda id, action, direction="inbound", protocol="tcp", ports="any", peer=("any", "any"), party="owner": Rule(
        id=id, party=party, action=action, direction=direction, protocol=protocol, ports=ports, peer=Peer(type=peer[0], value=peer[1]))
    owner = [R("owner-1", "deny", ports="3389"), R("owner-2", "deny", protocol="any", peer=("cidr", "10.0.0.0/8")),
             R("owner-3", "deny", direction="outbound", ports="25"),
             R("owner-4", "deny", direction="outbound", protocol="any", peer=("cidr", "169.254.169.254/32"))]
    renter = [R("renter-1", "allow", ports="22", peer=("cidr", "203.0.113.0/24"), party="renter"),
              R("renter-2", "allow", ports="8000-8010", peer=("cidr", "203.0.113.0/24"), party="renter"),
              R("renter-3", "allow", protocol="udp", ports="5353", peer=("cidr", "198.51.100.0/24"), party="renter")]
    return effective_policy(owner, renter)["rules"]


if __name__ == "__main__":
    r = run(demo_policy())
    print(f"{r['mode']}: {r['passed']}/{r['total']} passed in {r['seconds']}s  machines={r['machines']}  host still managed={r['host_still_managed']}")
    for p in r["probes"]:
        print(f"{p['status']:13} {p['vantage']:9} {p['direction']:8} {p['proto']} {str(p['port']):5} {p['ip']:15} expect={p['expect']:6} got={p['got']:6} by {p['decided_by']}")
