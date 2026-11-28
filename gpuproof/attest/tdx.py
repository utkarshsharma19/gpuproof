"""Intel TDX quote verification with dcap-qvl (MIT), using collateral from Intel's own PCS.

Trust: Intel SGX/TDX root CA (embedded in dcap-qvl) -> PCK chain inside the quote, plus Intel-signed
TCB info, QE identity and CRLs. We never use a third-party PCCS mirror.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import dcap_qvl

ACCEPTED_STATUS = {"UpToDate"}          # safest default; anything else is reported and rejected
TD_DEBUG_BIT = 0                        # TD_ATTRIBUTES bit 0: TUD.DEBUG


@dataclass
class TdxResult:
    ok: bool
    checks: list[dict] = field(default_factory=list)
    td: dict | None = None
    status: str | None = None

    def add(self, name: str, ok: bool, detail: str):
        self.checks.append({"check": name, "status": "pass" if ok else "fail", "detail": detail})
        if not ok:
            self.ok = False


_COLLATERAL_CACHE: dict[str, tuple[float, object]] = {}


def intel_collateral(raw_quote: bytes, ttl: float = 3600):
    """Collateral straight from Intel PCS, cached per platform family (FMSPC) for an hour."""
    fmspc = dcap_qvl.parse_quote(raw_quote).fmspc
    key = fmspc if isinstance(fmspc, str) else str(fmspc)
    hit = _COLLATERAL_CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    col = dcap_qvl.get_collateral_from_pcs(raw_quote)
    _COLLATERAL_CACHE[key] = (time.time(), col)
    return col


def verify_quote(raw: bytes, *, collateral=None, expected_report_data: bytes | None = None,
                 allowed_measurements: set[str] | None = None, now: int | None = None,
                 accepted_status: set[str] = ACCEPTED_STATUS) -> TdxResult:
    res = TdxResult(ok=True)
    try:
        q = dcap_qvl.parse_quote(raw)
        if not q.is_tdx():
            res.add("quote type", False, "This is an SGX quote, not a TDX quote.")
            return res
        col = collateral if collateral is not None else intel_collateral(raw)
        vr = dcap_qvl.verify(raw, col, int(now or time.time()))
    except Exception as e:  # dcap-qvl raises ValueError with the precise reason
        res.add("Intel quote signature and collateral", False, str(e).splitlines()[0][:300])
        return res
    res.status = vr.status
    res.add("Intel quote signature and collateral", True, "Quote signed by an Intel-certified quoting enclave; collateral from Intel PCS.")
    res.add("platform up to date", vr.status in accepted_status,
            f"TCB status {vr.status}" + (f", advisories {', '.join(vr.advisory_ids)}" if vr.advisory_ids else ""))
    body = json.loads(vr.to_json())["report"]
    td = next(iter(body.values()))
    res.td = td
    attrs = int.from_bytes(bytes.fromhex(td["td_attributes"]), "little")
    res.add("debugging disabled", not (attrs >> TD_DEBUG_BIT & 1),
            "TD is not debuggable." if not (attrs >> TD_DEBUG_BIT & 1) else "TD is DEBUGGABLE: the host can read its memory.")
    if expected_report_data is not None:
        ok = bytes.fromhex(td["report_data"]) == expected_report_data.ljust(64, b"\0")
        res.add("bound to this challenge", ok, "Report data equals our nonce/key/GPU binding." if ok
                else "Report data does not match: wrong nonce, wrong key, or replayed quote.")
    if allowed_measurements is not None:
        m = measurement_id(td)
        res.add("approved agent image", m in allowed_measurements,
                f"MRTD+RTMR0-2 {m[:24]}… {'is' if m in allowed_measurements else 'is NOT'} an approved GPUProof agent build")
    return res


def measurement_id(td: dict) -> str:
    """One stable id for the image: MRTD (firmware) and RTMR0-2 (boot chain, kernel, cmdline)."""
    return "tdx:" + ":".join(td[k] for k in ("mr_td", "rt_mr0", "rt_mr1", "rt_mr2"))
