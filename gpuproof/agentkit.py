#!/usr/bin/env python3
"""GPUProof agent: signed, hash-chained GPU telemetry and challenge tests.

Standalone single file. Needs Python 3.9+ and `cryptography` (pre-installed on Colab;
otherwise `pip install cryptography`). The challenge also needs numpy, and torch for GPU.

    python gpuproof_agent.py keygen                      # once per machine; paste the public key into GPUProof
    python gpuproof_agent.py collect --minutes 60        # signed batches -> gpuproof_batches.jsonl
    python gpuproof_agent.py challenge challenge.json    # run a GPUProof challenge -> challenge_result.json

Read-only on the machine: it runs nvidia-smi (or reads a DCGM / sFlow-RT endpoint) and runs a
matrix multiply for challenges. It never changes settings.

What signing proves: each batch was produced by the holder of this machine's key, in order, and
was not edited, dropped or replayed afterwards. It cannot stop a machine owner with root from
feeding fake numbers to the agent; that is what consistency checks and challenges are for.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = 1
ZERO = "0" * 64
NVSMI_WANT = ["timestamp", "name", "uuid", "temperature.gpu", "power.draw", "power.limit", "utilization.gpu",
              # newer drivers call these clocks_event_reasons; older ones clocks_throttle_reasons
              ("clocks_event_reasons.hw_thermal_slowdown", "clocks_throttle_reasons.hw_thermal_slowdown"),
              ("clocks_event_reasons.sw_thermal_slowdown", "clocks_throttle_reasons.sw_thermal_slowdown"),
              ("clocks_event_reasons.sw_power_cap", "clocks_throttle_reasons.sw_power_cap"),
              "ecc.errors.corrected.volatile.total", "ecc.errors.uncorrected.volatile.total",
              "pcie.link.width.current"]


def supported_fields() -> str:
    """Ask the driver which fields it knows. One unknown field makes nvidia-smi fail entirely."""
    def ok(f):
        return subprocess.run(["nvidia-smi", f"--query-gpu={f}", "--format=csv,noheader"],
                              capture_output=True, text=True, timeout=20).returncode == 0
    keep = []
    for f in NVSMI_WANT:
        for name in (f if isinstance(f, tuple) else (f,)):
            if ok(name):
                keep.append(name)
                break
    if "timestamp" not in keep or "temperature.gpu" not in keep:
        raise RuntimeError("nvidia-smi does not report timestamp/temperature on this machine")
    return ",".join(keep)


# ---------------- signing primitives (shared with the server) ----------------

def canonical(obj: dict) -> bytes:
    """Bytes that get signed: every field except `sig`, sorted keys, no spaces."""
    return json.dumps({k: v for k, v in obj.items() if k != "sig"}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False).encode()


def entry_hash(obj: dict) -> str:
    """Hash of a full signed entry (including its signature); the next batch points to it."""
    return hashlib.sha256(canonical(obj) + obj.get("sig", "").encode()).hexdigest()


def agent_id_for(public_key_b64: str) -> str:
    return "agt-" + hashlib.sha256(base64.b64decode(public_key_b64)).hexdigest()[:16]


def _ed():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    return Ed25519PrivateKey, Ed25519PublicKey


def new_keypair() -> tuple[str, str]:
    """(private_b64, public_b64), raw 32-byte Ed25519 keys."""
    from cryptography.hazmat.primitives import serialization as s
    Priv, _ = _ed()
    k = Priv.generate()
    priv = k.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())
    pub = k.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)
    return base64.b64encode(priv).decode(), base64.b64encode(pub).decode()


def sign(obj: dict, private_b64: str) -> dict:
    Priv, _ = _ed()
    k = Priv.from_private_bytes(base64.b64decode(private_b64))
    return {**obj, "sig": base64.b64encode(k.sign(canonical(obj))).decode()}


def verify_sig(obj: dict, public_b64: str) -> bool:
    from cryptography.exceptions import InvalidSignature
    _, Pub = _ed()
    try:
        Pub.from_public_bytes(base64.b64decode(public_b64)).verify(base64.b64decode(obj.get("sig", "")), canonical(obj))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def local_utc_offset() -> int:
    """Seconds the machine's local clock is ahead of UTC (nvidia-smi timestamps are local time)."""
    return int(datetime.now().astimezone().utcoffset().total_seconds())


