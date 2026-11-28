"""Hardware attestation (level 4).

Real vendor vectors: AMD SEV-SNP reports (go-sev-guest, trustee), Intel TDX quote (dcap-qvl),
live NVIDIA JWKS. End-to-end binding uses a test AMD hierarchy and a test NVIDIA service built
here, because real hardware cannot sign a report bound to our own challenge in CI.
"""
import base64
import hashlib
import json
import struct
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID

from gpuproof import agentkit as ak
from gpuproof.attest import core, nvidia, snp, tdx

V = Path(__file__).parent / "attest_vectors"
NOW = datetime.now(timezone.utc)


# ---------------- AMD: real reports ----------------

def test_real_amd_report_verifies_with_pinned_roots():
    r = snp.verify_report((V / "snp_trustee_report.bin").read_bytes(),
                          endorsement_der=(V / "snp_trustee_vcek.der").read_bytes(), expected_vmpl=0, fetch=False)
    assert r.ok and r.product == "Milan", r.checks


def test_real_amd_debug_report_is_rejected():
    r = snp.verify_report((V / "snp_google_report.bin").read_bytes(),
                          endorsement_der=(V / "snp_google_vcek.der").read_bytes(), expected_vmpl=None, fetch=False)
    got = {c["check"]: c["status"] for c in r.checks}
    assert got["report signature"] == "pass" and got["debugging disabled"] == "fail" and not r.ok


def test_real_amd_report_tamper_and_wrong_vcek():
    raw = bytearray((V / "snp_trustee_report.bin").read_bytes()); raw[0x95] ^= 1
    r = snp.verify_report(bytes(raw), endorsement_der=(V / "snp_trustee_vcek.der").read_bytes(), fetch=False)
    assert {c["check"]: c["status"] for c in r.checks}["report signature"] == "fail"
    r = snp.verify_report((V / "snp_trustee_report.bin").read_bytes(), endorsement_der=(V / "snp_google_vcek.der").read_bytes(), fetch=False)
    got = {c["check"]: c["status"] for c in r.checks}
    assert got["report signature"] == "fail" and got["chip id matches certificate"] == "fail"


def test_pinned_root_fingerprints():
    for p in snp.PRODUCTS:
        ask, ark = snp.load_root_chain(p)
        assert ark.fingerprint(hashes.SHA256()).hex() == snp.ARK_FINGERPRINTS[p]


def test_kds_url_format():
    rep = snp.parse_report((V / "snp_google_report.bin").read_bytes())
    url = snp.kds_vcek_url(rep, "Milan")
    assert url.endswith("?blSPL=02&teeSPL=00&snpSPL=05&ucodeSPL=68") and "/vcek/v1/Milan/3ac3fe21e13fb099" in url


# ---------------- Intel: real TDX quote ----------------

def _tdx_collateral(name="tdx_quote"):
    import dcap_qvl
    return dcap_qvl.QuoteCollateralV3.from_json((V / f"{name}_collateral.json").read_text())


TDX_NOW = 1752919234  # inside the sample collateral's validity window


def test_real_tdx_quote_verifies():
    r = tdx.verify_quote((V / "tdx_quote.bin").read_bytes(), collateral=_tdx_collateral(), now=TDX_NOW)
    assert r.ok and r.status == "UpToDate", r.checks
    assert tdx.measurement_id(r.td).startswith("tdx:91eb2b44")


def test_real_tdx_quote_rejects_tamper_wrong_binding_and_expired_collateral():
    raw = bytearray((V / "tdx_quote.bin").read_bytes()); raw[200] ^= 1
    assert not tdx.verify_quote(bytes(raw), collateral=_tdx_collateral(), now=TDX_NOW).ok
    r = tdx.verify_quote((V / "tdx_quote.bin").read_bytes(), collateral=_tdx_collateral(), now=TDX_NOW,
                         expected_report_data=b"\x01" * 64, allowed_measurements=set())
    got = {c["check"]: c["status"] for c in r.checks}
    assert got["bound to this challenge"] == "fail" and got["approved agent image"] == "fail"
    assert not tdx.verify_quote((V / "tdx_quote.bin").read_bytes(), collateral=_tdx_collateral(), now=int(time.time())).ok


# ---------------- NVIDIA: live keys + test service ----------------

