"""NVIDIA GPU attestation through NVIDIA Remote Attestation Service (NRAS).

Request format and default appraisal policy follow NVIDIA's nvtrust attestation SDK (Apache-2.0):
POST {nonce, evidence_list:[{evidence, certificate}], arch, claims_version} to /v3/attest/gpu.

Token trust: each NRAS JWT is ES384, its `kid` is looked up in NVIDIA's JWKS (fetched over HTTPS
from NVIDIA's own domain), the key's x5c chain must verify from leaf to an intermediate issued by
"NVIDIA Attestation Service CA 001", and the leaf must be valid now. Keys rotate about every two
days, so the JWKS is cached briefly and refetched on an unknown kid.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

import jwt
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

NRAS_URL = "https://nras.attestation.nvidia.com/v3/attest/gpu"
JWKS_URL = "https://nras.attestation.nvidia.com/.well-known/jwks.json"
ISSUERS = {"https://nras.attestation.nvidia.com"}
SERVICE_CA_CN = "NVIDIA Attestation Service CA 001"
JWKS_TTL = 600

# NVIDIA SDK default remote policy (tests/policies/remote/v3/NVGPURemotePolicyExample.json), claims 2.0
DEFAULT_POLICY = {
    "overall": {"x-nvidia-overall-att-result": True},
    "gpu": {
        "measres": "success", "x-nvidia-gpu-arch-check": True,
        "x-nvidia-gpu-attestation-report-cert-chain-validated": True,
        "x-nvidia-gpu-attestation-report-parsed": True, "x-nvidia-gpu-attestation-report-nonce-match": True,
        "x-nvidia-gpu-attestation-report-signature-verified": True, "x-nvidia-gpu-driver-rim-fetched": True,
        "x-nvidia-gpu-driver-rim-schema-validated": True, "x-nvidia-gpu-driver-rim-cert-validated": True,
        "x-nvidia-gpu-driver-rim-signature-verified": True, "x-nvidia-gpu-driver-rim-measurements-available": True,
        "x-nvidia-gpu-vbios-rim-fetched": True, "x-nvidia-gpu-vbios-rim-schema-validated": True,
        "x-nvidia-gpu-vbios-rim-cert-validated": True, "x-nvidia-gpu-vbios-rim-signature-verified": True,
        "x-nvidia-gpu-vbios-rim-measurements-available": True, "x-nvidia-gpu-vbios-index-no-conflict": True,
    },
}


class NrasError(ValueError):
    pass


def _fetch_json(url: str) -> object:
    if not url.startswith("https://nras.attestation.nvidia.com/"):
        raise NrasError("refusing to fetch NVIDIA keys from a non-NVIDIA host")
    with urllib.request.urlopen(url, timeout=20) as r:  # nosec - fixed NVIDIA host
        return json.loads(r.read())


class Jwks:
    """Cached NVIDIA signing keys, each checked against its certificate chain before use."""

    def __init__(self, fetch=_fetch_json, url: str = JWKS_URL, service_ca_cn: str = SERVICE_CA_CN):
        self.fetch, self.url, self.ca_cn = fetch, url, service_ca_cn
        self.keys: dict[str, dict] = {}
        self.loaded = 0.0

    def _refresh(self):
        self.keys = {k["kid"]: k for k in self.fetch(self.url)["keys"] if "kid" in k}
        self.loaded = time.time()

    def key_for(self, kid: str, now: datetime):
        if kid not in self.keys or time.time() - self.loaded > JWKS_TTL:
            self._refresh()
        k = self.keys.get(kid)
        if not k:
            raise NrasError(f"unknown NVIDIA signing key {kid[:40]}")
        chain = [x509.load_der_x509_certificate(base64.b64decode(c)) for c in k.get("x5c", [])]
        if len(chain) < 2:
            raise NrasError("NVIDIA key has no certificate chain")
        for child, parent in zip(chain, chain[1:]):
            pk = parent.public_key()
            if isinstance(pk, rsa.RSAPublicKey):
                pk.verify(child.signature, child.tbs_certificate_bytes, padding.PKCS1v15(), child.signature_hash_algorithm)
            else:
                pk.verify(child.signature, child.tbs_certificate_bytes, ec.ECDSA(child.signature_hash_algorithm))
        top = chain[-1]
        issuer_cn = [a.value for a in top.issuer.get_attributes_for_oid(x509.NameOID.COMMON_NAME)]
        if self.ca_cn not in issuer_cn:
            raise NrasError(f"NVIDIA key chain does not lead to {self.ca_cn}")
        for c in chain:
            if not (c.not_valid_before_utc <= now <= c.not_valid_after_utc):
                raise NrasError("NVIDIA signing certificate is expired or not yet valid")
        leaf = chain[0].public_key()
        if not isinstance(leaf, ec.EllipticCurvePublicKey) or leaf.curve.name != "secp384r1":
            raise NrasError("NVIDIA signing key is not P-384")
        return leaf


def _decode(token: str, jwks: Jwks, now: datetime) -> dict:
    hdr = jwt.get_unverified_header(token)
    if hdr.get("alg") != "ES384":
        raise NrasError(f"unexpected token algorithm {hdr.get('alg')}")
    key = jwks.key_for(hdr.get("kid", ""), now)
    return jwt.decode(token, key, algorithms=["ES384"], options={"verify_aud": False, "require": ["exp", "iat"]},
                      leeway=60)


def split_response(body) -> tuple[str, dict[str, str]]:
    """NRAS v3 returns [["JWT", overall], {"GPU-0": jwt, ...}]."""
    overall, detached = None, {}
    for part in body if isinstance(body, list) else []:
        if isinstance(part, list) and len(part) == 2 and part[0] == "JWT":
            overall = part[1]
        elif isinstance(part, dict):
            detached.update({k: v for k, v in part.items() if isinstance(v, str)})
    if not overall:
        raise NrasError("NRAS response has no overall token")
    return overall, detached


@dataclass
class GpuAttestation:
    ok: bool
    checks: list[dict] = field(default_factory=list)
    gpus: list[dict] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str):
        self.checks.append({"check": name, "status": "pass" if ok else "fail", "detail": detail})
        if not ok:
            self.ok = False


def appraise(response_body, *, nonce_hex: str, jwks: Jwks, policy: dict = DEFAULT_POLICY,
             issuers: set[str] = ISSUERS, now: datetime | None = None, expect_gpus: int | None = None) -> GpuAttestation:
    now = now or datetime.now(timezone.utc)
    res = GpuAttestation(ok=True)
    try:
        overall_tok, detached = split_response(response_body)
        overall = _decode(overall_tok, jwks, now)
    except (NrasError, jwt.PyJWTError, ValueError) as e:
        res.add("NVIDIA verdict signature", False, str(e)[:300])
        return res
    res.add("NVIDIA verdict signature", True, "Signed by NVIDIA Remote Attestation Service (key chain checked).")
    res.add("issued by NVIDIA production service", overall.get("iss") in issuers, f"issuer {overall.get('iss')}")
    res.add("bound to this challenge", str(overall.get("eat_nonce", "")).lower() == nonce_hex.lower(),
            "GPU evidence was produced for our one-time nonce." if str(overall.get("eat_nonce", "")).lower() == nonce_hex.lower()
            else "Verdict is for a different nonce (replay).")
    for k, want in policy["overall"].items():
        res.add(f"overall: {k}", overall.get(k) == want, f"{overall.get(k)!r}")
    submods = overall.get("submods") or {}
    if expect_gpus is not None:
        res.add("every GPU attested", len(detached) == expect_gpus, f"{len(detached)} of {expect_gpus} GPUs in verdict")
    for name, tok in sorted(detached.items()):
        try:
            claims = _decode(tok, jwks, now)
        except (NrasError, jwt.PyJWTError, ValueError) as e:
            res.add(f"{name} verdict signature", False, str(e)[:200])
            continue
        sub = submods.get(name)
        if isinstance(sub, list) and len(sub) == 2 and sub[0] == "DIGEST":
            want = str(sub[1][1]).lower() if isinstance(sub[1], list) else ""
            got = hashlib.sha256(tok.encode()).hexdigest()
            res.add(f"{name} tied to overall verdict", got == want, "per-GPU token digest matches overall verdict")
        else:
            res.add(f"{name} tied to overall verdict", False, "overall verdict does not list this GPU")
        bad = [k for k, v in policy["gpu"].items() if claims.get(k) != v]
        res.add(f"{name} passes NVIDIA policy", not bad,
                "all 17 required checks pass" if not bad else "failed: " + ", ".join(bad[:5]))
        res.gpus.append({"name": name, "ueid": claims.get("ueid"), "hwmodel": claims.get("hwmodel"),
                         "driver": claims.get("x-nvidia-gpu-driver-version"), "vbios": claims.get("x-nvidia-gpu-vbios-version"),
                         "secboot": claims.get("secboot"), "dbgstat": claims.get("dbgstat")})
    return res


def request_verdict(nonce_hex: str, evidence_list: list[dict], arch: str = "HOPPER", url: str = NRAS_URL,
                    timeout: float = 30):
    """Ask NRAS to appraise GPU evidence collected by the agent (evidence + certificate are base64)."""
    if not url.startswith("https://nras.attestation.nvidia.com/"):
        raise NrasError("NRAS URL must be NVIDIA's")
    body = json.dumps({"nonce": nonce_hex, "evidence_list": evidence_list, "arch": arch, "claims_version": "2.0"}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec - fixed NVIDIA host
        return json.loads(r.read())