def make_batch(*, private_b64: str, public_b64: str, seq: int, prev: str, source: str, payload: str,
               live: bool, created: str | None = None, utc_offset: int | None = None) -> dict:
    body = {"v": VERSION, "agent_id": agent_id_for(public_b64), "seq": seq, "prev": prev,
            "created": created or datetime.now(timezone.utc).isoformat(), "source": source,
            "live": live, "payload": payload, "utc_offset": local_utc_offset() if utc_offset is None else utc_offset,
            "payload_sha256": hashlib.sha256(payload.encode()).hexdigest()}
    return sign(body, private_b64)


# ---------------- challenge (deterministic workload) ----------------

def challenge_matrices(nonce: str, n: int):
    """Small-integer matrices so float32 matmul is exact on any GPU or CPU (|sum| < 2^24)."""
    import numpy as np
    seed = int(hashlib.sha256(nonce.encode()).hexdigest()[:8], 16)
    rs = np.random.RandomState(seed)
    a = rs.randint(-3, 4, size=(n, n)).astype(np.float32)
    b = rs.randint(-3, 4, size=(n, n)).astype(np.float32)
    return a, b


def result_digest(c) -> str:
    import numpy as np
    return hashlib.sha256(np.asarray(c).astype(np.int32).tobytes()).hexdigest()


def run_challenge(ch: dict, reps: int = 10) -> dict:
    n = int(ch["n"])
    a, b = challenge_matrices(ch["nonce"], n)
    try:
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("no CUDA")
        torch.backends.cuda.matmul.allow_tf32 = False  # keep FP32 so the result is exact
        ta, tb = torch.from_numpy(a).cuda(), torch.from_numpy(b).cuda()
        c = ta @ tb
        torch.cuda.synchronize()
        t0 = time.perf_counter()
        for _ in range(reps):
            c = ta @ tb
        torch.cuda.synchronize()
        ms = (time.perf_counter() - t0) * 1000 / reps
        props = torch.cuda.get_device_properties(0)
        device = {"backend": "cuda", "name": props.name, "memory_gb": round(props.total_memory / 2**30, 1)}
        c = c.cpu().numpy()
    except Exception as e:  # CPU fallback: still a valid answer, but it will not pass the GPU check
        t0 = time.perf_counter()
        c = a @ b
        ms = (time.perf_counter() - t0) * 1000
        device = {"backend": "numpy-cpu", "name": "CPU", "memory_gb": None, "note": str(e)[:120]}
    flops = 2 * n ** 3
    return {"digest": result_digest(c), "ms_per_matmul": round(ms, 3),
            "tflops": round(flops / (ms / 1000) / 1e12, 2), "device": device}


# ---------------- hardware attestation (level 4) ----------------
# Must run INSIDE a confidential VM (AMD SEV-SNP or Intel TDX) with the GPU in NVIDIA CC mode.

ATTEST_DOMAIN = b"gpuproof-attest-v1"
TSM_ROOT = os.environ.get("GPUPROOF_TSM_ROOT", "/sys/kernel/config/tsm/report")
SNP_CERT_GUIDS = {"63da758d-e664-4564-adc5-f4b93be8accd": "VCEK", "a8074bc2-a25a-483e-aae6-39c045a0b8a1": "VLEK"}


def attest_binding(nonce: bytes, public_b64: str, gpu) -> bytes:
    gpu_digest = hashlib.sha256(json.dumps(gpu or {}, sort_keys=True, separators=(",", ":")).encode()).digest()
    return hashlib.sha512(ATTEST_DOMAIN + nonce + base64.b64decode(public_b64) + gpu_digest).digest()


def collect_gpu_evidence(nonce_hex: str):
    """GPU evidence via NVIDIA's local verifier package (pip install nv-local-gpu-verifier). None if not CC mode."""
    try:
        from verifier import cc_admin  # NVIDIA nvtrust
    except ImportError:
        return None
    items = cc_admin.collect_gpu_evidence_remote(nonce_hex)
    ev = [{"evidence": i["evidence"], "certificate": i["certificate"]} for i in items]
    arch = items[0].get("arch", "HOPPER") if items else "HOPPER"
    return {"arch": arch, "evidence_list": ev} if ev else None


def snp_endorsement_from_auxblob(aux: bytes):
    """Pull the VCEK/VLEK certificate out of the SNP extended-report certificate table (GHCB spec)."""
    import uuid
    off = 0
    while off + 24 <= len(aux):
        guid = str(uuid.UUID(bytes_le=aux[off:off + 16]))
        start, length = struct.unpack_from("<II", aux, off + 16)
        if guid == "00000000-0000-0000-0000-000000000000":
            break
        if guid in SNP_CERT_GUIDS and start + length <= len(aux):
            return aux[start:start + length]
        off += 24
    return None


