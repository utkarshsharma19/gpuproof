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


# ---------------- serve: give renters real access, take it away when the rental ends ----------------
# Runs as root on the owner's machine. The server sends DATA only (username, public keys, firewall rules,
# end time). Every field is validated here and the agent runs its own fixed commands. It manages only its
# own nftables table ("inet gpuproof"), never the owner's other rules, and always keeps SSH open from the
# owner's admin network so the owner cannot be locked out.

import re as _re

USER_RE = _re.compile(r"^r[a-z0-9]{6,20}$")
SSH_KEY_RE = _re.compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/]{40,}={0,3}( [\x20-\x7e]{0,100})?$")
CIDR_RE = _re.compile(r"^[0-9a-fA-F:.]+/\d{1,3}$")


def signed_post(server: str, path: str, k: dict, body: dict) -> dict:
    import urllib.request
    msg = sign({**body, "agent_id": k["agent_id"], "ts": int(time.time()), "nonce": os.urandom(12).hex()}, k["private"])
    req = urllib.request.Request(server.rstrip("/") + path, data=json.dumps(msg).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-GPUProof": "1"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def _run(cmd: list[str], inp: str | None = None, check=True) -> str:
    r = subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=60)
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd[0]}: {r.stderr.strip()[:200]}")
    return r.stdout


def _firewall_text(nft: str, keep_ssh_from: list[str]) -> str:
    """Our own table only. Replace the server's 'flush ruleset' with re-creating just this table."""
    if "table inet gpuproof" not in nft or any(w in nft for w in ("include", "flush table ip ", "delete table ip ")):
        raise ValueError("unexpected firewall text")
    body = nft.replace("flush ruleset\n", "")
    keep = "".join(f'    ip saddr {c} tcp dport 22 accept comment "owner-admin"\n' for c in keep_ssh_from)
    body = body.replace('    iif "lo" accept\n', '    iif "lo" accept\n' + keep, 1)
    return "table inet gpuproof {}\ndelete table inet gpuproof\n" + body


def provision(a: dict, keep_ssh_from: list[str]) -> dict:
    user = a["user"]
    if not USER_RE.match(user):
        raise ValueError("bad username from server")
    keys = [x.strip() for x in a.get("ssh_keys", []) if SSH_KEY_RE.match(x.strip())]
    if not keys:
        raise ValueError("renter has not added an SSH key yet")
    if _run(["id", "-u", user], check=False).strip() == "":
        _run(["useradd", "-m", "-s", "/bin/bash", "-c", f"GPUProof renter {a['rental']}", user])
    for grp in ("video", "render"):              # GPU device access, no admin rights
        _run(["usermod", "-aG", grp, user], check=False)
    home = Path(f"/home/{user}")
    (home / ".ssh").mkdir(mode=0o700, exist_ok=True)
    opts = "no-agent-forwarding,no-X11-forwarding"
    (home / ".ssh" / "authorized_keys").write_text("".join(f"{opts} {k}\n" for k in keys))
    _run(["chown", "-R", f"{user}:{user}", str(home / ".ssh")])
    os.chmod(home / ".ssh" / "authorized_keys", 0o600)
    if a.get("nft"):
        _run(["nft", "-f", "-"], inp=_firewall_text(a["nft"], keep_ssh_from))
    return {"user": user, "keys": len(keys)}


def revoke(a: dict, keep_ssh_from: list[str]) -> None:
    user = a["user"]
    if not USER_RE.match(user):
        raise ValueError("bad username")
    _run(["pkill", "-KILL", "-u", user], check=False)          # end everything they were running
    _run(["userdel", "-r", user], check=False)                 # remove the account and their files
    if a.get("baseline_nft"):
        _run(["nft", "-f", "-"], inp=_firewall_text(a["baseline_nft"], keep_ssh_from))
    else:
        _run(["nft", "delete", "table", "inet", "gpuproof"], check=False)


