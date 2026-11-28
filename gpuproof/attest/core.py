"""Hardware attestation (level 4): ties an agent's signing key to a confidential VM and a CC-mode GPU.

Flow
  1. Server issues a one-time 32-byte nonce for an enrolled agent (10-minute life, single use).
  2. Inside the confidential VM, the agent collects GPU evidence for that nonce, then asks the CPU for a
     report whose 64-byte report_data is
         SHA-512("gpuproof-attest-v1" || nonce || agent public key || SHA-256(canonical GPU evidence))
     so one CPU-signed report vouches for the nonce, the agent's key and the exact GPU evidence.
  3. The agent signs the bundle with its key and uploads it.
  4. Server: checks the agent signature, burns the nonce, verifies the CPU report against pinned
     AMD roots or Intel collateral, checks the VM image is an approved agent build, sends the GPU
     evidence to NVIDIA's attestation service and verifies NVIDIA's signed verdict for the same nonce.
  5. The outcome is a result record signed by GPUProof's own Ed25519 key, valid 24 hours.
     Telemetry signed by that agent key counts as level 4 only while a valid result exists.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .. import agentkit as ak
from . import nvidia, snp, tdx

DOMAIN = b"gpuproof-attest-v1"
NONCE_TTL = 600
RESULT_TTL = 24 * 3600


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def binding(nonce: bytes, agent_public_b64: str, gpu: dict | None) -> bytes:
    gpu_digest = hashlib.sha256(canonical(gpu or {})).digest()
    return hashlib.sha512(DOMAIN + nonce + base64.b64decode(agent_public_b64) + gpu_digest).digest()


# ---------------- server signing key for results ----------------

def signing_key(data_dir: Path) -> Ed25519PrivateKey:
    seed = os.environ.get("GPUPROOF_RESULT_SEED")
    if seed:   # hosted: a random secret from the host derives the same key on every restart
        return Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"gpuproof-result-key" + seed.encode()).digest())
    pem = os.environ.get("GPUPROOF_RESULT_KEY_PEM")
    if pem:
        return serialization.load_pem_private_key(pem.replace("\\n", "\n").encode(), None)
    f = data_dir / "attest_result_key.pem"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        k = Ed25519PrivateKey.generate()
        f.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
        os.chmod(f, 0o600)
    return serialization.load_pem_private_key(f.read_bytes(), None)


def public_key_b64(data_dir: Path) -> str:
    pub = signing_key(data_dir).public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(pub).decode()


def sign_result(result: dict, data_dir: Path) -> dict:
    sig = signing_key(data_dir).sign(canonical(result))
    return {**result, "signature": base64.b64encode(sig).decode(), "signed_by": "gpuproof-result-key"}


def verify_result(signed: dict, public_b64: str, now: float | None = None) -> bool:
    """For anyone holding GPUProof's public key: is this result genuine and still valid?"""
    body = {k: v for k, v in signed.items() if k not in ("signature", "signed_by")}
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64)).verify(
            base64.b64decode(signed["signature"]), canonical(body))
    except Exception:
        return False
    return (now or time.time()) < body.get("expires", 0)


# ---------------- nonces (stored in the app's SQLite) ----------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS attest_nonces (nonce TEXT PRIMARY KEY, agent_id TEXT NOT NULL, issued REAL NOT NULL,
  expires REAL NOT NULL, used REAL);
