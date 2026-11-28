"""Verification layer: signatures, chain, consistency, challenges, levels."""
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from gpuproof import agentkit as ak
from gpuproof.ingest import parse_any
from gpuproof.verify import (ZERO, consistency_checks, issue_challenge, level, verify_challenge, verify_chain)


def csv_rows(start, n, *, name="Tesla T4", temp=lambda i: 60 + (i % 7), power=lambda i: 40 + (i % 9) * 3,
             util=lambda i: 50 + (i % 5) * 10, limit=70, ecc=lambda i: i // 10, header=True):
    lines = ["timestamp, name, uuid, temperature.gpu, power.draw [W], power.limit [W], utilization.gpu [%], ecc.errors.corrected.volatile.total"] if header else []
    for i in range(n):
        t = (start + timedelta(seconds=30 * i)).strftime("%Y/%m/%d %H:%M:%S.000")
        lines.append(f"{t}, {name}, GPU-1, {temp(i)}, {power(i):.2f} W, {limit:.2f} W, {util(i)} %, {ecc(i)}")
    return "\n".join(lines) + "\n"


@pytest.fixture
def keys():
    return ak.new_keypair()


def chain(keys, payloads, start_seq=0, prev=ZERO, live=True, source="nvidia-smi-csv"):
    priv, pub = keys
    out = []
    for p in payloads:
        b = ak.make_batch(private_b64=priv, public_b64=pub, seq=start_seq + 1, prev=prev, source=source, payload=p, live=live)
        out.append(json.dumps(b))
        start_seq, prev = b["seq"], ak.entry_hash(b)
    return out


T0 = datetime(2026, 11, 28, 10, 0)


def test_valid_chain(keys):
    lines = chain(keys, [csv_rows(T0, 10), csv_rows(T0 + timedelta(minutes=5), 10)])
    r = verify_chain(lines, keys[1], expect_seq=0, expect_prev=ZERO)
    assert r["ok"] and r["live"] and r["last_seq"] == 2


def test_edited_number_breaks_signature(keys):
    lines = chain(keys, [csv_rows(T0, 10), csv_rows(T0 + timedelta(minutes=5), 10)])
    b = json.loads(lines[1]); b["payload"] = b["payload"].replace(", 61,", ", 99,", 1)
    b["payload_sha256"] = __import__("hashlib").sha256(b["payload"].encode()).hexdigest()  # attacker fixes the hash too
    lines[1] = json.dumps(b)
    r = verify_chain(lines, keys[1], expect_seq=0, expect_prev=ZERO)
    assert not r["ok"] and "signature" in r["batches"][1]["problems"][0] and len(r["accepted"]) == 1


def test_dropped_batch_and_replay_detected(keys):
    lines = chain(keys, [csv_rows(T0, 5), csv_rows(T0, 5), csv_rows(T0, 5)])
    r = verify_chain([lines[0], lines[2]], keys[1], expect_seq=0, expect_prev=ZERO)
    assert not r["ok"] and any("expected batch #2" in p for p in r["batches"][1]["problems"])
    r = verify_chain(lines[:1], keys[1], expect_seq=3, expect_prev="x" * 64)  # old batch uploaded again
    assert not r["ok"]


def test_wrong_key_rejected(keys):
    lines = chain(keys, [csv_rows(T0, 5)])
    other = ak.new_keypair()
    assert not verify_chain(lines, other[1], expect_seq=0, expect_prev=ZERO)["ok"]


def test_file_replay_is_not_live(keys):
    lines = chain(keys, [csv_rows(T0, 5)], live=False)
    r = verify_chain(lines, keys[1], expect_seq=0, expect_prev=ZERO)
    assert r["ok"] and not r["live"] and level(True, r["live"], [], None) == 0


def status(checks, name):
    return next(c["status"] for c in checks if c["check"] == name)


def test_consistency_passes_real_looking_data():
    c = consistency_checks([parse_any(csv_rows(T0, 40))], "Tesla T4")
    assert all(x["status"] == "pass" for x in c), c


def test_consistency_catches_fakes():
    assert status(consistency_checks([parse_any(csv_rows(T0, 30, ecc=lambda i: 30 - i))], "Tesla T4"), "counters only go up") == "fail"
    assert status(consistency_checks([parse_any(csv_rows(T0, 30, temp=lambda i: 65, power=lambda i: 50))], "Tesla T4"), "signal looks natural") == "fail"
    assert status(consistency_checks([parse_any(csv_rows(T0, 30, temp=lambda i: 38))], "Tesla T4"), "signal looks natural") == "warn"
    assert status(consistency_checks([parse_any(csv_rows(T0, 30, temp=lambda i: 140))], "Tesla T4"), "values in physical range") == "fail"
    assert status(consistency_checks([parse_any(csv_rows(T0, 30, name="NVIDIA H100 80GB HBM3"))], "NVIDIA H100 80GB HBM3"), "model matches power limit") == "fail"
    assert status(consistency_checks([parse_any(csv_rows(T0, 30, util=lambda i: 99, power=lambda i: 5 + i % 3))], "Tesla T4"), "physics agree") == "warn"


def test_challenge_cpu_answer_correct_but_not_gpu(keys, tmp_path):
    priv, pub = keys
    ch = issue_challenge(ak.agent_id_for(pub), tmp_path, n=256)
    res = {"v": 1, "agent_id": ak.agent_id_for(pub), "challenge": ch, **ak.run_challenge(ch, reps=1)}
    v = verify_challenge(ak.sign(res, priv), pub, "Tesla T4", tmp_path)
    got = {c["check"]: c["status"] for c in v["checks"]}
    assert got["correct answer"] == "pass" and got["issued by GPUProof"] == "pass" and got["ran on a GPU"] == "fail"


def test_challenge_forgery_and_expiry(keys, tmp_path):
    priv, pub = keys
    ch = issue_challenge(ak.agent_id_for(pub), tmp_path, n=128)
    a, b = ak.challenge_matrices(ch["nonce"], 128)
    good = {"v": 1, "agent_id": ak.agent_id_for(pub), "challenge": ch, "digest": ak.result_digest(a @ b),
            "tflops": 7.0, "ms_per_matmul": 1, "device": {"backend": "cuda", "name": "Tesla T4"}}
    assert verify_challenge(ak.sign(good, priv), pub, "Tesla T4", tmp_path)["ok"]
    wrong = dict(good, digest="0" * 64)
    assert not verify_challenge(ak.sign(wrong, priv), pub, "Tesla T4", tmp_path)["ok"]
    forged = dict(good, challenge=dict(ch, n=8))  # changed challenge -> MAC fails
    assert not verify_challenge(ak.sign(forged, priv), pub, "Tesla T4", tmp_path)["ok"]
    late = verify_challenge(ak.sign(good, priv), pub, "Tesla T4", tmp_path, now=time.time() + 7200)
    assert not late["ok"]
    swapped = verify_challenge(ak.sign(good, priv), pub, "H100 SXM 80GB", tmp_path)  # listing claims a better card
    assert not swapped["ok"]


def test_levels():
    passing = [{"status": "pass"}]
    assert level(True, True, passing, {"ok": True, "time": time.time()}) == 3
    assert level(True, True, passing, {"ok": True, "time": time.time() - 40 * 86400}) == 2
    assert level(True, True, [{"status": "fail"}], None) == 1
    assert level(False, True, passing, None) == 0


def test_local_clock_offset_is_respected(keys):
    priv, pub = keys
    # samples stamped 10:00-10:15 local time on a UTC-5 machine = 15:00-15:15 UTC; signed at 15:20 UTC: fine
    b = ak.make_batch(private_b64=priv, public_b64=pub, seq=1, prev=ZERO, source="nvidia-smi-csv",
                      payload=csv_rows(T0, 30), live=True, created="2026-11-28T15:20:00+00:00", utc_offset=-5 * 3600)
    c = consistency_checks([parse_any(b["payload"])], "Tesla T4", [b])
    assert status(c, "timing is consistent") == "pass"
    # same samples claimed as UTC but signed hours earlier: dated after signing
    b2 = ak.make_batch(private_b64=priv, public_b64=pub, seq=1, prev=ZERO, source="nvidia-smi-csv",
                       payload=csv_rows(T0, 30), live=True, created="2026-11-28T08:00:00+00:00", utc_offset=0)
    assert status(consistency_checks([parse_any(b2["payload"])], "Tesla T4", [b2]), "timing is consistent") == "fail"
