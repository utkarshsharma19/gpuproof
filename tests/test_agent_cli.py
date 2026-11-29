"""Run the real agent CLI end to end with a fake nvidia-smi on PATH."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from gpuproof.ingest import parse_any
from gpuproof.verify import ZERO, consistency_checks, verify_chain

AGENT = Path(__file__).resolve().parent.parent / "gpuproof" / "agentkit.py"

FAKE = """#!/usr/bin/env python3
import sys, time, datetime, random
fmt = [a for a in sys.argv if a.startswith("--format=")][0]
q = [a for a in sys.argv if a.startswith("--query-gpu=")][0][12:]
if "clocks_event_reasons" in q:
    sys.exit(2)  # pretend to be an older driver that only knows clocks_throttle_reasons
if "," not in q:
    print("1"); sys.exit(0)
n = int(time.time() * 10) % 1000
row = f"{datetime.datetime.now().strftime('%Y/%m/%d %H:%M:%S.%f')[:-3]}, Tesla T4, GPU-abc, {55 + random.randint(0, 9)}, {30 + random.random() * 30:.2f} W, 70.00 W, {random.randint(10, 95)} %, Not Active, Not Active, Not Active, {n // 100}, 0, 16"
if "noheader" not in fmt:
    print("timestamp, name, uuid, temperature.gpu, power.draw [W], power.limit [W], utilization.gpu [%], clocks_throttle_reasons.hw_thermal_slowdown, clocks_throttle_reasons.sw_thermal_slowdown, clocks_throttle_reasons.sw_power_cap, ecc.errors.corrected.volatile.total, ecc.errors.uncorrected.volatile.total, pcie.link.width.current")
print(row)
"""


def run(args, env, cwd):
    return subprocess.run([sys.executable, str(AGENT), *args], env=env, cwd=cwd, capture_output=True, text=True, timeout=60)


def test_agent_keygen_collect_verify(tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    fake = bindir / "nvidia-smi"; fake.write_text(FAKE); fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GPUPROOF_AGENT_DIR": str(tmp_path / "state")}
    out = run(["keygen"], env, tmp_path)
    assert out.returncode == 0, out.stderr
    pub = next(l.split()[-1] for l in out.stdout.splitlines() if l.startswith("Public key"))
    key = json.loads((tmp_path / "state" / "agent_key.json").read_text())
    assert oct((tmp_path / "state" / "agent_key.json").stat().st_mode)[-3:] == "600"

    out = run(["collect", "--minutes", "0.1", "--interval", "0.5", "--batch-minutes", "0.025"], env, tmp_path)
    assert out.returncode == 0, out.stderr
    lines = (tmp_path / "gpuproof_batches.jsonl").read_text().splitlines()
    assert len(lines) >= 2
    r = verify_chain(lines, pub, expect_seq=0, expect_prev=ZERO)
    assert r["ok"] and r["live"], r["batches"]
    results = [parse_any(json.loads(l)["payload"]) for l in lines]
    checks = consistency_checks(results, "Tesla T4", [json.loads(l) for l in lines])
    assert not [c for c in checks if c["status"] == "fail"], checks

    # a second run continues the same chain
    run(["collect", "--minutes", "0.03", "--interval", "0.5", "--batch-minutes", "0.025"], env, tmp_path)
    more = (tmp_path / "gpuproof_batches.jsonl").read_text().splitlines()[len(lines):]
    assert more and verify_chain(more, pub, expect_seq=r["last_seq"], expect_prev=r["last_hash"])["ok"]
    assert key["agent_id"].startswith("agt-")


def test_rented_platform_detection(monkeypatch, tmp_path):
    """Cloud and notebook machines are recognised; a plain VM is not flagged."""
    from gpuproof import agentkit as ak
    for var, _ in ak.CLOUD_ENV:
        monkeypatch.delenv(var, raising=False)
    files = {}
    monkeypatch.setattr(ak, "_read", lambda p: files.get(p.rsplit("/", 1)[-1], ""))
    monkeypatch.setattr(ak.Path, "exists", lambda self: False)
    assert ak.rented_platform() is None
    files.update(sys_vendor="QEMU", product_name="Standard PC (Q35 + ICH9, 2009)")      # an owner's own VM
    assert ak.rented_platform() is None
    files.update(sys_vendor="Amazon EC2", product_name="p4d.24xlarge")
    assert ak.rented_platform() == "AWS"
    files.update(sys_vendor="Microsoft Corporation", product_name="Virtual Machine")
    assert ak.rented_platform() == "Microsoft Azure"
    files.update(sys_vendor="Google", product_name="Google Compute Engine")
    assert ak.rented_platform() == "Google Cloud"
    files.clear()
    monkeypatch.setenv("RUNPOD_POD_ID", "abc123")
    assert ak.rented_platform() == "RunPod"


def test_host_signals_tunnel_and_nics(monkeypatch, tmp_path):
    from gpuproof import agentkit as ak
    files = {"/proc/net/route": "Iface\tDestination\tGateway\nwg0\t00000000\t0100000A\neth0\t0000A8C0\t00000000\n"}
    monkeypatch.setattr(ak, "_read", lambda p: files.get(p, ""))
    monkeypatch.setattr(ak, "metadata_service", lambda timeout=0.6: None)
    sig = ak.host_signals()
    assert sig["default_route_if"] == "wg0" and sig["default_route_tunnel"] is True and sig["metadata_service"] is None