def serve_once(server: str, k: dict, d: Path, keep_ssh_from: list[str], public_host: str, ssh_port: int) -> list[str]:
    """One sync: apply new rentals, revoke ended or expired ones. Expiry is enforced locally even offline."""
    state_f = d / "rentals_state.json"
    state = json.loads(state_f.read_text()) if state_f.exists() else {}
    log = []
    try:
        got = signed_post(server, f"/api/agents/{k['agent_id']}/assignments", k, {})["assignments"]
    except Exception as e:
        got = None
        log.append(f"server unreachable ({e}); enforcing end times locally")
    now = time.time()
    if got is not None:
        for a in got:
            rid = a["rental"]
            live = a["state"] == "active" and now < a["ends_at"]
            if live and state.get(rid, {}).get("status") != "provisioned":
                try:
                    info = provision(a, keep_ssh_from)
                    state[rid] = {**a, "status": "provisioned"}
                    signed_post(server, f"/api/agents/{k['agent_id']}/assignments/{rid}/status", k,
                                {"status": "provisioned", "user": info["user"], "host": public_host, "port": ssh_port})
                    log.append(f"{rid}: access ready for {info['user']}")
                except Exception as e:
                    log.append(f"{rid}: not provisioned: {e}")
                    signed_post(server, f"/api/agents/{k['agent_id']}/assignments/{rid}/status", k,
                                {"status": "error", "detail": str(e)[:200]})
            elif live and state.get(rid, {}).get("status") == "provisioned" and a.get("nft") != state[rid].get("nft"):
                provision(a, keep_ssh_from)                     # renter changed rules or keys
                state[rid] = {**a, "status": "provisioned"}
                log.append(f"{rid}: access updated")
            elif not live:
                state.setdefault(rid, {**a, "status": "unknown"})
                state[rid]["state"], state[rid]["ends_at"] = a["state"], min(a["ends_at"], now)
    for rid, a in list(state.items()):
        if a.get("status") == "provisioned" and (now >= a["ends_at"] or a.get("state") == "ended"):
            revoke(a, keep_ssh_from)
            a["status"] = "revoked"
            log.append(f"{rid}: access removed ({'rental ended' if a.get('state') == 'ended' else 'time is up'})")
            if got is not None:
                try:
                    signed_post(server, f"/api/agents/{k['agent_id']}/assignments/{rid}/status", k, {"status": "revoked"})
                except Exception:
                    pass
    state_f.write_text(json.dumps(state))
    os.chmod(state_f, 0o600)
    return log


def cmd_serve(a):
    if os.geteuid() != 0:
        sys.exit("serve must run as root (it creates renter accounts and sets the firewall).")
    for c in a.keep_ssh_from:
        if not CIDR_RE.match(c):
            sys.exit(f"--keep-ssh-from must be a network like 203.0.113.0/24, got {c!r}")
    d = _state_dir(a.dir)
    k = _load_key(d)
    last_caps = 0.0
    while True:
        for line in serve_once(a.server, k, d, a.keep_ssh_from, a.public_host, a.ssh_port):
            print(line, file=sys.stderr)
        try:
            if time.time() - last_caps > 6 * 3600:
                signed_post(a.server, f"/api/agents/{k['agent_id']}/capabilities", k, {"capabilities": capabilities()})
                last_caps = time.time()
            msg = auto_attest(a.server, k, d)
            if msg:
                print(msg, file=sys.stderr)
        except Exception as e:
            print(f"capability/attestation check failed: {e}", file=sys.stderr)
        if a.once:
            break
        time.sleep(a.interval)


# ---------------- protection capability: could this machine reach level 4? ----------------

CC_GPU_RE = _re.compile(r"\b(H100|H200|H800|H20|GH200|B100|B200|GB200|B300|RTX PRO 6000)\b", _re.I)


def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


CLOUD_DMI = [  # (substring in DMI vendor/product/asset fields, provider)
    ("amazon ec2", "AWS"), ("amazon", "AWS"), ("google compute engine", "Google Cloud"), ("google", "Google Cloud"),
    ("oraclecloud", "Oracle Cloud"), ("alibaba cloud", "Alibaba Cloud"), ("digitalocean", "DigitalOcean"),
    ("hetzner", "Hetzner Cloud"), ("linode", "Linode / Akamai"), ("vultr", "Vultr"), ("ovh", "OVHcloud"),
    ("scaleway", "Scaleway"), ("tencent cloud", "Tencent Cloud"), ("openstack nova", "an OpenStack cloud"),
]
CLOUD_ENV = [("RUNPOD_POD_ID", "RunPod"), ("VAST_CONTAINERLABEL", "Vast.ai"), ("PAPERSPACE_FQDN", "Paperspace"),
             ("PAPERSPACE_CLUSTER_ID", "Paperspace"), ("LIGHTNING_CLOUD_PROJECT_ID", "Lightning AI"),
             ("MODAL_TASK_ID", "Modal"), ("COLAB_RELEASE_TAG", "Google Colab"), ("COLAB_GPU", "Google Colab"),
             ("KAGGLE_KERNEL_RUN_TYPE", "Kaggle"), ("SAGEMAKER_INTERNAL_IMAGE_URI", "SageMaker Studio Lab")]


