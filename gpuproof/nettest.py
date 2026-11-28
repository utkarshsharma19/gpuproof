"""Apply a policy to a throwaway Docker sandbox and test it with real connections.

Layout, all created fresh and removed afterwards:
  - one Docker bridge network per source /24 the probes need (e.g. 203.0.113.0/24)
  - "host" container: the GPU server. Joins every network, runs listeners, gets the nftables rules.
  - one client container per remote IP: sends the probes (inbound) and listens (for outbound probes).

Before the firewall goes on, every probe is run once with no rules to prove the sandbox can
reach everything; a probe that fails then is reported as "sandbox error", never as a pass.
Nothing here touches the machine's own network or firewall.
"""
from __future__ import annotations

import ipaddress
import json
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .netpolicy import compile_nft, decide, make_probes

IMAGE = "gpuproof-nettest:1"
CTX = Path(__file__).resolve().parent.parent / "nettest"
_LOCK = threading.Lock()


class SandboxError(RuntimeError):
    pass


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0


def _d(*args, check=True, timeout=120, inp=None) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, input=inp)
    if check and r.returncode != 0:
        raise SandboxError(f"docker {' '.join(args[:3])}: {r.stderr.strip()[:300]}")
    return r.stdout


def ensure_image():
    if not _d("images", "-q", IMAGE).strip():
        _d("build", "-t", IMAGE, str(CTX), timeout=600)


def _run_probes(container: str, probes: list[dict]) -> list[dict]:
    if not probes:
        return []
    out = _d("exec", container, "python", "/nt/probe.py", "probe", json.dumps(probes), timeout=30 + 3 * len(probes))
    return json.loads(out)


def run_sandbox(policy_rules: list[dict]) -> dict:
    """Blocking: about 20-60 s. One run at a time."""
    if not _LOCK.acquire(blocking=False):
        raise SandboxError("Another network test is running. Try again in a minute.")
    run = "gpuproof-nt-" + secrets.token_hex(3)
    nets, containers = [], []
    t0 = time.time()
    try:
        ensure_image()
        nft = compile_nft(policy_rules)
        probes = make_probes(policy_rules)
        remote_ips = sorted({p["ip"] for p in probes}, key=lambda s: tuple(map(int, s.split("."))))
        subnets = sorted({str(ipaddress.ip_network(ip + "/24", strict=False)) for ip in remote_ips})
        host_ip = {}
        for i, sn in enumerate(subnets):
            name = f"{run}-n{i}"
            _d("network", "create", "--driver", "bridge", "--internal", "--subnet", sn, name)
            nets.append(name)
            host_ip[sn] = str(ipaddress.ip_network(sn).network_address + 2)
        inbound = [p for p in probes if p["direction"] == "inbound"]
        outbound = [p for p in probes if p["direction"] == "outbound"]
        listen_host = {"tcp": sorted({p["port"] for p in inbound if p["proto"] == "tcp"}),
                       "udp": sorted({p["port"] for p in inbound if p["proto"] == "udp"})}
        listen_client = {"tcp": sorted({p["port"] for p in outbound if p["proto"] == "tcp"}),
                         "udp": sorted({p["port"] for p in outbound if p["proto"] == "udp"})}
        host = f"{run}-host"
        _d("create", "--name", host, "--cap-add", "NET_ADMIN", "--network", nets[0], "--ip", host_ip[subnets[0]],
           IMAGE, "python", "/nt/probe.py", "listen", json.dumps(listen_host))
        containers.append(host)
        for i, sn in enumerate(subnets[1:], 1):
            _d("network", "connect", "--ip", host_ip[sn], nets[i], host)
        _d("start", host)
        clients = {}
        for ip in remote_ips:
            sn = str(ipaddress.ip_network(ip + "/24", strict=False))
            name = f"{run}-c{len(clients)}"
            _d("run", "-d", "--name", name, "--network", nets[subnets.index(sn)], "--ip", ip,
               IMAGE, "python", "/nt/probe.py", "listen", json.dumps(listen_client))
            containers.append(name)
            clients[ip] = (name, host_ip[sn])
        time.sleep(1.0)

        def run_all():
            res = {}
            for ip, (name, hip) in clients.items():
                mine = [p for p in inbound if p["ip"] == ip]
                for p, r in zip(mine, _run_probes(name, [{"proto": p["proto"], "port": p["port"], "host": hip} for p in mine])):
                    res[id(p)] = r["reached"]
            outs = _run_probes(host, [{"proto": p["proto"], "port": p["port"], "host": p["ip"]} for p in outbound])
            for p, r in zip(outbound, outs):
                res[id(p)] = r["reached"]
            return res

        baseline = run_all()                      # no firewall yet: everything must be reachable
        _d("exec", "-i", host, "nft", "-f", "-", inp=nft["text"])
        applied = _d("exec", host, "nft", "list", "ruleset")
        after = run_all()
        rows = []
        for p in probes:
            got = "accept" if after[id(p)] else "drop"
            status = "sandbox_error" if not baseline[id(p)] else ("pass" if got == p["expect"] else "fail")
            rows.append({**p, "got": got, "status": status})
        passed = sum(r["status"] == "pass" for r in rows)
        return {"mode": "docker", "ok": all(r["status"] == "pass" for r in rows), "passed": passed,
                "total": len(rows), "probes": rows, "nftables": nft["text"], "skipped": nft["skipped"],
                "applied_ruleset_lines": len(applied.splitlines()), "seconds": round(time.time() - t0, 1)}
    finally:
        for c in containers:
            _d("rm", "-f", c, check=False)
        for n in nets:
            _d("network", "rm", n, check=False)
        _LOCK.release()


def simulate(policy_rules: list[dict]) -> dict:
    """No Docker: report what the ruleset is predicted to do, clearly labeled as not tested."""
    nft = compile_nft(policy_rules)
    probes = make_probes(policy_rules)
    return {"mode": "simulated", "ok": None, "passed": 0, "total": len(probes),
            "probes": [{**p, "got": None, "status": "not_run"} for p in probes],
            "nftables": nft["text"], "skipped": nft["skipped"],
            "note": "Docker is not running, so these are predictions only. Nothing was tested."}


def test_policy(policy_rules: list[dict]) -> dict:
    return run_sandbox(policy_rules) if docker_available() else simulate(policy_rules)


__all__ = ["SandboxError", "compile_nft", "decide", "docker_available", "run_sandbox", "simulate", "test_policy"]
