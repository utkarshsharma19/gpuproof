"""Payments with Stripe (test mode): escrow-style hold for purchases and rentals, then payouts.

Pattern: separate charges and transfers (Stripe's recommendation for hold-and-release and for one payment
split across several sellers):
  1. The buyer/renter pays GPUProof (the platform) through Stripe Checkout. Money sits in the platform balance.
  2. Payment is confirmed only from Stripe itself: a signed webhook, or a server-side lookup of the session.
     The browser's success page is never trusted.
  3. When the deal completes (delivery check passed) or the rental ends, GPUProof transfers each owner's share
     to their Stripe connected account (Accounts v2, recipient configuration), keeping its fee by transferring less.
  4. Disputes resolved for the buyer, and unused rental time, are refunded through Stripe.

Owners onboard on Stripe-hosted pages; GPUProof never sees bank or identity details.
If STRIPE_SECRET_KEY is not set, the app keeps its mock payments and says so.
"""
from __future__ import annotations

import os
import secrets

PLATFORM_FEE_PCT = float(os.environ.get("GPUPROOF_PLATFORM_FEE_PCT", "10"))


def enabled() -> bool:
    k = os.environ.get("STRIPE_SECRET_KEY", "")
    return k.startswith(("sk_test_", "rk_test_"))   # live keys are refused on purpose in this build


def client():
    import stripe
    return stripe.StripeClient(os.environ["STRIPE_SECRET_KEY"])


def cents(usd: float) -> int:
    return int(round(usd * 100))


def create_checkout(*, kind: str, ref: str, amount_usd: float, title: str, description: str,
                    success_url: str, cancel_url: str, customer_email: str | None = None) -> dict:
    """One-time Checkout Session. Funds stay on the platform until released (transfer_group = ref)."""
    params = {
        "mode": "payment",
        "line_items": [{"quantity": 1, "price_data": {"currency": "usd", "unit_amount": cents(amount_usd),
                                                       "product_data": {"name": title[:120], "description": description[:300]}}}],
        "payment_intent_data": {"transfer_group": ref, "metadata": {"gpuproof_kind": kind, "gpuproof_ref": ref},
                                "description": f"GPUProof {kind} {ref} (held until release)"},
        "metadata": {"gpuproof_kind": kind, "gpuproof_ref": ref},
        "success_url": success_url, "cancel_url": cancel_url,
        "integration_identifier": "gpuproof-escrow-" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(8)),
    }
    if customer_email:
        params["customer_email"] = customer_email
    try:
        s = client().v1.checkout.sessions.create(params=params)
    except Exception as e:   # older API versions do not know integration_identifier
        if "integration_identifier" not in str(e):
            raise
        params.pop("integration_identifier")
        s = client().v1.checkout.sessions.create(params=params)
    return {"id": s.id, "url": s.url, "amount": amount_usd}


def session_status(session_id: str) -> dict:
    """Ask Stripe directly (server-side) whether a session is paid. Never trust the browser."""
    s = client().v1.checkout.sessions.retrieve(session_id, params={"expand": ["payment_intent"]})
    pi = s.payment_intent
    charge = getattr(pi, "latest_charge", None) if pi and not isinstance(pi, str) else None
    return {"id": s.id, "paid": s.payment_status in ("paid", "no_payment_required"), "payment_status": s.payment_status,
            "payment_intent": pi.id if pi and not isinstance(pi, str) else pi,
            "charge": charge if isinstance(charge, str) else getattr(charge, "id", None),
            "amount": (s.amount_total or 0) / 100, "metadata": s.metadata.to_dict() if s.metadata else {}}


def refund(payment_intent: str, amount_usd: float | None = None, reason: str = "requested_by_customer") -> dict:
    params = {"payment_intent": payment_intent, "reason": reason}
    if amount_usd is not None:
        params["amount"] = cents(amount_usd)
    r = client().v1.refunds.create(params=params)
    return {"id": r.id, "status": r.status, "amount": r.amount / 100}


def transfer(*, account: str, amount_usd: float, group: str, charge: str | None, note: str) -> dict:
    params = {"amount": cents(amount_usd), "currency": "usd", "destination": account, "transfer_group": group,
              "description": note[:200], "metadata": {"gpuproof_ref": group}}
    if charge:
        params["source_transaction"] = charge   # pay out from this charge even before funds settle
    t = client().v1.transfers.create(params=params)
    return {"id": t.id, "amount": t.amount / 100}


def split_after_fee(shares: dict[str, float]) -> tuple[dict[str, float], float]:
    """Owners receive their share minus the platform fee; the fee is what we do not transfer."""
    paid = {o: round(v * (1 - PLATFORM_FEE_PCT / 100), 2) for o, v in shares.items()}
    return paid, round(sum(shares.values()) - sum(paid.values()), 2)


# ---------------- owners: Stripe connected accounts (Accounts v2, recipient) ----------------

def create_owner_account(name: str, email: str, country: str = "us") -> str:
    a = client().v2.core.accounts.create(params={
        "display_name": name[:100], "contact_email": email, "dashboard": "express",
        "defaults": {"responsibilities": {"fees_collector": "application", "losses_collector": "application"}},
        "configuration": {"recipient": {"capabilities": {"stripe_balance": {"stripe_transfers": {"requested": True}}}}},
        "identity": {"country": country, "entity_type": "individual"},
        "include": ["configuration.recipient", "requirements"]})
    return a.id


def onboarding_link(account: str, return_url: str) -> str:
    link = client().v2.core.account_links.create(params={"account": account, "use_case": {
        "type": "account_onboarding", "account_onboarding": {"configurations": ["recipient"],
                                                             "refresh_url": return_url, "return_url": return_url}}})
    return link.url


def owner_can_receive(account: str) -> tuple[bool, str]:
    a = client().v2.core.accounts.retrieve(account, params={"include": ["configuration.recipient", "requirements"]})
    st = a.configuration.recipient.capabilities.stripe_balance.stripe_transfers.status
    return st == "active", st


def verify_webhook(payload: bytes, signature: str):
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    if not secret:
        raise ValueError("STRIPE_WEBHOOK_SECRET is not set")
    return client().construct_event(payload, signature, secret)