def rented_platform() -> str | None:
    """Name of the cloud or notebook service this machine belongs to, if it clearly is one. Such machines are the
    provider's, not the owner's, and provider terms do not allow reselling them, so they can only be test machines.
    A plain virtual machine is NOT flagged: owners run their own VMs, and level 4 itself runs in one."""
    for var, name in CLOUD_ENV:
        if os.environ.get(var):
            return name
    if Path("/opt/google/colab").exists():
        return "Google Colab"
    dmi = " ".join(_read(f"/sys/class/dmi/id/{f}") for f in ("sys_vendor", "product_name", "bios_vendor", "board_vendor", "chassis_asset_tag")).lower()
    if "microsoft corporation" in dmi and "virtual machine" in dmi:
        return "Microsoft Azure"
    for key, name in CLOUD_DMI:
        if key in dmi:
            return name
    return None


# Cloud metadata services: (name, url, headers). Almost every cloud, large or small, answers at this link-local
# address inside its VMs; an owner's own server does not. Short timeouts; nothing is sent anywhere else.
METADATA_PROBES = [
    ("AWS", "http://169.254.169.254/latest/api/token", {"X-aws-ec2-metadata-token-ttl-seconds": "60"}, "PUT"),
    ("Google Cloud", "http://169.254.169.254/computeMetadata/v1/instance/id", {"Metadata-Flavor": "Google"}, "GET"),
    ("Microsoft Azure", "http://169.254.169.254/metadata/instance?api-version=2021-02-01", {"Metadata": "true"}, "GET"),
    ("Oracle Cloud", "http://169.254.169.254/opc/v2/instance/id", {"Authorization": "Bearer Oracle"}, "GET"),
    ("DigitalOcean", "http://169.254.169.254/metadata/v1/id", {}, "GET"),
    ("Hetzner Cloud", "http://169.254.169.254/hetzner/v1/metadata/instance-id", {}, "GET"),
    ("an OpenStack cloud", "http://169.254.169.254/openstack/latest/meta_data.json", {}, "GET"),
    ("a cloud (EC2-style metadata)", "http://169.254.169.254/latest/meta-data/instance-id", {}, "GET"),
]
CLOUD_NIC = {"0x1d0f": "Amazon ENA (AWS)", "0x1ae0": "Google gVNIC (Google Cloud)"}
PHYSICAL_NIC = {"0x8086": "Intel", "0x15b3": "Mellanox/NVIDIA", "0x14e4": "Broadcom", "0x10ec": "Realtek", "0x1077": "QLogic", "0x19a2": "Emulex", "0x1924": "Solarflare"}
TUNNEL_PREFIX = ("wg", "tun", "tap", "tailscale", "zt", "ppp", "utun", "ipsec", "nordlynx", "proton", "mullvad", "cloudflare")


def metadata_service(timeout: float = 0.6) -> str | None:
    import urllib.request as ur
    for name, url, headers, method in METADATA_PROBES:
        try:
            req = ur.Request(url, headers=headers, method=method)
            with ur.build_opener(ur.ProxyHandler({})).open(req, timeout=timeout) as r:
                if r.status == 200 and r.read(256):
                    return name
        except Exception:
            continue
    return None


def host_signals() -> dict:
    """Facts about this machine that tell an owner's own server apart from a rented cloud VM. Read-only."""
    sig: dict = {}
    cid = _read("/run/cloud-init/cloud-id") or _read("/run/cloud-init/cloud-id-default")
    ds = _read("/run/cloud-init/ds-identify.result")
    m = _re.search(r"datasource:\s*(\w+)", ds) if ds else None
    sig["cloud_init"] = cid or (m.group(1) if m else None)
    nics = []
    try:
        for dev in sorted(Path("/sys/class/net").iterdir()):
            if dev.name == "lo":
                continue
            vendor = _read(str(dev / "device" / "vendor"))
            driver = Path(dev / "device" / "driver").resolve().name if (dev / "device" / "driver").exists() else ""
            nics.append({"name": dev.name, "vendor": vendor, "driver": driver,
                         "kind": CLOUD_NIC.get(vendor) or ("Hyper-V (Azure or Hyper-V)" if driver == "hv_netvsc" else
                                 "virtio (virtual)" if vendor == "0x1af4" or driver == "virtio_net" else PHYSICAL_NIC.get(vendor) or "")})
    except OSError:
        pass
    sig["nics"] = nics[:12]
    route = _read("/proc/net/route").splitlines()[1:]
    default = next((l.split()[0] for l in route if len(l.split()) > 2 and l.split()[1] == "00000000"), None)
    sig["default_route_if"] = default
    sig["default_route_tunnel"] = bool(default and (default.lower().startswith(TUNNEL_PREFIX) or _read(f"/sys/class/net/{default}/type") == "65534"))
    sig["bmc"] = Path("/dev/ipmi0").exists() or Path("/dev/ipmi/0").exists()
    sig["hypervisor"] = " hypervisor" in " " + " ".join(l for l in _read("/proc/cpuinfo").splitlines() if l.startswith("flags"))
    sig["chassis_type"] = _read("/sys/class/dmi/id/chassis_type")
    sig["metadata_service"] = metadata_service()
    return sig


