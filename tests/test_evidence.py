import json
from pathlib import Path

from gpuproof import evidence as EV
from gpuproof.mock import MockClient
from gpuproof.llm import Budget

G = {"id": "g1", "model": "A100 SXM 80GB", "power_on_hours": 9000,
     "days": [{"d": i, "temp_avg": 60, "temp_max": 80, "power_avg": 300, "util": 50, "thr_thermal_min": 0, "thr_power_min": 0,
               "ecc_corr": 1, "ecc_uncorr": 1 if i == 3 else 0, "remapped_rows": 2, "pcie_width": 16, "pcie_replays": 0} for i in range(1, 8)],
     "events": [{"id": "E1", "day": 3, "msg": "NVRM: Xid 48, A double bit ECC error was detected"}]}


def test_code_checks():
    f = EV.signed_facts(G)
    c = lambda field, v: EV.check_claim({"field": field, "value": v}, f)["status"]
    assert c("gpu_model", "NVIDIA A100-SXM4-80GB") == "confirmed"
    assert c("gpu_model", "NVIDIA A100-SXM4-40GB") == "contradicted"
    assert c("gpu_model", "NVIDIA H100 80GB HBM3") == "contradicted"
    assert c("memory_gb", 80) == "confirmed" and c("memory_gb", 40) == "contradicted"
    assert c("ecc_uncorrected", 0) == "contradicted"          # hiding errors the signed record has
    assert c("remapped_rows", 0) == "contradicted" and c("remapped_rows", 2) == "confirmed"
    assert c("xid", 48) == "confirmed" and c("xid", 79) == "contradicted"
    assert c("temp_c", 82) == "confirmed" and c("temp_c", 95) == "contradicted"
    assert c("power_on_hours", 3000) == "contradicted"
    assert c("driver", "535.104.05") == "unverifiable"
    assert EV.model_parts("NVIDIA A10G")[0] == "A10G" and EV.model_parts("NVIDIA A10")[0] == "A10"


def test_skeptic_rejection_never_accuses():
    class Fake:
        is_mock = True
        def chat(self, task, system, user, max_tokens=900):
            from gpuproof.llm import Reply
            if task == "evidence_read":
                body = {"kind": "text", "claims": [{"field": "remapped_rows", "value": 0, "seen": "Remapped 0"},
                                                    {"field": "ecc_uncorrected", "value": 0, "seen": "ECC 0"}]}
            else:
                body = {"verdicts": [{"i": 0, "verdict": "rejected", "why": "that row is pending, not total"},
                                     {"i": 1, "verdict": "unsure"}], "missed": [{"field": "xid", "value": 48, "seen": "Xid 48"}]}
            return Reply(json.dumps(body), 1, 1, 0, 0.0)
    r = EV.check_document(Fake(), G, EV.content_parts("text/plain", b"log", "x.txt"))
    st = {c["field"]: c["status"] for c in r["claims"]}
    assert st == {"remapped_rows": "misread", "ecc_uncorrected": "unverifiable", "xid": "confirmed"}
    assert r["verdict"] == "consistent"


def test_mock_pipeline_and_trace_safe():
    from gpuproof.llm import trace_safe
    parts = EV.content_parts("image/png", b"\x89PNG....", "a.png")
    assert "[image image/png" in trace_safe(parts)
    r = EV.check_document(MockClient(Budget(1.0, Path("/tmp/_gp_spend.json"))), G,
                          EV.content_parts("text/plain", b"remapped_rows = 0\ntemp_c = 70", "x.txt"))
    assert r["verdict"] == "consistent"     # the mock skeptic gives no verdicts: an unconfirmed reading never accuses


def test_reference_specs_power_and_xid_meaning():
    g = dict(G, model="A100 SXM 80GB")
    f = EV.signed_facts(g)
    assert f["max_power_w"] == 400 and f["memory_gb"] == 80
    assert EV.check_claim({"field": "power_w", "value": 380}, f)["status"] == "confirmed"
    assert EV.check_claim({"field": "power_w", "value": 690}, f)["status"] == "contradicted"
    assert "double-bit" in EV.check_claim({"field": "xid", "value": 48}, f)["why"].lower()


def test_history_flags_counters_going_down_and_model_change():
    v1 = {"version": 1, "claims": [{"field": "ecc_uncorrected", "value": 2, "status": "confirmed"},
                                   {"field": "gpu_model", "value": "NVIDIA A100-SXM4-80GB", "status": "confirmed"}]}
    v2 = {"version": 2, "claims": [{"field": "ecc_uncorrected", "value": 0, "status": "contradicted"},
                                   {"field": "gpu_model", "value": "NVIDIA H100 80GB HBM3", "status": "contradicted"}]}
    ch = EV.compare_history([v1], v2)
    assert {c["field"] for c in ch if c["flag"]} == {"ecc_uncorrected", "gpu_model"}
    v3 = {"version": 3, "claims": [{"field": "ecc_uncorrected", "value": 3, "status": "confirmed"}]}
    up = EV.compare_history([v1], v3)
    assert up and not up[0]["flag"]                       # going up is shown, not flagged