def cpu_report(report_data: bytes, root: str = TSM_ROOT) -> dict:
    """Ask the CPU for a signed report through Linux configfs-tsm (kernel 6.7+, SNP and TDX)."""
    d = Path(root) / f"gpuproof-{os.getpid()}-{int(time.time() * 1000)}"
    d.mkdir()
    try:
        (d / "inblob").write_bytes(report_data)
        provider = (d / "provider").read_text().strip()
        out = (d / "outblob").read_bytes()
        aux = (d / "auxblob").read_bytes() if (d / "auxblob").exists() else b""
    finally:
        try:
            d.rmdir()
        except OSError:
            pass
    res = {"provider": provider, "report": base64.b64encode(out).decode()}
    if provider == "sev_guest" and aux:
        cert = snp_endorsement_from_auxblob(aux)
        if cert:
            res["endorsement"] = base64.b64encode(cert).decode()
    return res


def build_attestation(challenge: dict, key: dict, *, gpu=None, cpu_fn=cpu_report) -> dict:
    nonce_hex = challenge["nonce"]
    if gpu is None:
        gpu = collect_gpu_evidence(nonce_hex)
    rd = attest_binding(bytes.fromhex(nonce_hex), key["public"], gpu)
    cpu = cpu_fn(rd)
    body = {"v": VERSION, "type": "gpuproof-attestation", "agent_id": key["agent_id"], "agent_public_key": key["public"],
            "nonce": nonce_hex, "gpu": gpu, "cpu": cpu, "created": datetime.now(timezone.utc).isoformat()}
    return sign(body, key["private"])


# ---------------- sources ----------------

def sample_nvidia_smi(header: bool, fields: str) -> str:
    fmt = "csv" if header else "csv,noheader"
    out = subprocess.run(["nvidia-smi", f"--query-gpu={fields}", f"--format={fmt}"],
                         capture_output=True, text=True, timeout=20)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "nvidia-smi failed")
    return out.stdout


def sample_http(url: str, sflow_rt: bool) -> str:
    import urllib.request
    with urllib.request.urlopen(url, timeout=10) as r:  # read-only GET
        body = r.read().decode()
    now = datetime.now(timezone.utc).isoformat()
    if sflow_rt:
        return json.dumps({"time": now, "metrics": json.loads(body)}) + "\n"
    return f"# TIME {now}\n{body}\n"


# ---------------- CLI ----------------