CREATE TABLE IF NOT EXISTS attestations (id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, level4 INTEGER NOT NULL,
  issued REAL NOT NULL, expires REAL NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS approved_measurements (value TEXT PRIMARY KEY, kind TEXT NOT NULL, label TEXT NOT NULL,
  added_by INTEGER, added REAL NOT NULL);
"""


def init(store) -> None:
    store.executescript(SCHEMA)


def issue_nonce(store, agent_id: str) -> dict:
    n = secrets.token_bytes(32).hex()
    now = time.time()
    store.q("DELETE FROM attest_nonces WHERE expires < ?", (now - 3600,))
    store.q("INSERT INTO attest_nonces VALUES(?,?,?,?,NULL)", (n, agent_id, now, now + NONCE_TTL))
    return {"nonce": n, "agent_id": agent_id, "expires": now + NONCE_TTL, "domain": DOMAIN.decode()}


def consume_nonce(store, nonce: str, agent_id: str) -> str | None:
    """Atomically mark the nonce used. Returns an error message, or None if it was valid."""
    now = time.time()
    if store.execute("UPDATE attest_nonces SET used=? WHERE nonce=? AND agent_id=? AND used IS NULL AND expires>=?",
                     (now, nonce, agent_id, now)) == 1:
        return None
    row = store.q("SELECT * FROM attest_nonces WHERE nonce=?", (nonce,), one=True)
    if not row:
        return "unknown challenge"
    if row["agent_id"] != agent_id:
        return "challenge was issued to another agent"
    if row["used"]:
        return "challenge already used (replay)"
    return "challenge expired"


def approved(store, kind: str) -> set[str]:
    return {r["value"] for r in store.q("SELECT value FROM approved_measurements WHERE kind=?", (kind,))}


# ---------------- appraisal ----------------

@dataclass
class Deps:
    """External services, injectable for tests."""
    jwks: nvidia.Jwks
    nras: callable = nvidia.request_verdict
    snp_cache: Path | None = None
    snp_roots: Path = snp.ROOTS
    tdx_collateral: callable | None = None   # (raw_quote) -> collateral; None = Intel PCS
    now: float | None = None


def appraise_bundle(bundle: dict, *, agent: dict, store, data_dir: Path, deps: Deps) -> dict:
    """agent: enrolled agent row (agent_id, public_key). Returns a signed result record."""
    now = deps.now or time.time()
    checks: list[dict] = []

    def add(group, name, ok, detail):
        checks.append({"group": group, "check": name, "status": "pass" if ok else "fail", "detail": detail})
        return ok

    pub = agent["public_key"]
    sig_ok = add("agent", "signed by enrolled agent", ak.verify_sig(bundle, pub) and bundle.get("agent_id") == agent["agent_id"]
                 and bundle.get("agent_public_key") == pub, "Bundle signature matches the enrolled agent key.")
    nonce_hex = str(bundle.get("nonce", ""))
    err = consume_nonce(store, nonce_hex, agent["agent_id"]) if sig_ok else "bundle not trusted"
    nonce_ok = add("agent", "fresh one-time challenge", err is None, "Challenge was valid and is now used up." if err is None else err)
    try:
        nonce = bytes.fromhex(nonce_hex)
    except ValueError:
        nonce = b""
    gpu = bundle.get("gpu")
    expected = binding(nonce, pub, gpu) if nonce else b""

    # CPU: confidential VM report
    cpu = bundle.get("cpu") or {}
    provider = cpu.get("provider")
    cpu_ok, cpu_info = False, {"provider": provider}
    if provider == "sev_guest":
        r = snp.verify_report(base64.b64decode(cpu.get("report", "")),
                              endorsement_der=base64.b64decode(cpu["endorsement"]) if cpu.get("endorsement") else None,
                              expected_report_data=expected, allowed_measurements=approved(store, "snp"),
                              cache_dir=deps.snp_cache, roots_dir=deps.snp_roots)
        for c in r.checks:
            add("cpu", c["check"], c["status"] == "pass", c["detail"])
        cpu_ok = r.ok
        cpu_info |= {"vendor": "AMD SEV-SNP", "product": r.product,
                     "measurement": r.report.measurement.hex() if r.report else None}
    elif provider == "tdx_guest":
        raw = base64.b64decode(cpu.get("report", ""))
        col = deps.tdx_collateral(raw) if deps.tdx_collateral else None
        r = tdx.verify_quote(raw, collateral=col, expected_report_data=expected,
                             allowed_measurements=approved(store, "tdx"), now=int(now))
        for c in r.checks:
            add("cpu", c["check"], c["status"] == "pass", c["detail"])
        cpu_ok = r.ok
        cpu_info |= {"vendor": "Intel TDX", "tcb_status": r.status, "measurement": tdx.measurement_id(r.td) if r.td else None}
    else:
        add("cpu", "confidential VM", False, "No AMD SEV-SNP or Intel TDX report: the agent is not running in a confidential VM.")

    # GPU: NVIDIA verdict for the same nonce
    gpu_ok, gpu_info = False, {}
    ev = (gpu or {}).get("evidence_list") or []
    if not ev:
        add("gpu", "GPU in confidential mode", False, "No GPU evidence: the GPU is not in NVIDIA confidential computing mode.")
    elif nonce_ok:
        try:
            verdict = deps.nras(nonce_hex, ev, gpu.get("arch", "HOPPER"))
            g = nvidia.appraise(verdict, nonce_hex=nonce_hex, jwks=deps.jwks, expect_gpus=len(ev))
            for c in g.checks:
                add("gpu", c["check"], c["status"] == "pass", c["detail"])
            gpu_ok, gpu_info = g.ok, {"gpus": g.gpus}
        except Exception as e:
            add("gpu", "NVIDIA verdict", False, f"Could not get or verify NVIDIA's verdict: {str(e)[:200]}")

    level4 = sig_ok and nonce_ok and cpu_ok and gpu_ok
    result = {"id": "att-" + secrets.token_hex(8), "agent_id": agent["agent_id"], "level4": level4,
              "issued": now, "expires": now + RESULT_TTL if level4 else now,
              "nonce": nonce_hex, "bundle_sha256": hashlib.sha256(canonical(bundle)).hexdigest(),
              "cpu": cpu_info, "gpu": gpu_info, "checks": checks,
              "summary": ("Hardware-attested: genuine confidential VM running an approved GPUProof agent, next to a "
                          "genuine NVIDIA GPU in confidential mode." if level4 else
                          "Not hardware-attested: " + "; ".join(c["check"] for c in checks if c["status"] == "fail")[:300])}
    signed = sign_result(result, data_dir)
    store.q("INSERT INTO attestations VALUES(?,?,?,?,?,?)",
            (result["id"], agent["agent_id"], int(level4), now, result["expires"], json.dumps(signed)))
    return signed


def current(store, agent_id: str, now: float | None = None) -> dict | None:
    """Latest still-valid level-4 result for an agent."""
    row = store.q("SELECT body FROM attestations WHERE agent_id=? AND level4=1 AND expires>? ORDER BY issued DESC LIMIT 1",
                  (agent_id, now or time.time()), one=True)
    return json.loads(row["body"]) if row else None
