"""AMD SEV-SNP attestation report verification.

Trust: AMD root keys (ARK) pinned in gpuproof/attest/roots, fingerprints checked below.
Chain: ARK (self-signed, RSA-PSS) -> ASK or ASVK -> VCEK or VLEK (P-384 key that signs reports).

Report layout (1184 bytes) per AMD SEV-SNP ABI, cross-checked against google/go-sev-guest
abi.go and virtee/sev: signature over bytes 0x000-0x29F, ECDSA P-384 / SHA-384, r and s are
72-byte little-endian fields at 0x2A0 and 0x2E8 (low 48 bytes meaningful).
"""
from __future__ import annotations

import hashlib
import struct
import warnings
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

ROOTS = Path(__file__).resolve().parent / "roots"
REPORT_LEN = 0x4A0
SIGNED_LEN = 0x2A0
KDS = "https://kdsintf.amd.com"
PRODUCTS = ("Milan", "Genoa", "Turin")

# SHA-256 of each pinned ARK certificate (DER), from https://kdsintf.amd.com/vcek/v1/{product}/cert_chain
# fetched 2026-11-28. If the file on disk is swapped, loading fails closed.
ARK_FINGERPRINTS = {
    "Milan": "69d063b45344d26a2e94e1f4210de49ef555308287d4c174445c95639a540bcd",
    "Genoa": "4c6598d19c18719c5dfd4a7d335f674e5bfe1d8f800cea2cf270c10d103db2f1",
    "Turin": "1f084161a44bb6d93778a904877d4819cafa5d05ef4193b2ded9dd9c73dd3f6a",
}

OID_TCB = {"bl": "1.3.6.1.4.1.3704.1.3.1", "tee": "1.3.6.1.4.1.3704.1.3.2", "snp": "1.3.6.1.4.1.3704.1.3.3",
           "ucode": "1.3.6.1.4.1.3704.1.3.8", "fmc": "1.3.6.1.4.1.3704.1.3.9"}
OID_HWID = "1.3.6.1.4.1.3704.1.4"
OID_PRODUCT = "1.3.6.1.4.1.3704.1.2"

POLICY_DEBUG_BIT = 19
POLICY_RESERVED_MBO_BIT = 17


class SnpError(ValueError):
    pass


@dataclass
class SnpReport:
    raw: bytes
    version: int
    guest_svn: int
    policy: int
    family_id: bytes
    image_id: bytes
    vmpl: int
    sig_algo: int
    current_tcb: bytes
    platform_info: int
    signer_info: int
    report_data: bytes
    measurement: bytes
    host_data: bytes
    id_key_digest: bytes
    author_key_digest: bytes
    report_id: bytes
    reported_tcb: bytes
    cpuid: tuple[int, int, int] | None
    chip_id: bytes
    committed_tcb: bytes
    launch_tcb: bytes
    sig_r: int
    sig_s: int

    @property
    def signing_key(self) -> str:
        return {0: "VCEK", 1: "VLEK"}.get((self.signer_info >> 2) & 0x7, "unknown")

    @property
    def debug_allowed(self) -> bool:
        return bool(self.policy >> POLICY_DEBUG_BIT & 1)


def parse_report(raw: bytes) -> SnpReport:
    if len(raw) != REPORT_LEN:
        raise SnpError(f"SNP report must be {REPORT_LEN} bytes, got {len(raw)}")
    u32 = lambda o: struct.unpack_from("<I", raw, o)[0]
    u64 = lambda o: struct.unpack_from("<Q", raw, o)[0]
    version = u32(0x00)
    sig = raw[0x2A0:0x2A0 + 512]
    return SnpReport(
        raw=raw, version=version, guest_svn=u32(0x04), policy=u64(0x08), family_id=raw[0x10:0x20],
        image_id=raw[0x20:0x30], vmpl=u32(0x30), sig_algo=u32(0x34), current_tcb=raw[0x38:0x40],
        platform_info=u64(0x40), signer_info=u32(0x48), report_data=raw[0x50:0x90], measurement=raw[0x90:0xC0],
        host_data=raw[0xC0:0xE0], id_key_digest=raw[0xE0:0x110], author_key_digest=raw[0x110:0x140],
        report_id=raw[0x140:0x160], reported_tcb=raw[0x180:0x188],
        cpuid=(raw[0x188], raw[0x189], raw[0x18A]) if version >= 3 else None,
        chip_id=raw[0x1A0:0x1E0], committed_tcb=raw[0x1E0:0x1E8], launch_tcb=raw[0x1F0:0x1F8],
        sig_r=int.from_bytes(sig[0:48], "little"), sig_s=int.from_bytes(sig[72:120], "little"))


def tcb_parts(tcb: bytes, product: str) -> dict[str, int]:
    """Milan/Genoa: bl=0 tee=1 snp=6 ucode=7. Turin: fmc=0 bl=1 tee=2 snp=3 ucode=7 (go-sev-guest kds.go)."""
    if product == "Turin":
        return {"fmc": tcb[0], "bl": tcb[1], "tee": tcb[2], "snp": tcb[3], "ucode": tcb[7]}
    return {"bl": tcb[0], "tee": tcb[1], "snp": tcb[6], "ucode": tcb[7]}