@pytest.mark.network
def test_live_nvidia_keys_have_valid_chains():
    j = nvidia.Jwks()
    try:
        j._refresh()
    except OSError:
        pytest.skip("offline")
    usable = 0
    for kid in j.keys:
        try:
            j.key_for(kid, NOW); usable += 1
        except nvidia.NrasError:
            pass
    assert usable > 0


def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Test"), x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _cert(subject, issuer, pub, signer, alg, days=30, ca=True, exts=()):
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(pub)
         .serial_number(x509.random_serial_number()).not_valid_before(NOW - timedelta(days=1))
         .not_valid_after(NOW + timedelta(days=days)).add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    for e in exts:
        b = b.add_extension(e, critical=False)
    if isinstance(signer, rsa.RSAPrivateKey):
        return b.sign(signer, hashes.SHA384(), rsa_padding=padding.PSS(mgf=padding.MGF1(hashes.SHA384()), salt_length=48))
    return b.sign(signer, alg)


class FakeNvidia:
    """A stand-in for NRAS with the same token shapes, signed by a test 'NVIDIA Attestation Service CA 001' chain."""

    def __init__(self, ca_cn="NVIDIA Attestation Service CA 001"):
        self.root = ec.generate_private_key(ec.SECP384R1())
        self.inter = ec.generate_private_key(ec.SECP384R1())
        self.leaf = ec.generate_private_key(ec.SECP384R1())
        root_c = _cert(_name(ca_cn), _name(ca_cn), self.root.public_key(), self.root, hashes.SHA384())
        inter_c = _cert(_name("NVIDIA Attestation Service GPU Intermediate T"), root_c.subject, self.inter.public_key(), self.root, hashes.SHA384())
        leaf_c = _cert(_name("NVIDIA Attestation Service GPU T"), inter_c.subject, self.leaf.public_key(), self.inter, hashes.SHA384(), days=2, ca=False)
        self.kid = "test-kid-1"
        self.jwks_doc = {"keys": [{"kty": "EC", "crv": "P-384", "kid": self.kid,
                                   "x5c": [base64.b64encode(c.public_bytes(serialization.Encoding.DER)).decode() for c in (leaf_c, inter_c)]}]}
        self.overrides: dict = {}

    def jwks(self):
        return nvidia.Jwks(fetch=lambda url: self.jwks_doc)

    def tok(self, claims):
        now = int(time.time())
        return jwt.encode({"iat": now, "exp": now + 3600, **claims}, self.leaf, algorithm="ES384", headers={"kid": self.kid})

    def __call__(self, nonce_hex, evidence_list, arch="HOPPER"):
        det = {}
        for i, _ in enumerate(evidence_list):
            claims = {k: v for k, v in nvidia.DEFAULT_POLICY["gpu"].items()}
            claims |= {"ueid": f"5{i}123", "hwmodel": "GH100 A01 GSP BROM", "secboot": True, "dbgstat": "disabled"}
            claims |= self.overrides.get("gpu", {})
            det[f"GPU-{i}"] = self.tok(claims)
        overall = {"iss": "https://nras.attestation.nvidia.com", "eat_nonce": nonce_hex, "x-nvidia-overall-att-result": True,
                   "submods": {k: ["DIGEST", ["SHA-256", hashlib.sha256(v.encode()).hexdigest()]] for k, v in det.items()}}
        overall |= self.overrides.get("overall", {})
        return [["JWT", self.tok(overall)], det]


def test_nvidia_verdict_pass_and_failures():
    nv = FakeNvidia()
    n = "ab" * 32
    ok = nvidia.appraise(nv(n, [{}]), nonce_hex=n, jwks=nv.jwks(), expect_gpus=1)
    assert ok.ok and ok.gpus[0]["hwmodel"].startswith("GH100"), ok.checks
    assert not nvidia.appraise(nv(n, [{}]), nonce_hex="cd" * 32, jwks=nv.jwks()).ok            # replayed verdict
    nv.overrides = {"gpu": {"measres": "fail"}}
    bad = nvidia.appraise(nv(n, [{}]), nonce_hex=n, jwks=nv.jwks())
    assert not bad.ok and any("measres" in c["detail"] for c in bad.checks)
    nv.overrides = {"overall": {"submods": {"GPU-0": ["DIGEST", ["SHA-256", "00" * 32]]}}}
    assert not nvidia.appraise(nv(n, [{}]), nonce_hex=n, jwks=nv.jwks()).ok                     # swapped GPU token
    other = FakeNvidia(ca_cn="Evil Attestation CA")
    assert not nvidia.appraise(other(n, [{}]), nonce_hex=n, jwks=other.jwks()).ok               # not NVIDIA's CA
    stranger = FakeNvidia()
    assert not nvidia.appraise(stranger(n, [{}]), nonce_hex=n, jwks=nv.jwks()).ok               # signed by an unknown key


