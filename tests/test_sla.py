from gpuproof.llm import Budget
from gpuproof.mock import MockClient
from gpuproof.sla import Terms, check, draft_terms, explain, terms_hash
from gpuproof.synth import generate, render_for_model

FLEET = generate(400, seed=7)


def pick(fault, verdict=None):
    return next(g for g in FLEET if g["truth"]["fault"] == fault and (verdict is None or g["truth"]["verdict"] == verdict))


def test_healthy_gpu_is_compliant():
    g = pick("none")
    r = check(draft_terms(g), g)
    assert r["status"] == "compliant" and r["credit_pct"] == 0


def test_bus_drop_breaches_and_credit_is_capped():
    g = pick("bus")
    t = Terms(credit_pct_per_breach=40, max_credit_pct=50)
    r = check(t, g)
    terms = {f["term"] for f in r["findings"] if f["status"] == "breach"}
    assert "bus_drops_allowed" in terms and "uptime_pct" in terms
    assert r["credit_pct"] == 50


def test_hot_gpu_breaches_temp_with_checked_evidence():
    g = pick("thermal", "risky")
    r = check(Terms(max_temp_c=90), g)
    f = next(x for x in r["findings"] if x["term"] == "max_temp_c")
    assert f["status"] == "breach" and f["evidence"][0]["value"] > 90


def test_hash_changes_when_terms_change():
    assert terms_hash(Terms()) != terms_hash(Terms(max_temp_c=80))


def test_explain_mock(tmp_path):
    g = pick("bus")
    t = draft_terms(g)
    out = explain(MockClient(Budget(path=tmp_path / "s.json")), t, g, check(t, g), render_for_model)
    assert out["source"] == "mock" and "broken" in out["summary"]