def product_from_cpuid(cpuid: tuple[int, int, int] | None) -> str | None:
    """Family 0x19 model 0x0x = Milan, 0x1x = Genoa; family 0x1A = Turin."""
    if not cpuid:
        return None
    fam, model, _ = cpuid
    if fam == 0x19:
        return "Milan" if model < 0x10 else "Genoa"
    if fam == 0x1A:
        return "Turin"
    return None


# ---------------- certificates ----------------

def _verify_cert(child: x509.Certificate, parent: x509.Certificate) -> None:
    key = parent.public_key()
    if isinstance(key, rsa.RSAPublicKey):
        pad = child.signature_algorithm_parameters
        if not isinstance(pad, (padding.PSS, padding.PKCS1v15)):
            raise SnpError("unexpected certificate signature padding")
        key.verify(child.signature, child.tbs_certificate_bytes, pad, child.signature_hash_algorithm)
    elif isinstance(key, ec.EllipticCurvePublicKey):
        key.verify(child.signature, child.tbs_certificate_bytes, ec.ECDSA(child.signature_hash_algorithm))
    else:
        raise SnpError("unsupported issuer key type")


def _in_validity(c: x509.Certificate, now: datetime) -> bool:
    return c.not_valid_before_utc <= now <= c.not_valid_after_utc


_ROOT_CACHE: dict[str, tuple[x509.Certificate, x509.Certificate]] = {}


def load_root_chain(product: str, roots_dir: Path = ROOTS) -> tuple[x509.Certificate, x509.Certificate]:
    """(ASK, ARK) for a product, from the pinned PEM. The ARK must be self-signed and match its pin."""
    key = f"{roots_dir}:{product}"
    if key not in _ROOT_CACHE:
        certs = x509.load_pem_x509_certificates((roots_dir / f"amd_{product}.pem").read_bytes())
        if len(certs) != 2:
            raise SnpError(f"pinned chain for {product} must hold ASK then ARK")
        ask, ark = certs
        fp = ark.fingerprint(hashes.SHA256()).hex()
        pin = ARK_FINGERPRINTS.get(product)
        if roots_dir == ROOTS and pin and fp != pin:
            raise SnpError(f"pinned AMD ARK for {product} does not match its fingerprint")
        _verify_cert(ark, ark)
        _verify_cert(ask, ark)
        _ROOT_CACHE[key] = (ask, ark)
    return _ROOT_CACHE[key]


def _ext(cert: x509.Certificate, oid: str):
    try:
        return cert.extensions.get_extension_for_oid(x509.ObjectIdentifier(oid)).value.value
    except x509.ExtensionNotFound:
        return None


def _der_int(b: bytes) -> int:
    if not b or b[0] != 0x02:
        raise SnpError("VCEK TCB extension is not a DER INTEGER")
    ln = b[1]
    return int.from_bytes(b[2:2 + ln], "big")


def _der_octets(b: bytes) -> bytes:
    if b and b[0] == 0x04 and len(b) >= 2 and b[1] + 2 == len(b):
        return b[2:]
    return b


def endorsement_info(cert: x509.Certificate) -> dict:
    out = {"tcb": {k: _der_int(v) for k, oid in OID_TCB.items() if (v := _ext(cert, oid)) is not None}}
    hw = _ext(cert, OID_HWID)
    out["hwid"] = _der_octets(hw) if hw is not None else None
    pn = _ext(cert, OID_PRODUCT)
    out["product"] = pn[2:].decode(errors="replace") if pn and pn[0] == 0x16 else None
    return out


def find_product(vcek: x509.Certificate, roots_dir: Path = ROOTS) -> str:
    """Which pinned AMD chain signed this endorsement key."""
    for p in PRODUCTS:
        try:
            ask, _ = load_root_chain(p, roots_dir)
            _verify_cert(vcek, ask)
            return p
        except (InvalidSignature, SnpError, FileNotFoundError, ValueError):
            continue
    raise SnpError("endorsement key is not signed by any pinned AMD chain")


def kds_vcek_url(report: SnpReport, product: str) -> str:
    hwid = report.chip_id[:8] if product == "Turin" else report.chip_id
    t = tcb_parts(report.reported_tcb, product)
    q = f"blSPL={t['bl']:02d}&teeSPL={t['tee']:02d}&snpSPL={t['snp']:02d}&ucodeSPL={t['ucode']:02d}"
    if product == "Turin":
        q = f"fmcSPL={t['fmc']:02d}&" + q
    return f"{KDS}/vcek/v1/{product}/{hwid.hex()}?{q}"