# ---------------- end to end: agent bundle -> signed result ----------------

class FakeAmd:
    """Test AMD hierarchy: ARK (RSA-PSS) -> ASK -> VCEK (P-384) with real AMD extension OIDs."""

    def __init__(self, tmp: Path, chip=b"\x11" * 64, tcb=(3, 0, 8, 115)):
        self.ark_k = rsa.generate_private_key(65537, 2048)
        self.ask_k = rsa.generate_private_key(65537, 2048)
        self.vcek_k = ec.generate_private_key(ec.SECP384R1())
        ark = _cert(_name("ARK-Milan"), _name("ARK-Milan"), self.ark_k.public_key(), self.ark_k, None)
        ask = _cert(_name("SEV-Milan"), ark.subject, self.ask_k.public_key(), self.ark_k, None)
        bl, tee, snp_, uc = tcb
        exts = [x509.UnrecognizedExtension(x509.ObjectIdentifier(o), bytes([0x02, 0x01, v]))
                for o, v in ((snp.OID_TCB["bl"], bl), (snp.OID_TCB["tee"], tee), (snp.OID_TCB["snp"], snp_), (snp.OID_TCB["ucode"], uc))]
        exts.append(x509.UnrecognizedExtension(x509.ObjectIdentifier(snp.OID_HWID), bytes([0x04, 64]) + chip))
        self.vcek = _cert(_name("SEV-VCEK"), ask.subject, self.vcek_k.public_key(), self.ask_k, None, ca=False, exts=exts)
        self.roots = tmp / "roots"; self.roots.mkdir()
        (self.roots / "amd_Milan.pem").write_bytes(ask.public_bytes(serialization.Encoding.PEM) + ark.public_bytes(serialization.Encoding.PEM))
        self.chip, self.tcb = chip, bytes([bl, tee, 0, 0, 0, 0, snp_, uc])
        self.measurement = hashlib.sha384(b"gpuproof-agent-image-v1").digest()

    def report(self, report_data: bytes, policy=(1 << 17), measurement=None) -> bytes:
        r = bytearray(snp.REPORT_LEN)
        struct.pack_into("<I", r, 0x00, 2); struct.pack_into("<Q", r, 0x08, policy); struct.pack_into("<I", r, 0x34, 1)
        r[0x50:0x90] = report_data.ljust(64, b"\0"); r[0x90:0xC0] = measurement or self.measurement
        r[0x180:0x188] = self.tcb; r[0x1A0:0x1E0] = self.chip
        rr, ss = decode_dss_signature(self.vcek_k.sign(bytes(r[:snp.SIGNED_LEN]), ec.ECDSA(hashes.SHA384())))
        r[0x2A0:0x2A0 + 72] = rr.to_bytes(72, "little"); r[0x2E8:0x2E8 + 72] = ss.to_bytes(72, "little")
        return bytes(r)

    def cpu_fn(self, **kw):
        def f(report_data):
            return {"provider": "sev_guest", "report": base64.b64encode(self.report(report_data, **kw)).decode(),
                    "endorsement": base64.b64encode(self.vcek.public_bytes(serialization.Encoding.DER)).decode()}
        return f


@pytest.fixture
def world(tmp_path):
    from gpuproof.store import Store
    st = Store(tmp_path / "a.db"); core.init(st)
    amd, nv = FakeAmd(tmp_path), FakeNvidia()
    st.q("INSERT INTO approved_measurements VALUES(?,?,?,?,?)", (amd.measurement.hex(), "snp", "agent v1", None, time.time()))
    priv, pub = ak.new_keypair()
    key = {"private": priv, "public": pub, "agent_id": ak.agent_id_for(pub)}
    agent = {"agent_id": key["agent_id"], "public_key": pub}
    deps = core.Deps(jwks=nv.jwks(), nras=nv, snp_roots=amd.roots)
    gpu = {"arch": "HOPPER", "evidence_list": [{"evidence": "ZXY=", "certificate": "Y2VydA=="}]}
    return st, amd, nv, key, agent, deps, gpu, tmp_path