def _state_dir(p: str | None) -> Path:
    d = Path(p or os.environ.get("GPUPROOF_AGENT_DIR", Path.home() / ".gpuproof"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_key(d: Path) -> dict:
    f = d / "agent_key.json"
    if not f.exists():
        sys.exit("No key yet. Run: python gpuproof_agent.py keygen")
    return json.loads(f.read_text())


def cmd_keygen(a):
    d = _state_dir(a.dir)
    f = d / "agent_key.json"
    if f.exists() and not a.force:
        k = json.loads(f.read_text())
    else:
        priv, pub = new_keypair()
        k = {"private": priv, "public": pub, "agent_id": agent_id_for(pub), "seq": 0, "last": ZERO}
        f.write_text(json.dumps(k))
        os.chmod(f, 0o600)
    print("Agent ID:   ", k["agent_id"])
    print("Public key: ", k["public"])
    print("Paste the public key into GPUProof > My GPUs > Verified agents. Never share agent_key.json.")


def push_pending(url: str, k: dict, out: Path, d: Path) -> None:
    """Send batches not yet accepted by the server. Server only accepts the next ones in the chain."""
    import urllib.error
    import urllib.request
    lines = out.read_text().splitlines() if out.exists() else []
    pending = [json.loads(l) for l in lines if l.strip() and json.loads(l)["seq"] > k.get("pushed_seq", 0)]
    if not pending:
        return
    req = urllib.request.Request(url.rstrip("/") + f"/api/agents/{k['agent_id']}/push", method="POST",
                                 data=json.dumps({"batches": pending}).encode(),
                                 headers={"Content-Type": "application/json", "X-GPUProof": "1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read())
        k["pushed_seq"] = res["last_seq"]
        (d / "agent_key.json").write_text(json.dumps(k))
        print(f"pushed {res['accepted']} batch(es); server has up to #{res['last_seq']}", file=sys.stderr)
    except urllib.error.HTTPError as e:
        print(f"push refused ({e.code}): {e.read().decode()[:200]}", file=sys.stderr)
    except OSError as e:
        print(f"push failed, will retry next batch: {e}", file=sys.stderr)


def cmd_collect(a):
    d = _state_dir(a.dir)
    k = _load_key(d)
    out = Path(a.out)
    end = time.time() + a.minutes * 60
    per_batch = max(1, int(a.batch_minutes * 60 / a.interval))
    source = {"nvidia-smi": "nvidia-smi-csv", "dcgm": "dcgm-exporter", "sflow-rt": "sflow"}[a.source]
    fields = supported_fields() if a.source == "nvidia-smi" else ""
    if fields:
        print(f"fields: {fields}", file=sys.stderr)
    print(f"collecting every {a.interval}s, signing every {per_batch} samples -> {out}", file=sys.stderr)
    while time.time() < end:
        chunk = []
        for i in range(per_batch):
            try:
                if a.source == "nvidia-smi":
                    chunk.append(sample_nvidia_smi(header=(i == 0), fields=fields))
                else:
                    chunk.append(sample_http(a.url, sflow_rt=a.source == "sflow-rt"))
            except Exception as e:
                print(f"sample failed: {e}", file=sys.stderr)
            if time.time() >= end:
                break
            time.sleep(a.interval)
        if not chunk:
            continue
        b = make_batch(private_b64=k["private"], public_b64=k["public"], seq=k["seq"] + 1,
                       prev=k["last"], source=source, payload="".join(chunk), live=True)
        with out.open("a") as f:
            f.write(json.dumps(b) + "\n")
        k["seq"], k["last"] = b["seq"], entry_hash(b)
        (d / "agent_key.json").write_text(json.dumps(k))
        print(f"signed batch {b['seq']}", file=sys.stderr)
        if a.push:
            push_pending(a.push, k, out, d)


def cmd_challenge(a):
    k = _load_key(_state_dir(a.dir))
    ch = json.loads(Path(a.challenge).read_text())
    if ch.get("agent_id") != k["agent_id"]:
        sys.exit("This challenge was issued to a different agent.")
    res = {"v": VERSION, "agent_id": k["agent_id"], "challenge": ch, **run_challenge(ch),
           "finished": datetime.now(timezone.utc).isoformat()}
    signed = sign(res, k["private"])
    Path(a.out).write_text(json.dumps(signed))
    print(f"{res['device']['name']}: {res['tflops']} TFLOPS -> {a.out}. Upload it in GPUProof.")


def cmd_attest(a):
    k = _load_key(_state_dir(a.dir))
    ch = json.loads(Path(a.challenge).read_text())
    if ch.get("agent_id") != k["agent_id"]:
        sys.exit("This attestation challenge was issued to a different agent.")
    try:
        bundle = build_attestation(ch, k)
    except FileNotFoundError:
        sys.exit("No /sys/kernel/config/tsm/report: this machine is not a confidential VM (SEV-SNP or TDX, kernel 6.7+).")
    Path(a.out).write_text(json.dumps(bundle))
    gpus = len((bundle.get("gpu") or {}).get("evidence_list") or [])
    print(f"CPU: {bundle['cpu']['provider']}, GPUs with evidence: {gpus} -> {a.out}. Upload it in GPUProof.")


def main(argv=None):
    p = argparse.ArgumentParser(prog="gpuproof_agent")
    p.add_argument("--dir", help="key and state folder (default ~/.gpuproof)")
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen"); k.add_argument("--force", action="store_true")
    c = sub.add_parser("collect")
    c.add_argument("--minutes", type=float, default=60)
    c.add_argument("--interval", type=float, default=30)
    c.add_argument("--batch-minutes", type=float, default=5)
    c.add_argument("--source", choices=["nvidia-smi", "dcgm", "sflow-rt"], default="nvidia-smi")
    c.add_argument("--url", help="DCGM exporter /metrics URL or sFlow-RT /metric/... URL")
    c.add_argument("--out", default="gpuproof_batches.jsonl")
    c.add_argument("--push", metavar="URL", help="also send each signed batch to this GPUProof server as it is made")
    h = sub.add_parser("challenge"); h.add_argument("challenge"); h.add_argument("--out", default="challenge_result.json")
    t = sub.add_parser("attest", help="hardware attestation inside a confidential VM")
    t.add_argument("challenge"); t.add_argument("--out", default="attestation.json")
    a = p.parse_args(argv)
    {"keygen": cmd_keygen, "collect": cmd_collect, "challenge": cmd_challenge, "attest": cmd_attest}[a.cmd](a)


if __name__ == "__main__":
    main()
