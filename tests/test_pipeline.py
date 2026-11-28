import json
import os

import pytest

from gpuproof.agent import evaluate, load_verdicts, normalize, scan, verify_evidence
from gpuproof.llm import Budget, BudgetExceeded, make_client, usage_cost
from gpuproof.market import price_series, stats
from gpuproof.mock import MockClient
from gpuproof.synth import generate, render_for_model


@pytest.fixture
def fleet():
    return generate(60, seed=7)


def test_generate_is_seeded_and_synthetic(fleet):
    assert generate(60, seed=7) == fleet
    assert all(g["synthetic"] for g in fleet)


def test_render_never_leaks_truth(fleet):
    for g in fleet:
        scrambled = dict(g, truth={"fault": "LEAK", "verdict": "LEAK", "category": "LEAK"})
        assert render_for_model(g) == render_for_model(scrambled)


def test_budget_refuses_near_cap(tmp_path):
    b = Budget(limit_usd=0.01, path=tmp_path / "spend.json")
    b.record("analyze", 1000, 1000, 0, 0.0095)
    with pytest.raises(BudgetExceeded):
        b.reserve(usage_cost(2000, 1400))
    # persisted across runs
    assert Budget(limit_usd=0.01, path=tmp_path / "spend.json").spent == pytest.approx(0.0095)


def test_budget_counts_reservations(tmp_path):
    b = Budget(limit_usd=0.002, path=tmp_path / "spend.json")
    b.reserve(0.0015)
    with pytest.raises(BudgetExceeded):
        b.reserve(0.0015)  # second in-flight call would pass the cap


def test_no_key_means_mock(tmp_path, monkeypatch):
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    assert make_client(Budget(path=tmp_path / "s.json")).is_mock


def test_evidence_check_drops_bad_and_downgrades(fleet):
    g = next(x for x in fleet if x["truth"]["verdict"] == "healthy")
    rep = normalize({"verdict": "failing", "score": 10, "issues": [
        {"category": "thermal", "severity": "high", "claim": "hot",
         "evidence": [{"ref": "d3.temp_max", "value": g["days"][2]["temp_max"] + 9},
                      {"ref": "d9.temp_max", "value": 1}, {"ref": "E7", "value": 2}]}]})
    verify_evidence(rep, g)
    assert rep["issues"] == [] and rep["evidence_bad"] == 3
    assert rep["verdict"] == "watch" and rep["downgraded"]


def test_evidence_check_keeps_true_values_within_tolerance(fleet):
    g = fleet[0]
    true = g["days"][5]["temp_max"]
    rep = normalize({"verdict": "watch", "issues": [{"category": "thermal", "claim": "x",
                     "evidence": [{"ref": "d6.temp_max", "value": str(true + 0.4)}]}]})
    verify_evidence(rep, g)
    assert rep["issues"][0]["evidence"] == [{"ref": "d6.temp_max", "value": true, "verified": True}]


def test_warranty_computed_in_code(fleet):
    g = dict(fleet[0], age_months=99)
    rep = verify_evidence(normalize({"verdict": "healthy", "sla": {"in_warranty": True}}), g)
    assert rep["sla"]["in_warranty"] is False


def test_scan_resumable_and_eval(tmp_path, fleet):
    c = MockClient(Budget(path=tmp_path / "s.json"))
    out = tmp_path / "v.jsonl"
    s1 = scan(c, fleet, out, limit=25, log=lambda *_: None)
    assert s1["ok"] == 25
    s2 = scan(c, fleet, out, log=lambda *_: None)
    assert s2["ok"] == 35  # only the rest
    res = evaluate(fleet, load_verdicts(out))
    assert res["scanned"] == 60 and res["unverified_evidence_shown_pct"] == 0.0


def test_market_deterministic_and_health_lowers_price(fleet):
    g = fleet[0]
    assert price_series(g, "healthy") == price_series(g, "healthy")
    assert stats(price_series(g, "failing", "buy"))["last"] < stats(price_series(g, "healthy", "buy"))["last"]


def test_parse_rate_limit_wait():
    from gpuproof.llm import parse_wait
    assert parse_wait("Please try again in 5m6.72s. Need more", None) == pytest.approx(307.72)
    assert parse_wait("try again in 8.055s", None) == pytest.approx(9.055)
    assert parse_wait("try again in 1h2m", None) == 3721
    assert parse_wait("no hint", "12") == 12.0 and parse_wait("", None) is None
