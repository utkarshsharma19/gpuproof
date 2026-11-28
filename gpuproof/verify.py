"""Verification layer: how much can a buyer trust a GPU's telemetry?

Level 0  uploaded by the owner, unsigned
Level 1  signed by an enrolled agent, hash chain intact, collected live
Level 2  level 1 + consistency checks pass (counters, physics, cadence, model)
Level 3  level 2 + a GPU challenge test passed in the last 30 days on a matching device

Honest limits are stated in the UI: an owner with root can still feed the agent fake
numbers; levels 2 and 3 make that harder and costlier, not impossible.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import statistics
import time
from pathlib import Path

from .agentkit import ZERO, agent_id_for, challenge_matrices, entry_hash, result_digest, verify_sig
from .ingest.model import ParseResult

CHALLENGE_N = 2048
CHALLENGE_TTL = 3600
CHALLENGE_VALID_DAYS = 30
LIVE_SOURCES = {"nvidia-smi-csv", "dcgm-exporter", "sflow"}

# FP32 (non-tensor) peak TFLOPS, public spec sheets. A measured matmul must land in a plausible band.
FP32_PEAK = {"T4": 8.1, "P100": 9.3, "V100": 15.7, "A10": 31.2, "A100": 19.5, "L4": 30.3, "L40S": 91.6,
             "H100": 67.0, "4090": 82.6, "3090": 35.6, "6000 Ada": 91.1}
# Typical board power limits (W): a claimed model far outside its range is suspicious.
POWER_LIMIT = {"T4": (60, 75), "A10": (130, 160), "L4": (65, 80), "A100": (230, 420), "H100": (290, 720),
               "4090": (400, 600), "L40S": (300, 360), "V100": (240, 310), "P100": (230, 260)}


def _key(model: str, table: dict):
    m = model.upper().replace("NVIDIA", "").replace("TESLA", "")
    for k in sorted(table, key=len, reverse=True):
        if k.upper() in m:
            return k
    return None


# ---------------- level 1: signatures and chain ----------------

def verify_chain(lines: list[str], public_b64: str, *, expect_seq: int, expect_prev: str) -> dict:
    """Check every batch. Returns per-batch results; ok only if all pass."""
    aid = agent_id_for(public_b64)
    seq, prev = expect_seq, expect_prev
    rows, good = [], []
    for i, line in enumerate(l for l in lines if l.strip()):
        problems = []
        try:
            b = json.loads(line)
        except ValueError:
            rows.append({"index": i, "ok": False, "problems": ["not JSON"]})
            continue
        if b.get("agent_id") != aid:
            problems.append("signed by a different agent")
        if not verify_sig(b, public_b64):
            problems.append("signature does not match: batch was edited or forged")
        if hashlib.sha256(str(b.get("payload", "")).encode()).hexdigest() != b.get("payload_sha256"):
            problems.append("payload hash mismatch")
        if b.get("seq") != seq + 1:
            problems.append(f"expected batch #{seq + 1}, got #{b.get('seq')} (missing, reordered or replayed)")
        if b.get("prev") != prev:
            problems.append("chain broken: previous-batch hash does not match")
        ok = not problems
        rows.append({"index": i, "seq": b.get("seq"), "created": b.get("created"), "source": b.get("source"),
                     "live": bool(b.get("live")), "ok": ok, "problems": problems})
        if ok:
            good.append(b)
            seq, prev = b["seq"], entry_hash(b)
        else:
            break  # everything after a broken link is untrusted
    ok = bool(rows) and all(r["ok"] for r in rows) and len(rows) == len([l for l in lines if l.strip()])
    return {"ok": ok, "batches": rows, "accepted": good, "last_seq": seq, "last_hash": prev,
            "live": bool(good) and all(b.get("live") and b.get("source") in LIVE_SOURCES for b in good)}


# ---------------- level 2: consistency ----------------

def consistency_checks(results: list[ParseResult], model: str, batches: list[dict] | None = None) -> list[dict]:
    checks = []

    def add(name, status, detail):
        checks.append({"check": name, "status": status, "detail": detail})

    samples = [s for r in results for s in r.samples]
    by_gpu: dict[str, list] = {}
    for s in samples:
        by_gpu.setdefault(s.gpu, []).append(s)
    if not samples:
        add("has samples", "fail", "No telemetry samples.")
        return checks

    # counters never go backwards
    back = []
    for g, ss in by_gpu.items():
        ss.sort(key=lambda s: s.t)
        for k in ("ecc_corr_total", "ecc_uncorr_total", "remapped_rows_total", "pcie_replay_total"):
            xs = [s.metrics[k] for s in ss if k in s.metrics]
            if any(b < a for a, b in zip(xs, xs[1:])):
                back.append(k)
    add("counters only go up", "fail" if back else "pass",
        f"Went backwards: {', '.join(sorted(set(back)))}. Counters reset only on reboot." if back else "Error counters never decrease.")

    # physical ranges
    bad = []
    for s in samples:
        m = s.metrics
        if not 0 <= m.get("temp_c", 50) <= 110: bad.append(f"temp {m['temp_c']}")
        if not 0 <= m.get("util_pct", 50) <= 100: bad.append(f"util {m['util_pct']}")
        if not 0 <= m.get("power_w", 100) <= 1500: bad.append(f"power {m['power_w']}")
        if "power_w" in m and "power_limit_w" in m and m["power_w"] > m["power_limit_w"] * 1.15:
            bad.append(f"power {m['power_w']} W over limit {m['power_limit_w']} W")
    add("values in physical range", "fail" if bad else "pass",
        f"{len(bad)} impossible value(s), e.g. {bad[0]}." if bad else "All values are physically possible.")

    # flat lines look generated. An idle card can hold one temperature for minutes, but its
    # power reading still jitters; both perfectly flat is not what real sensors do.
    flat = set()
    for g, ss in by_gpu.items():
        if len(ss) >= 20:
            for k in ("temp_c", "power_w"):
                xs = [s.metrics[k] for s in ss if k in s.metrics]
                if len(xs) >= 20 and len(set(xs)) <= 1:
                    flat.add(k)
    status = "fail" if flat == {"temp_c", "power_w"} else "warn" if flat else "pass"
    add("signal looks natural", status,
        "Temperature and power never changed over 20+ samples. Real sensors drift." if status == "fail"
        else f"{', '.join(sorted(flat))} stayed constant (normal for an idle card; run a load for a stronger check)."
        if flat else "Sensor values vary naturally.")

    # physics: busy GPU must draw power; hotter when drawing more
    phys = "pass"; detail = "Power, load and temperature move together."
    pairs = [(s.metrics["util_pct"], s.metrics["power_w"], s.metrics.get("power_limit_w")) for s in samples
             if "util_pct" in s.metrics and "power_w" in s.metrics]
    busy = [(u, p, lim) for u, p, lim in pairs if u >= 90 and lim]
    if busy and sum(p < 0.25 * lim for _, p, lim in busy) > len(busy) / 2:
        phys, detail = "warn", "GPU reports 90%+ load while drawing under 25% of its power limit."
    tp = [(s.metrics["temp_c"], s.metrics["power_w"]) for s in samples if "temp_c" in s.metrics and "power_w" in s.metrics]
    if len(tp) >= 10 and len({t for t, _ in tp}) > 1 and len({p for _, p in tp}) > 1:
        r = statistics.correlation([t for t, _ in tp], [p for _, p in tp])
        if r < -0.3:
            phys, detail = "warn", f"Temperature falls as power rises (correlation {r:.2f}); real cards heat up."
    add("physics agree", phys, detail)

    # time: strictly increasing, regular cadence, inside the signed batch window
    tbad = []
    for g, ss in by_gpu.items():
        ts = [s.t for s in ss]
        if any(b <= a for a, b in zip(ts, ts[1:])):
            tbad.append("timestamps repeat or go backwards")
        gaps = [(b - a).total_seconds() for a, b in zip(ts, ts[1:]) if b > a]
        if len(gaps) >= 5:
            med = statistics.median(gaps)
            if med > 0 and sum(g > 10 * med for g in gaps) > len(gaps) * 0.2:
                tbad.append("many long gaps in sampling")
    if batches:
        from datetime import timedelta
        from .ingest.parsers.common import parse_time
        offset = timedelta(seconds=int(batches[-1].get("utc_offset") or 0))
        last = max(s.t for s in samples) - offset   # sample clock is local; batch time is UTC
        made = max((parse_time(b.get("created")) for b in batches if b.get("created")), default=None)
        if made and (last - made.replace(tzinfo=None)).total_seconds() > 120:
            tbad.append("samples are dated after the batch was signed")
    add("timing is consistent", "fail" if tbad else "pass", "; ".join(sorted(set(tbad))) if tbad else "Samples are in order and on a steady cadence.")

    # model vs power limit
    k = _key(model, POWER_LIMIT)
    lims = [s.metrics["power_limit_w"] for s in samples if "power_limit_w" in s.metrics]
    if k and lims:
        lo, hi = POWER_LIMIT[k]
        lim = max(lims)
        ok = lo * 0.6 <= lim <= hi * 1.1
        add("model matches power limit", "pass" if ok else "fail",
            f"{model}: power limit {lim:.0f} W {'fits' if ok else 'does not fit'} the usual {lo}-{hi} W.")
    else:
        add("model matches power limit", "warn", "Model or power limit unknown; not checked.")
    return checks


# ---------------- level 3: challenges ----------------

def _secret(data_dir: Path) -> bytes:
    env = os.environ.get("GPUPROOF_SERVER_SECRET")
    if env:
        return hashlib.sha256(env.encode()).digest()   # any random string from the host's secret store
    f = data_dir / "server_secret"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(secrets.token_bytes(32))
        os.chmod(f, 0o600)
    return f.read_bytes()


def _mac(ch: dict, key: bytes) -> str:
    body = json.dumps({k: v for k, v in ch.items() if k != "mac"}, sort_keys=True, separators=(",", ":"))
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


def issue_challenge(agent_id: str, data_dir: Path, n: int = CHALLENGE_N) -> dict:
    now = time.time()
    ch = {"challenge_id": "chl-" + secrets.token_hex(6), "agent_id": agent_id, "nonce": secrets.token_hex(16),
          "n": n, "issued": now, "expires": now + CHALLENGE_TTL}
    return {**ch, "mac": _mac(ch, _secret(data_dir))}


def verify_challenge(res: dict, public_b64: str, model: str, data_dir: Path, now: float | None = None) -> dict:
    now = now or time.time()
    ch = res.get("challenge") or {}
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "status": "pass" if ok else "fail", "detail": detail})

    add("issued by GPUProof", hmac.compare_digest(_mac(ch, _secret(data_dir)), str(ch.get("mac", ""))),
        "Challenge carries a valid server MAC.")
    add("signed by this agent", verify_sig(res, public_b64) and res.get("agent_id") == agent_id_for(public_b64) == ch.get("agent_id"),
        "Result is signed by the enrolled agent key.")
    add("answered in time", now <= float(ch.get("expires", 0)),
        f"Submitted {'within' if now <= float(ch.get('expires', 0)) else 'after'} the {CHALLENGE_TTL // 60}-minute window.")
    try:
        a, b = challenge_matrices(ch["nonce"], int(ch["n"]))
        correct = result_digest(a @ b) == res.get("digest")
    except Exception:
        correct = False
    add("correct answer", correct, "The matrix result matches the server's own computation." if correct else "Wrong result: the work was not done, or the memory corrupted it.")
    dev = res.get("device") or {}
    add("ran on a GPU", dev.get("backend") == "cuda", f"Backend: {dev.get('backend')} ({dev.get('name')}).")
    claimed, seen = _key(model, FP32_PEAK), _key(str(dev.get("name", "")), FP32_PEAK)
    add("device matches listing", bool(claimed) and claimed == seen, f"Listing says {model}; the agent saw {dev.get('name')}.")
    tf = float(res.get("tflops") or 0)
    if seen:
        peak = FP32_PEAK[seen]
        add("speed fits the model", 0.25 * peak <= tf <= 1.2 * peak,
            f"{tf} TFLOPS measured vs {peak} peak FP32 (timing is reported by the agent).")
    ok = all(c["status"] == "pass" for c in checks)
    return {"ok": ok, "checks": checks, "tflops": tf, "device": dev, "time": now, "challenge_id": ch.get("challenge_id")}


def level(sig_ok: bool, live: bool, checks: list[dict] | None, challenge: dict | None, now: float | None = None) -> int:
    now = now or time.time()
    if not (sig_ok and live):
        return 0
    if not checks or any(c["status"] == "fail" for c in checks):
        return 1
    if challenge and challenge.get("ok") and now - challenge.get("time", 0) <= CHALLENGE_VALID_DAYS * 86400:
        return 3
    return 2


LEVEL_TEXT = {
    0: "Uploaded by the owner. Not signed.",
    1: "Signed by an enrolled agent. Nothing was edited or dropped after collection.",
    2: "Signed, and the numbers pass consistency checks.",
    3: "Signed, consistent, and the GPU passed a live challenge test.",
    4: "Hardware-attested: the agent runs in a verified confidential VM next to a verified NVIDIA GPU.",
}