def capabilities() -> dict:
    """What protection this machine supports and uses. Read-only."""
    cpuinfo = _read("/proc/cpuinfo")
    vendor = "AMD" if "AuthenticAMD" in cpuinfo else "Intel" if "GenuineIntel" in cpuinfo else "other"
    flags = set()
    for line in cpuinfo.splitlines():
        if line.startswith("flags"):
            flags = set(line.split(":", 1)[1].split())
            break
    host_snp = _read("/sys/module/kvm_amd/parameters/sev_snp") in ("Y", "1") or "sev_snp" in flags
    host_tdx = _read("/sys/module/kvm_intel/parameters/tdx") in ("Y", "1") or "tdx_host_platform" in flags
    in_cvm = Path(TSM_ROOT).exists() or Path("/dev/sev-guest").exists() or Path("/dev/tdx_guest").exists()
    provider = ""
    if in_cvm:
        provider = "tdx_guest" if Path("/dev/tdx_guest").exists() or "tdx_guest" in flags else "sev_guest"
    gpus, cc_on = [], None
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True, timeout=20)
        gpus = [g.strip() for g in out.stdout.splitlines() if g.strip()] if out.returncode == 0 else []
        cc = subprocess.run(["nvidia-smi", "conf-compute", "-f"], capture_output=True, text=True, timeout=20)
        if cc.returncode == 0:
            cc_on = "ON" in cc.stdout.upper()
    except (OSError, subprocess.TimeoutExpired):
        pass
    hosted = rented_platform()
    signals = host_signals()
    return {"hosted_notebook": hosted, "host_signals": signals, "cpu_vendor": vendor, "host_snp": host_snp, "host_tdx": host_tdx, "in_confidential_vm": in_cvm,
            "cvm_provider": provider, "gpus": gpus, "gpu_cc_capable": bool(gpus) and all(CC_GPU_RE.search(g) for g in gpus),
            "gpu_cc_mode_on": cc_on, "kernel": _read("/proc/sys/kernel/osrelease"), "checked": int(time.time())}


def cmd_capabilities(a):
    caps = capabilities()
    print(json.dumps(caps, indent=1))
    if a.server:
        k = _load_key(_state_dir(a.dir))
        print(signed_post(a.server, f"/api/agents/{k['agent_id']}/capabilities", k, {"capabilities": caps}), file=sys.stderr)


def auto_attest(server: str, k: dict, d: Path) -> str | None:
    """Inside a protected VM, re-attest every 12 hours so level 4 never lapses while protection is on."""
    if not Path(TSM_ROOT).exists():
        return None
    mark = d / "last_attest"
    if mark.exists() and time.time() - float(mark.read_text() or 0) < 12 * 3600:
        return None
    ch = signed_post(server, f"/api/agents/{k['agent_id']}/attest/challenge", k, {})
    bundle = build_attestation(ch, k)
    res = signed_post(server, f"/api/agents/{k['agent_id']}/attest", k, {"bundle": bundle})
    mark.write_text(str(time.time()))
    return f"attestation: {'level 4 confirmed' if res.get('level4') else 'not level 4: ' + res.get('summary', '')[:120]}"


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
    sv = sub.add_parser("serve", help="give renters real access on this machine (run as root)")
    sv.add_argument("--server", required=True, help="GPUProof address, e.g. https://gpuproof.example.com")
    sv.add_argument("--public-host", required=True, help="address renters SSH to (this machine)")
    sv.add_argument("--ssh-port", type=int, default=22)
    sv.add_argument("--keep-ssh-from", action="append", required=True, metavar="CIDR",
                    help="owner's admin network; SSH from here is never blocked (repeatable)")
    sv.add_argument("--interval", type=float, default=20)
    sv.add_argument("--once", action="store_true")
    cp = sub.add_parser("capabilities", help="show (and optionally report) whether this machine can reach level 4")
    cp.add_argument("--server", help="also send the signed report to this GPUProof server")
    t = sub.add_parser("attest", help="hardware attestation inside a confidential VM")
    t.add_argument("challenge"); t.add_argument("--out", default="attestation.json")
    a = p.parse_args(argv)
    {"keygen": cmd_keygen, "collect": cmd_collect, "challenge": cmd_challenge, "attest": cmd_attest,
     "serve": cmd_serve, "capabilities": cmd_capabilities}[a.cmd](a)


if __name__ == "__main__":
    main()