def fetch_vcek(report: SnpReport, product: str, cache_dir: Path | None) -> x509.Certificate:
    """Fetch from AMD KDS once, then cache by URL (KDS rate-limits)."""
    url = kds_vcek_url(report, product)
    f = cache_dir / ("vcek_" + hashlib.sha256(url.encode()).hexdigest()[:32] + ".der") if cache_dir else None
    if f and f.exists():
        return x509.load_der_x509_certificate(f.read_bytes())
    with urllib.request.urlopen(url, timeout=20) as r:  # nosec - fixed AMD host
        der = r.read()
    cert = x509.load_der_x509_certificate(der)
    if f:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(der)
    return cert


# ---------------- verification ----------------

@dataclass
class SnpResult:
    ok: bool
    checks: list[dict] = field(default_factory=list)
    report: SnpReport | None = None
    product: str | None = None

    def add(self, name: str, ok: bool, detail: str):
        self.checks.append({"check": name, "status": "pass" if ok else "fail", "detail": detail})
        if not ok:
            self.ok = False


def verify_report(raw: bytes, *, endorsement_der: bytes | None = None, expected_report_data: bytes | None = None,
                  allowed_measurements: set[str] | None = None, expected_vmpl: int | None = 0,
                  allow_debug: bool = False, now: datetime | None = None, roots_dir: Path = ROOTS,
                  cache_dir: Path | None = None, fetch: bool = True) -> SnpResult:
    now = now or datetime.now(timezone.utc)
    res = SnpResult(ok=True)
    try:
        rep = parse_report(raw)
    except SnpError as e:
        res.add("report format", False, str(e))
        return res
    res.report = rep
    res.add("report format", 2 <= rep.version <= 5 and rep.sig_algo == 1,
            f"version {rep.version}, signature algorithm {rep.sig_algo} (1 = ECDSA P-384/SHA-384)")

    # endorsement key: supplied by the guest (extended report / auxblob) or fetched from AMD
    try:
        if endorsement_der:
            with warnings.catch_warnings():  # AMD VCEKs carry serial numbers RFC 5280 dislikes
                warnings.simplefilter("ignore")
                vcek = x509.load_der_x509_certificate(endorsement_der)
        elif fetch and rep.signing_key == "VCEK":
            product = product_from_cpuid(rep.cpuid)
            if not product:
                raise SnpError("report has no CPUID; send the VCEK with the evidence")
            vcek = fetch_vcek(rep, product, cache_dir)
        else:
            raise SnpError(f"no {rep.signing_key} certificate supplied")
        product = find_product(vcek, roots_dir)
        res.product = product
        ask, ark = load_root_chain(product, roots_dir)
    except (SnpError, ValueError, OSError) as e:
        res.add("AMD certificate chain", False, str(e))
        return res
    times_ok = all(_in_validity(c, now) for c in (vcek, ask, ark))
    res.add("AMD certificate chain", times_ok,
            f"{rep.signing_key} signed by pinned AMD {product} chain" + ("" if times_ok else "; a certificate is expired or not yet valid"))

    # report signature
    try:
        pub = vcek.public_key()
        if not isinstance(pub, ec.EllipticCurvePublicKey) or pub.curve.name != "secp384r1":
            raise SnpError("endorsement key is not P-384")
        pub.verify(encode_dss_signature(rep.sig_r, rep.sig_s), raw[:SIGNED_LEN], ec.ECDSA(hashes.SHA384()))
        res.add("report signature", True, "Signed by the AMD security processor of this chip.")
    except (InvalidSignature, SnpError) as e:
        res.add("report signature", False, f"Signature does not verify: {e or 'invalid'}")

    # endorsement key must describe this chip at this firmware level
    info = endorsement_info(vcek)
    parts = tcb_parts(rep.reported_tcb, product)
    tcb_ok = all(info["tcb"].get(k) == v for k, v in parts.items() if k in info["tcb"]) and bool(info["tcb"])
    res.add("firmware level matches certificate", tcb_ok, f"report TCB {parts}, certificate TCB {info['tcb']}")
    if rep.signing_key == "VCEK":
        hw = info["hwid"] or b""
        chip_ok = bool(hw) and (hw == rep.chip_id or (len(hw) == 8 and hw == rep.chip_id[:8]))
        res.add("chip id matches certificate", chip_ok, f"chip {rep.chip_id[:8].hex()}…")

    res.add("debugging disabled", allow_debug or not rep.debug_allowed,
            "Guest policy forbids debugging." if not rep.debug_allowed else "Guest policy ALLOWS debugging: memory could be read by the host.")
    if expected_vmpl is not None:
        res.add("privilege level", rep.vmpl == expected_vmpl, f"report requested at VMPL{rep.vmpl}, expected VMPL{expected_vmpl}")
    if expected_report_data is not None:
        res.add("bound to this challenge", rep.report_data == expected_report_data.ljust(64, b"\0"),
                "Report data equals our nonce/key/GPU binding." if rep.report_data == expected_report_data.ljust(64, b"\0")
                else "Report data does not match: wrong nonce, wrong key, or replayed report.")
    if allowed_measurements is not None:
        m = rep.measurement.hex()
        res.add("approved agent image", m in allowed_measurements,
                f"launch measurement {m[:24]}… {'is' if m in allowed_measurements else 'is NOT'} an approved GPUProof agent build")
    return res