def run(world, **cpu_kw):
    st, amd, nv, key, agent, deps, gpu, tmp = world
    ch = core.issue_nonce(st, agent["agent_id"])
    b = ak.build_attestation(ch, key, gpu=gpu, cpu_fn=amd.cpu_fn(**cpu_kw))
    return b, core.appraise_bundle(b, agent=agent, store=st, data_dir=tmp, deps=deps)


def test_end_to_end_level4_and_signed_result(world):
    st, amd, nv, key, agent, deps, gpu, tmp = world
    b, res = run(world)
    assert res["level4"], [c for c in res["checks"] if c["status"] == "fail"]
    pub = core.public_key_b64(tmp)
    assert core.verify_result(res, pub)
    assert not core.verify_result(dict(res, level4=False), pub)                          # edited result
    assert not core.verify_result(res, pub, now=time.time() + 25 * 3600)                 # expired after 24h
    assert core.current(st, agent["agent_id"])["id"] == res["id"]
    # the same bundle again: nonce already used
    again = core.appraise_bundle(b, agent=agent, store=st, data_dir=tmp, deps=deps)
    assert not again["level4"] and any("replay" in c["detail"] for c in again["checks"])


def fails(res):
    return {c["check"] for c in res["checks"] if c["status"] == "fail"}


def test_unapproved_image_debug_and_wrong_binding_fail(world):
    _, res = run(world, measurement=b"\x99" * 48)
    assert not res["level4"] and "approved agent image" in fails(res)
    _, res = run(world, policy=(1 << 17) | (1 << 19))
    assert "debugging disabled" in fails(res)
    st, amd, nv, key, agent, deps, gpu, tmp = world
    ch = core.issue_nonce(st, agent["agent_id"])
    b = ak.build_attestation(ch, key, gpu=gpu, cpu_fn=amd.cpu_fn())
    b2 = ak.sign({k: v for k, v in b.items() if k != "sig"} | {"gpu": {"arch": "HOPPER", "evidence_list": [{"evidence": "b3RoZXI=", "certificate": "eA=="}]}}, key["private"])
    res = core.appraise_bundle(b2, agent=agent, store=st, data_dir=tmp, deps=deps)   # GPU evidence swapped after the CPU report
    assert "bound to this challenge" in fails(res)


def test_wrong_agent_key_and_missing_gpu_fail(world):
    st, amd, nv, key, agent, deps, gpu, tmp = world
    ch = core.issue_nonce(st, agent["agent_id"])
    mpriv, mpub = ak.new_keypair()
    mallory = {"private": mpriv, "public": mpub, "agent_id": agent["agent_id"]}
    res = core.appraise_bundle(ak.build_attestation(ch, mallory, gpu=gpu, cpu_fn=amd.cpu_fn()), agent=agent, store=st, data_dir=tmp, deps=deps)
    assert "signed by enrolled agent" in fails(res) and not res["level4"]
    ch = core.issue_nonce(st, agent["agent_id"])
    res = core.appraise_bundle(ak.build_attestation(ch, key, gpu={}, cpu_fn=amd.cpu_fn()), agent=agent, store=st, data_dir=tmp, deps=deps)
    assert "GPU in confidential mode" in fails(res)


def test_expired_nonce_rejected(world):
    st, amd, nv, key, agent, deps, gpu, tmp = world
    ch = core.issue_nonce(st, agent["agent_id"])
    st.q("UPDATE attest_nonces SET expires=? WHERE nonce=?", (time.time() - 1, ch["nonce"]))
    res = core.appraise_bundle(ak.build_attestation(ch, key, gpu=gpu, cpu_fn=amd.cpu_fn()), agent=agent, store=st, data_dir=tmp, deps=deps)
    assert "fresh one-time challenge" in fails(res)


def test_auxblob_cert_table_parser():
    cert = b"DER-VCEK-BYTES"
    guid = uuid.UUID("63da758d-e664-4564-adc5-f4b93be8accd").bytes_le
    table = guid + struct.pack("<II", 48, len(cert)) + b"\0" * 24
    assert ak.snp_endorsement_from_auxblob(table + cert) == cert
