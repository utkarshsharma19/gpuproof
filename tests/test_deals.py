import pytest

from gpuproof.deals import DealError, apply, delivery_check, inspect, new_deal


def deal(**k):
    return new_deal(deal_id="d1", kind="cluster", gpu_ids=["a", "b"], cluster_id="cl01", seller_ref="owner-042",
                    buyer_id=5, asking=1000, offer=900, **k)


S = lambda v, lvl=None, syn=True: {"verdict": v, "score": 90, "level": lvl, "synthetic": syn}


def test_happy_path_with_counter():
    d = deal()
    d = apply(d, "counter", "seller", amount=950)
    assert d["status"] == "countered" and d["offer"] == 950
    d = apply(d, "accept_counter", "buyer")
    assert d["status"] == "accepted" and d["price"] == 950
    d["status"] = "inspected"
    d = apply(d, "fund_escrow", "buyer")
    d = apply(d, "ship", "seller", note="UPS 1Z999")
    d = apply(d, "accept_delivery", "buyer")
    assert d["status"] == "completed" and [h["action"] for h in d["history"]] == [
        "offer", "counter", "accept_counter", "fund_escrow", "ship", "accept_delivery"]


def test_wrong_side_and_wrong_step_rejected():
    d = deal()
    with pytest.raises(DealError, match="Only the seller"):
        apply(d, "accept", "buyer")
    with pytest.raises(DealError, match="Cannot ship"):
        apply(d, "ship", "seller", note="x")
    d2 = dict(d, status="escrow_funded")
    with pytest.raises(DealError):
        apply(d2, "cancel", "buyer")  # money is in escrow: only dispute/admin paths now
    with pytest.raises(DealError, match="tracking"):
        apply(d2, "ship", "seller", note="  ")


def test_dispute_resolved_by_admin_only():
    d = dict(deal(), status="shipped")
    d = apply(d, "dispute", "buyer", note="card 3 is dead")
    with pytest.raises(DealError):
        apply(d, "release", "seller")
    assert apply(d, "refund", "admin")["status"] == "refunded"


def test_inspection_and_delivery_check():
    ok = inspect({"a": S("healthy"), "b": S("watch")}, None)
    assert ok["ok"] and len(ok["snapshot"]["hash"]) == 64
    bad = inspect({"a": S("failing"), "b": S(None), "c": S("healthy", lvl=1, syn=False)}, None)
    assert not bad["ok"] and len(bad["problems"]) == 3
    chk = delivery_check(ok["snapshot"], {"a": S("healthy"), "b": S("risky")})
    assert not chk["ok"] and chk["worse"][0]["gpu"] == "b"
    assert delivery_check(ok["snapshot"], {"a": S("healthy"), "b": S("watch")})["ok"]
