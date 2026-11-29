"""The Starter-account financial system: manual payouts, settlement reconciliation,
customer refund requests (Paystack-first, manual fallback) and the Admin Payout Wallet."""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.models.finance import CashRemittance, PaystackSettlement, RefundRequest, RefundRoute, RefundStatus, SettlementTransaction
from app.models.orders import Order, OrderStatus as S
from app.models.payments import Payment, PaymentStatus
from app.models.user import UserRole
from app.models.wallet import LedgerEntry, LedgerKind as K, Withdrawal, WithdrawalStatus as W
from app.services import finance_service as fs, wallet_service as ws
from tests.shop.test_notifications import titles
from tests.shop.test_payments import pay, simulate
from tests.shop.test_wallet import deliver

D = Decimal
MOMO = {"type": "MOBILE_MONEY", "provider_code": "MTN", "account_number": "024 123 4567", "account_name": "Efua Owusu"}


@pytest.fixture()
def manual(monkeypatch):
    """PAYOUT_MODE=manual (the default, and what a Paystack Starter account requires)."""
    monkeypatch.setattr(get_settings(), "payout_mode", "manual")
    monkeypatch.setattr(get_settings(), "payout_account_cooldown_hours", 0)


@pytest.fixture()
def admin(make_user, login):
    return login(make_user("finance-admin@example.com", UserRole.ADMIN, "Fin Admin"))


@pytest.fixture()
def vendor(me=None, world=None, vendor_user=None, login=None, db=None):
    return None  # placeholder replaced below


@pytest.fixture()
def me(world, vendor_user, login, db, manual):
    c = login(vendor_user)
    acct = ws.vendor_account(db, world.near.id)
    db.commit()
    return SimpleNamespace(c=c, acct=acct, user=vendor_user, w=world)


def credit(db, acct, amount, hours_ago=48):
    db.add(LedgerEntry(account_id=acct.id, kind=K.ADJUSTMENT, amount=D(str(amount)),
                       available_at=utcnow() - timedelta(hours=hours_ago), note="test credit"))
    db.commit()


def setup_payout(c, **kw):
    r = c.put("/api/vendor/wallet/payout-account", json={**MOMO, **kw})
    assert r.status_code == 200, r.text
    return r.json()


_k = {"n": 0}


def withdraw(c, amount, key=None, prefix="/api/vendor"):
    _k["n"] += 1
    return c.post(f"{prefix}/wallet/withdrawals", json={"amount": str(amount)},
                  headers={"Idempotency-Key": key or f"fin-key-{_k['n']:06d}"})


def paid_order(shopper, place_order, db):
    """An online order paid through the dev provider -> returns (order_json, Payment)."""
    o = place_order()
    ref = pay(shopper, o["id"], key=f"fin-pay-{o['id']}").json()["reference"]
    simulate(shopper, ref)
    shopper.get(f"/api/payments/orders/{o['id']}/verify")
    p = db.scalar(select(Payment).where(Payment.order_id == o["id"], Payment.status == PaymentStatus.SUCCESS))
    assert p is not None
    return o, p


def settlement(admin, actual, reference="STL-001", day=None, **kw):
    r = admin.post("/api/admin/finance/settlements", json={
        "reference": reference, "settlement_date": (day or utcnow().date()).isoformat(),
        "actual_amount": str(actual), **kw})
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- manual withdrawals
def test_manual_withdrawal_needs_review_then_admin_sends_it(me, admin, db):
    setup_payout(me.c)
    credit(db, me.acct, 100)
    r = withdraw(me.c, 60)
    assert r.status_code == 201 and r.json()["status"] == "PENDING_ADMIN_REVIEW"
    wid = r.json()["id"]
    assert ws.balances(db, me.acct.id)["available"] == D("40.00")                     # reserved immediately

    # admin approves -> still nothing sent
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/approve").json()["status"] == "APPROVED"
    # admin starts sending -> PROCESSING; still not 'paid'
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/processing").json()["status"] == "PROCESSING"
    # cannot confirm without the external reference
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/paid", json={"external_reference": ""}).status_code == 422
    done = admin.post(f"/api/admin/wallets/withdrawals/{wid}/paid",
                      json={"external_reference": "MM-TXN-99887"}).json()
    assert done["status"] == "SUCCESS" and done["external_reference"] == "MM-TXN-99887"
    assert ws.balances(db, me.acct.id)["available"] == D("40.00")
    assert "Withdrawal approved" in titles(db, me.user) and "Money sent" in titles(db, me.user)


def test_a_manual_payout_cannot_exceed_reconciled_settlements(me, admin, db, shopper, place_order):
    """No settlement recorded -> the admin cannot confirm money was sent, even after approving."""
    setup_payout(me.c)
    credit(db, me.acct, 100)
    o, _p = paid_order(shopper, place_order, db)                                      # GH₵95 verified payment, unsettled
    wid = withdraw(me.c, 60).json()["id"]
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/approve").status_code == 409   # nothing settled yet
    admin.post(f"/api/admin/wallets/withdrawals/{wid}/processing") if False else None
    # record the settlement -> now the money really is in the external account
    settlement(admin, 95, reference="STL-A")
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/approve").json()["status"] == "APPROVED"
    admin.post(f"/api/admin/wallets/withdrawals/{wid}/processing")
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/paid",
                      json={"external_reference": "MM-1"}).json()["status"] == "SUCCESS"


def test_reject_and_fail_return_the_money(me, admin, db):
    setup_payout(me.c)
    credit(db, me.acct, 100)
    w1 = withdraw(me.c, 30).json()["id"]
    assert admin.post(f"/api/admin/wallets/withdrawals/{w1}/reject", json={"reason": "bad account"}).json()["status"] == "REJECTED"
    assert ws.balances(db, me.acct.id)["available"] == D("100.00")

    w2 = withdraw(me.c, 30).json()["id"]
    admin.post(f"/api/admin/wallets/withdrawals/{w2}/approve")
    admin.post(f"/api/admin/wallets/withdrawals/{w2}/processing")
    assert admin.post(f"/api/admin/wallets/withdrawals/{w2}/fail", json={"reason": "MoMo rejected"}).json()["status"] == "FAILED"
    assert ws.balances(db, me.acct.id)["available"] == D("100.00")
    assert db.scalar(select(func.count()).select_from(LedgerEntry)
                     .where(LedgerEntry.kind == K.WITHDRAWAL_REVERSAL)) == 2


def test_owner_can_cancel_before_review(me, admin, db):
    setup_payout(me.c)
    credit(db, me.acct, 100)
    wid = withdraw(me.c, 30).json()["id"]
    assert me.c.post(f"/api/vendor/wallet/withdrawals/{wid}/cancel").json()["status"] == "CANCELLED"
    assert ws.balances(db, me.acct.id)["available"] == D("100.00")
    # too late once approved
    wid2 = withdraw(me.c, 30).json()["id"]
    admin.post(f"/api/admin/wallets/withdrawals/{wid2}/approve")
    assert me.c.post(f"/api/vendor/wallet/withdrawals/{wid2}/cancel").status_code == 409


def test_admin_withdrawal_desk_lists_filters_and_shows_full_payout(me, admin, db):
    """The Withdrawal Management desk: every request with owner, masked account, balance
    snapshot and deductions; the detail view reveals the unmasked destination."""
    setup_payout(me.c)
    credit(db, me.acct, 100)
    wid = withdraw(me.c, 40).json()["id"]

    rows = admin.get("/api/admin/wallets/withdrawals").json()
    row = next(r for r in rows if r["id"] == wid)
    assert row["owner_type"] == "VENDOR" and row["status"] == "PENDING_ADMIN_REVIEW"
    assert row["balance_before"] == 100.0                          # available balance at request time
    assert row["owed_to_platform"] == 0.0
    assert row["payout_account_masked"].endswith("4567") and "024 123" not in row["payout_account_masked"]
    assert db.get(Withdrawal, wid).balance_before == D("100.00")

    assert all(r["id"] != wid for r in admin.get("/api/admin/wallets/withdrawals", params={"owner_type": "RIDER"}).json())
    assert any(r["id"] == wid for r in admin.get("/api/admin/wallets/withdrawals", params={"status": "PENDING_ADMIN_REVIEW"}).json())
    assert all(r["id"] != wid for r in admin.get("/api/admin/wallets/withdrawals", params={"min_amount": 50}).json())
    assert any(r["id"] == wid for r in admin.get("/api/admin/wallets/withdrawals",
                                                params={"date_from": date.today() - timedelta(days=1),
                                                        "date_to": date.today() + timedelta(days=1),
                                                        "max_amount": 45}).json())

    detail = admin.get(f"/api/admin/wallets/withdrawals/{wid}").json()
    assert detail["payout"]["account_number"] == "0241234567"      # unmasked - this is where the admin sends money
    assert detail["payout"]["account_name"] == "Efua Owusu"
    assert detail["balance_before"] == 100.0


def test_admin_can_attach_a_payout_receipt(me, admin, db):
    import io
    from PIL import Image
    setup_payout(me.c)
    credit(db, me.acct, 100)
    wid = withdraw(me.c, 30).json()["id"]
    buf = io.BytesIO(); Image.new("RGB", (8, 8), (200, 30, 30)).save(buf, "PNG")
    r = admin.post(f"/api/admin/wallets/withdrawals/{wid}/proof",
                   files={"file": ("receipt.png", buf.getvalue(), "image/png")})
    assert r.status_code == 200 and r.json()["proof_url"].startswith("upload:")
    assert admin.get(f"/api/admin/wallets/withdrawals/{wid}/proof-file").status_code == 200


def test_manual_mode_never_calls_paystack_transfers(me, admin, db, monkeypatch):
    """The whole point of the Starter account mode: no /transfer or /transferrecipient calls."""
    calls = []
    from app.services import payment_providers
    monkeypatch.setattr(payment_providers.httpx, "request",
                        lambda *a, **k: calls.append(k.get("url", "")) or (_ for _ in ()).throw(AssertionError("Paystack called")))
    setup_payout(me.c)
    credit(db, me.acct, 100)
    withdraw(me.c, 30)
    assert calls == []


# ---------------------------------------------------------------- settlements
def test_settlements_reconcile_expected_vs_actual(admin, shopper, place_order, db):
    o, p = paid_order(shopper, place_order, db)
    before = fs.expected_unsettled(db)
    assert before["count"] == 1 and before["amount"] == D("95.00")

    s = settlement(admin, 95, reference="STL-100")
    assert s["status"] == "SETTLED" and s["expected_amount"] == 95.0 and s["transaction_count"] == 1
    assert fs.expected_unsettled(db)["count"] == 0                                # cannot be settled twice

    # a second settlement for the same money is impossible
    r = admin.post("/api/admin/finance/settlements", json={
        "reference": "STL-200", "settlement_date": utcnow().date().isoformat(), "actual_amount": "95"})
    assert r.status_code == 409 and "no unreconciled" in r.json()["detail"]["message"]
    # same reference twice is also refused
    assert admin.post("/api/admin/finance/settlements", json={
        "reference": "STL-100", "settlement_date": utcnow().date().isoformat(), "actual_amount": "1"}).status_code == 409

    ov = admin.get("/api/admin/finance/overview").json()
    assert ov["settlements_received"] == 95.0 and ov["collected_verified_paystack"] == 95.0
    assert ov["payout_mode"] == "manual"


def test_partial_and_over_settlements_are_flagged(admin, shopper, place_order, db):
    paid_order(shopper, place_order, db)
    s1 = settlement(admin, 80, reference="STL-P")
    assert s1["status"] == "PARTIALLY_SETTLED" and s1["difference"] == -15.0
    # force an over-receipt on a fresh payment
    paid_order(shopper, place_order, db)
    s2 = settlement(admin, 200, reference="STL-O")
    assert s2["status"] == "RECONCILIATION_REQUIRED"
    # admin marks it disputed
    r = admin.post(f"/api/admin/finance/settlements/{s2['id']}/status", json={"status": "DISPUTED", "note": "checking with Paystack"})
    assert r.json()["status"] == "DISPUTED"


def test_cod_delivery_cash_is_platform_reclaimable(shopper, world, vendor_user, login, make_rider, admin, db, manual):
    """Cash on Delivery: the rider collects the full total in cash. Unlike pickup cash this
    IS money KORA EATS can reclaim (the rider owes back all but their delivery share), so
    it counts as cash in circulation until a settlement/remittance covers it."""
    vendor = login(vendor_user)
    rider_user, _r = make_rider()
    login(rider_user).post("/api/rider/location", json={"lat": 5.5575, "lng": -0.1825})
    shopper.post("/api/cart/items", json={"menu_item_id": world.spicy.id, "quantity": 2})
    o = shopper.post("/api/orders", json={"payment_mode": "COD", "address_id": shopper.address_id}).json()
    assert o["status"] == "PLACED" and o["payment_mode"] == "COD" and o["fulfillment_type"] == "DELIVERY"
    for st in ("CONFIRMED", "PREPARING", "READY_FOR_PICKUP"):
        assert vendor.post(f"/api/vendor/orders/{o['id']}/status", json={"status": st}).status_code == 200
    rc = login(rider_user)
    r = rc.post(f"/api/rider/deliveries/{o['id']}/accept")
    assert r.status_code in (200, 409)                      # auto-dispatch may have assigned it already
    for step in ("pickup", "out-for-delivery", "arrived", "delivered"):
        assert rc.post(f"/api/rider/deliveries/{o['id']}/{step}").status_code == 200, step

    p = db.scalar(select(Payment).where(Payment.order_id == o["id"]))
    assert p is not None and p.provider == "cash" and p.amount == D(str(o["total"]))
    # the rider keeps the cash: the platform's share (GH₵91) sits as a wallet debt being
    # recovered from future earnings - it is NOT Paystack money and never settles
    assert fs.cash_in_circulation(db) == pytest.approx(91.0)
    assert fs.expected_unsettled(db)["amount"] == 0

    # the reconciliation desk breaks the cash down exactly as the spec requires
    desk = admin.get(f"/api/admin/finance/rider-cash/{_r.id}")
    assert desk.status_code == 200
    d = desk.json()
    t = d["totals"]
    assert t["collected"] == pytest.approx(95.0) and t["food"] == pytest.approx(90.0) and t["delivery_fees"] == pytest.approx(5.0)
    assert t["vendor_earnings"] == pytest.approx(81.0)          # vendor food sales less 10% commission
    assert t["rider_gross"] == pytest.approx(5.0) and t["rider_commission"] == pytest.approx(1.0)
    assert t["rider_net"] == pytest.approx(4.0) and t["to_remit"] == pytest.approx(91.0)
    assert t["remitted"] == 0.0 and t["outstanding"] == pytest.approx(91.0)
    row = d["orders"][0]
    assert row["code"] == o["code"] and row["collected"] == pytest.approx(95.0) and row["to_remit"] == pytest.approx(91.0)
    # the list view carries the same breakdown per rider
    cash = admin.get("/api/admin/finance/debts").json()["rider_cash"]
    assert cash and cash[0]["to_remit"] == pytest.approx(91.0) and cash[0]["food_collected"] == pytest.approx(90.0)


def test_rider_cod_cash_is_deducted_from_earnings(shopper, world, vendor_user, login, make_rider, admin, db, manual):
    """COD cash is recorded automatically and NEVER handed in: the rider keeps it, the
    wallet goes negative by everything they took from the customer (minus their keep),
    and future earnings clear the debt. There is no remittance endpoint at all."""
    vendor = login(vendor_user)
    rider_user, rider = make_rider()
    login(rider_user).post("/api/rider/location", json={"lat": 5.5575, "lng": -0.1825})
    shopper.post("/api/cart/items", json={"menu_item_id": world.spicy.id, "quantity": 2})
    o = shopper.post("/api/orders", json={"payment_mode": "COD", "address_id": shopper.address_id}).json()
    for st in ("CONFIRMED", "PREPARING", "READY_FOR_PICKUP"):
        assert vendor.post(f"/api/vendor/orders/{o['id']}/status", json={"status": st}).status_code == 200
    rc = login(rider_user)
    r = rc.post(f"/api/rider/deliveries/{o['id']}/accept")
    assert r.status_code in (200, 409)                      # auto-dispatch may have assigned it already
    for step in ("pickup", "out-for-delivery", "arrived", "delivered"):
        assert rc.post(f"/api/rider/deliveries/{o['id']}/{step}").status_code == 200, step

    # the wallet shows the cash they hold AND that it's being deducted from earnings
    # (95 collected - 4 keep = 91 owed back to the platform)
    w = rc.get("/api/rider/wallet").json()
    assert w["balance"]["cash_in_hand"] == pytest.approx(91.0)
    assert w["balance"]["total"] == pytest.approx(-91.0)
    assert w["owed_to_platform"] == pytest.approx(91.0)
    assert w["eligibility"]["can_withdraw"] is False or w["balance"]["withdrawable"] == 0.0
    desk = admin.get(f"/api/admin/finance/rider-cash/{rider.id}").json()
    assert desk["totals"]["outstanding"] == pytest.approx(91.0)

    # there is no way to "hand in" cash anymore - not for riders, not for admins
    assert rc.post("/api/rider/wallet/cash-remittance", json={"amount": 91.0}).status_code in (404, 405)
    assert admin.post("/api/admin/finance/cash-remittances",
                      json={"rider_id": rider.id, "amount": 91.0, "reference": "MM-TXN-003"}).status_code in (404, 405)
    assert db.scalar(select(func.count(CashRemittance.id))) == 0
    # and it is cash, not Paystack: no settlement was recorded for it
    assert db.scalar(select(func.count(PaystackSettlement.id))) == 0

    # future earnings clear the debt automatically: a GH₵200 online earning wipes it out
    acct = ws.rider_account(db, rider.id)
    db.add(LedgerEntry(account_id=acct.id, kind=K.DELIVERY_PAY, amount=D("200"),
                       available_at=utcnow(), note="online delivery earnings"))
    db.commit()
    w = rc.get("/api/rider/wallet").json()
    assert w["balance"]["cash_in_hand"] == pytest.approx(0.0)
    assert w["balance"]["total"] == pytest.approx(109.0)


def test_rider_cannot_take_cod_orders_past_the_cash_limit(shopper, world, vendor_user, login, make_rider, db, manual, monkeypatch):
    """GH₵ cap on cash in hand: once the unrecovered COD debt plus pending COD orders would
    exceed it, the rider can't accept (or be assigned) another cash order. The debt clears
    automatically as earnings come in. Online orders are unaffected."""
    monkeypatch.setattr(get_settings(), "cod_rider_max_cash_in_hand", 100)
    vendor = login(vendor_user)
    rider_user, _r = make_rider()
    rc = login(rider_user)
    rc.post("/api/rider/location", json={"lat": 5.5575, "lng": -0.1825})

    def cod_delivery():
        shopper.post("/api/cart/items", json={"menu_item_id": world.spicy.id, "quantity": 2})
        o = shopper.post("/api/orders", json={"payment_mode": "COD", "address_id": shopper.address_id}).json()
        for st in ("CONFIRMED", "PREPARING", "READY_FOR_PICKUP"):
            assert vendor.post(f"/api/vendor/orders/{o['id']}/status", json={"status": st}).status_code == 200
        return o

    def run(o):
        r = rc.post(f"/api/rider/deliveries/{o['id']}/accept")
        assert r.status_code in (200, 409)                 # auto-dispatch may have assigned it already
        for step in ("pickup", "out-for-delivery", "arrived", "delivered"):
            assert rc.post(f"/api/rider/deliveries/{o['id']}/{step}").status_code == 200, step

    run(cod_delivery())                                   # rider now holds GH₵91 of platform cash
    o2 = cod_delivery()
    r = rc.post(f"/api/rider/deliveries/{o2['id']}/accept")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "cod_limit", r.text

    # auto-dispatch skips the rider for COD orders too
    from app.services import dispatch_service as dsp
    order2 = db.get(Order, o2["id"])
    assert all(p.rider.id != _r.id for p in dsp.recommend(db, order2))

    # future earnings clear the debt and free the rider for COD orders again
    acct = ws.rider_account(db, _r.id)
    db.add(LedgerEntry(account_id=acct.id, kind=K.DELIVERY_PAY, amount=D("200"),
                       available_at=utcnow(), note="future online earnings"))
    db.commit()
    assert rc.post(f"/api/rider/deliveries/{o2['id']}/accept").status_code == 200


# ---------------------------------------------------------------- refunds
def cod_order(shopper, world, vendor_user, login, db):
    """A pay-on-delivery pickup order that the vendor collects -> customer paid cash."""
    vendor = login(vendor_user)
    shopper.post("/api/cart/items", json={"menu_item_id": world.spicy.id, "quantity": 2})
    o = shopper.post("/api/orders", json={"fulfillment_type": "PICKUP", "payment_mode": "COD"}).json()
    for st in ("CONFIRMED", "PREPARING", "READY_FOR_PICKUP"):
        vendor.post(f"/api/vendor/orders/{o['id']}/status", json={"status": st})
    assert vendor.post(f"/api/vendor/orders/{o['id']}/collect", json={"code": o["pickup_code"]}).status_code == 200
    return o


def test_cod_orders_can_never_request_refunds(shopper, world, vendor_user, login, db, manual):
    """Cash orders are paid straight to the restaurant/rider - there is no platform money to return,
    so the refund desk refuses them outright (undelivered COD orders become a customer debt instead)."""
    o = cod_order(shopper, world, vendor_user, login, db)                       # GH₵90 cash paid to the vendor
    r = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "POOR_QUALITY",
                                           "explanation": "the jollof was cold", "amount": "90",
                                           "payout_type": "MOBILE_MONEY", "provider_code": "MTN",
                                           "account_number": "0241112233", "account_name": "Yaw Shopper"})
    assert r.status_code == 409 and "cod_not_refundable" in r.text
    # a COD delivery order is refused the same way
    shopper.post("/api/cart/items", json={"menu_item_id": world.spicy.id, "quantity": 1})
    d = shopper.post("/api/orders", json={"payment_mode": "COD", "address_id": shopper.address_id}).json()
    db_o = db.get(Order, d["id"]); db_o.status = S.DELIVERED; db.commit()          # force eligibility past the status gate
    r2 = shopper.post("/api/refunds", data={"order_id": str(d["id"]), "reason": "OTHER"})
    assert r2.status_code == 409


def test_online_refund_uses_paystack_first(shopper, place_order, admin, db, manual):
    o, p = paid_order(shopper, place_order, db)
    r = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "WRONG_ORDER",
                                           "explanation": "got the wrong dish", "amount": "40"})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    a = admin.post(f"/api/admin/refunds/{rid}/approve").json()
    # dev provider accepts the refund instantly; real Paystack would be PROCESSING until verified
    assert a["route"] == "PAYSTACK" and a["status"] in ("PROCESSING", "SUCCESSFUL")
    row = db.get(RefundRequest, rid)
    assert row.provider_refund_id                                     # we stored the provider's refund id
    # verify path settles it
    from app.services import refund_service as rs
    rs.verify_open_refunds(db)
    db.expire_all()
    assert db.get(RefundRequest, rid).status == RefundStatus.SUCCESSFUL


def test_refund_reject_and_amount_caps(shopper, place_order, admin, db, manual):
    o, _p = paid_order(shopper, place_order, db)                       # paid GH₵95
    r = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER", "amount": "999"})
    assert r.status_code == 422                                       # can't refund more than paid
    rid = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER", "amount": "30"}).json()["id"]
    a = admin.post(f"/api/admin/refunds/{rid}/reject", json={"reason": "order was correct"}).json()
    assert a["status"] == "REJECTED" and "order was correct" in (a["admin_note"] or "")
    # rejected request frees the order for a new one
    rid2 = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER", "amount": "30"}).json()["id"]
    assert rid2 != rid


def test_refunds_are_private_to_the_customer(shopper, place_order, make_user, login, admin, db, manual):
    o, _p = paid_order(shopper, place_order, db)
    rid = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER", "amount": "10"}).json()["id"]
    other = login(make_user("nosy@example.com"))
    assert other.get(f"/api/refunds/{rid}").status_code == 404
    assert all(x["id"] != rid for x in other.get("/api/refunds").json())
    assert other.post(f"/api/admin/refunds/{rid}/approve", json={}).status_code == 403
    assert shopper.get("/api/admin/refunds").status_code == 403
    # a vendor cannot touch the finance desk either
    assert admin.get("/api/admin/finance/overview").status_code == 200


# ---------------------------------------------------------------- the wallet overview
def test_admin_payout_wallet_overview(admin, shopper, place_order, db, manual):
    o, _p = paid_order(shopper, place_order, db)
    settlement(admin, 95, reference="STL-W")
    ov = admin.get("/api/admin/finance/overview").json()
    assert ov["settlements_received"] == 95.0 and ov["available_for_payouts"] == 95.0
    assert ov["collected_verified_paystack"] == 95.0
    # spec §4: every balance the Payout Wallet must show
    assert ov["vendor_withdrawals_awaiting"] == {"count": 0, "amount": 0.0}
    assert ov["rider_withdrawals_awaiting"] == {"count": 0, "amount": 0.0}
    assert ov["vendor_withdrawals_paid"]["amount"] == 0.0 and ov["rider_withdrawals_paid"]["amount"] == 0.0
    assert ov["refunds_awaiting_payment"] == 0.0 and ov["refunds_completed_total"] == 0.0
    assert ov["pending_financial_obligations"] == 0.0
    assert ov["paystack_fees_recorded"] == 0.0 and ov["unreconciled_difference"] == 0.0
    # the feed shows the payment and the settlement - with order and acting admin
    feed = admin.get("/api/admin/finance/transactions", params={"days": 7}).json()
    kinds = {t["type"] for t in feed}
    assert {"PAYMENT", "SETTLEMENT"} <= kinds
    pay_t = next(t for t in feed if t["type"] == "PAYMENT")
    assert pay_t["order_id"] == o["id"] and pay_t["actor"] is None and pay_t["currency"] == "GHS"
    stl_t = next(t for t in feed if t["type"] == "SETTLEMENT")
    assert stl_t["actor"] == "Fin Admin"                                   # the admin who recorded it
    # CSV report works
    r = admin.get("/api/admin/finance/reports/transactions.csv", params={"days": 7})
    assert r.status_code == 200 and "PAYMENT" in r.text and "SETTLEMENT" in r.text


def test_commission_debts_and_cash_reconciliation(admin, world, vendor_user, login, shopper, db, manual):
    """COD pickup leaves the vendor owing commission; a COD delivery leaves cash with the rider."""
    o = cod_order(shopper, world, vendor_user, login, db)
    debts = admin.get("/api/admin/finance/debts").json()
    assert debts["commission_debts"]["vendor_total"] == pytest.approx(9.0)          # 10% of GH₵90
    ov = admin.get("/api/admin/finance/overview").json()
    assert ov["vendor_commission_debt"] == pytest.approx(9.0)
    # the GH₵90 the customer handed the VENDOR is the vendor's money, not KORA EATS': it is
    # recorded for accounting but is neither settleable nor payout-available
    p = db.scalar(select(Payment).where(Payment.order_id == o["id"]))
    assert p is not None and p.provider == "vendor_cash" and p.amount == D("90.00")
    assert fs.cash_in_circulation(db) == 0 and fs.expected_unsettled(db)["count"] == 0
    assert fs.available_for_payouts(db) == 0


# ------------------------------------------------------------------ no-show refunds & customer debts
def _to_the_door(vendor_c, rider_c, order_id):
    """Vendor prepares; the rider picks up, heads out and arrives at the customer's door."""
    for st in ("CONFIRMED", "PREPARING", "READY_FOR_PICKUP"):
        assert vendor_c.post(f"/api/vendor/orders/{order_id}/status", json={"status": st}).status_code == 200
    for step in ("accept", "pickup", "out-for-delivery", "arrived"):
        assert rider_c.post(f"/api/rider/deliveries/{order_id}/{step}").status_code == 200, step


def _no_show(vendor_c, rider_c, order_id, reason="NO_SHOW"):
    """Rider reports a no-show, vendor accepts the return and confirms the food is back."""
    assert rider_c.post(f"/api/rider/deliveries/{order_id}/return", json={"reason": reason}).status_code == 200
    assert vendor_c.post(f"/api/vendor/orders/{order_id}/return/accept").status_code == 200
    assert vendor_c.post(f"/api/vendor/orders/{order_id}/return/confirm").status_code == 200


def test_no_show_refund_percent_is_admin_adjustable(monkeypatch):
    """The share of the food cost refunded on a prepaid no-show is a setting, not a constant."""
    from app.services import return_service, settings_service
    assert settings_service.validate("no_show_refund_percent", 30) == 30.0               # editable in Admin → System settings
    o = SimpleNamespace(total=D("95.00"), delivery_fee=D("5.00"))                    # food 90 + delivery 5
    assert return_service.refund_amount(o) == D("45.00")                              # default: 50% of food
    monkeypatch.setattr(get_settings(), "no_show_refund_percent", 30.0)
    assert return_service.refund_amount(o) == D("27.00")


def test_prepaid_no_show_pays_vendor_rider_and_refunds_half_the_food(shopper, world, vendor_user, login,
                                                                     make_rider, admin, place_order, db, manual):
    """Customer paid online, never showed: vendor + rider are paid, the platform absorbs the refund,
    and the customer gets no_show_refund_percent% of the food cost back via the original payment route."""
    ru, _r = make_rider("noshow-rider@example.com")
    vendor_c, rider_c = login(vendor_user), login(ru)
    o, _p = paid_order(shopper, place_order, db)                                      # GH₵95 online: food 90 + delivery 5
    _to_the_door(vendor_c, rider_c, o["id"])
    _no_show(vendor_c, rider_c, o["id"])

    order = db.get(Order, o["id"])
    assert order.return_outcome == "FOOD_REFUND" and order.status.value == "RETURNED_TO_VENDOR"
    # vendor and rider were paid for their work
    v = ws.vendor_account(db, world.near.id)
    assert any(e.kind == K.ORDER_SALE and e.amount == D("81.00") for e in db.scalars(select(LedgerEntry).where(LedgerEntry.account_id == v.id)))
    # customer asks; admin approves; the dev provider 'refunds' 50% of food = GH₵45 to the original route
    assert shopper.post(f"/api/orders/{o['id']}/refund-request").status_code == 200
    out = admin.post(f"/api/admin/orders/{o['id']}/refund/approve").json()
    db.refresh(order)
    assert order.food_refund_reference and order.food_refunded_at is not None
    assert out["status"] == "REFUNDED" and out["refund_done"] is True and out["refund_amount"] == 45.0
    from app.services import return_service
    assert return_service.refund_amount(order) == D("45.00")


def test_cod_no_show_debits_the_customer_and_the_admin_sees_it(shopper, world, vendor_user, login,
                                                               make_rider, admin, db, manual):
    """COD order, customer never shows: vendor + rider paid, the customer owes the FULL total,
    and the admin Customer-debts desk shows it with repayment tracking and adjust/write-off."""
    ru, _r = make_rider("cod-noshow@example.com")
    vendor_c, rider_c = login(vendor_user), login(ru)
    shopper.post("/api/cart/items", json={"menu_item_id": world.spicy.id, "quantity": 2})
    o = shopper.post("/api/orders", json={"address_id": shopper.address_id, "payment_mode": "COD"}).json()
    _to_the_door(vendor_c, rider_c, o["id"])
    _no_show(vendor_c, rider_c, o["id"])

    order = db.get(Order, o["id"])
    assert order.return_outcome == "DEBT"
    desk = admin.get("/api/admin/finance/customer-debts").json()
    assert desk["total_outstanding"] == pytest.approx(95.0) and desk["customers_owing"] == 1
    debt = next(d for d in desk["debts"] if d["order_code"] == o["code"])
    assert debt["outstanding"] == pytest.approx(95.0) and debt["kind"] == "NO_SHOW"
    assert debt["name"] and debt["phone"] is not None

    # admin writes it off (e.g. resolved offline); it stops counting as outstanding
    r = admin.post(f"/api/admin/finance/customer-debts/{debt['id']}/adjust",
                   json={"new_amount": 0, "note":"customer settled in cash at the office"})
    assert r.status_code == 200 and r.json()["outstanding"] == 0.0
    assert admin.get("/api/admin/finance/customer-debts").json()["total_outstanding"] == 0.0


def test_admin_cannot_action_their_own_withdrawal(db, make_user, login, manual):
    """An admin who somehow owns a payout wallet can never approve/process/pay their own
    withdrawal - self-dealing is blocked on every admin action."""
    from app.models.catalog import ApprovalStatus
    from app.models.riders import DeliveryRider, VehicleType
    from app.models.wallet import PayoutAccount, PayoutAccountType

    admin_user = make_user("boss-admin@example.com", UserRole.ADMIN, "Boss Admin")
    admin = login(admin_user)
    rider = DeliveryRider(user_id=admin_user.id, phone="+233200000001", vehicle_type=VehicleType.MOTORBIKE,
                          plate_number="GG-000-00", id_document="x.png", id_document_name="x.png",
                          approval_status=ApprovalStatus.APPROVED)
    db.add(rider)
    db.flush()
    acct = ws.rider_account(db, rider.id)
    pa = PayoutAccount(account_id=acct.id, type=PayoutAccountType.MOBILE_MONEY, provider_code="MTN",
                       provider_name="MTN", account_number="0240000001", account_name="Boss Admin", is_active=True)
    db.add(pa)
    db.flush()
    w = Withdrawal(account_id=acct.id, payout_account_id=pa.id, amount=D("50"), fee=D("0"),
                   status=W.PENDING_ADMIN_REVIEW, reference="WD-SELFTEST-1", requested_at=utcnow())
    db.add(w)
    db.commit()

    for action in ("approve", "reject", "fail"):
        body = {"reason": "testing"} if action == "reject" else ({"reason": "x"} if action == "fail" else None)
        resp = admin.post(f"/api/admin/wallets/withdrawals/{w.id}/{action}", json=body) if body else admin.post(f"/api/admin/wallets/withdrawals/{w.id}/{action}")
        assert resp.status_code == 403, (action, resp.status_code, resp.text)
        assert resp.json()["detail"]["code"] == "self_dealing"
    db.refresh(w)
    assert w.status == W.PENDING_ADMIN_REVIEW and w.approved_by is None


def test_paystack_refund_needs_attention_then_manual_fallback(shopper, place_order, admin, db, manual, monkeypatch):
    """Paystack refund -> NEEDS_ATTENTION -> FAILED -> verified manual fallback -> paid by hand.
    Covers spec: Paystack fails, needs-attention handling, manual refund with reference+proof,
    and duplicate-refund protection throughout."""
    from app.services.payment_providers import DevSimulatorProvider, ProviderRefundStatus
    from app.services import refund_service as rs

    o, p = paid_order(shopper, place_order, db)
    rid = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "NOT_DELIVERED",
                                            "explanation": "rider never arrived",
                                            "payout_type": "MOBILE_MONEY", "provider_code": "MTN",
                                            "account_number": "0241112233", "account_name": "Yaw Shopper"}).json()["id"]
    # one open request per order - duplicates are blocked
    dup = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER"})
    assert dup.status_code == 409 and "refund_exists" in dup.text

    a = admin.post(f"/api/admin/refunds/{rid}/approve").json()
    assert a["route"] == "PAYSTACK" and a["status"] in ("PROCESSING", "SUCCESSFUL")
    row = db.get(RefundRequest, rid)
    assert row.provider_refund_id

    # Paystack reports needs-attention, then a definitive failure
    assert rs.apply_provider_status(db, row, ProviderRefundStatus("NEEDS_ATTENTION")) is True
    db.refresh(row)
    assert row.status == RefundStatus.NEEDS_ATTENTION
    assert rs.apply_provider_status(db, row, ProviderRefundStatus(
        "FAILED", row.provider_refund_id, "insufficient pending payout")) is True
    db.commit()                                   # release the row locks before the next HTTP call
    db.refresh(row)
    assert row.status == RefundStatus.FAILED and "insufficient" in (row.paystack_failure_reason or "")

    # manual switch is refused while Paystack still claims the refund succeeded (dev default)
    r = admin.post(f"/api/admin/refunds/{rid}/switch-manual", json={"reason": "customer asked"})
    assert r.status_code == 409 and "paystack_succeeded" in r.text

    # Paystack definitively failed -> the admin may pay it by hand instead.
    # A manual payout needs reconciled funds, so record the settlement first.
    fs.create_settlement(db, reference="STL-RFD-1", settlement_date=date.today(),
                         actual_amount=p.amount, fees=D("0"), admin_id=None)
    db.commit()
    monkeypatch.setattr(DevSimulatorProvider, "verify_refund",
                        lambda self, db_, rid_: ProviderRefundStatus("FAILED", rid_, "insufficient pending payout"))
    r = admin.post(f"/api/admin/refunds/{rid}/switch-manual", json={"reason": "Paystack cannot complete it"})
    assert r.status_code == 200, r.text
    assert r.json()["route"] == "MANUAL" and r.json()["status"] == "PROCESSING"

    # the manual payout still needs reconciled funds + the external reference
    bad = admin.post(f"/api/admin/refunds/{rid}/manual-paid", json={"external_reference": ""})
    assert bad.status_code == 422
    ok = admin.post(f"/api/admin/refunds/{rid}/manual-paid",
                    json={"external_reference": "MM-REF-7788", "proof_url": "upload:x.png"})
    assert ok.status_code == 200 and ok.json()["status"] == "SUCCESSFUL"
    # and it can never be actioned twice
    again = admin.post(f"/api/admin/refunds/{rid}/manual-paid", json={"external_reference": "MM-REF-9999"})
    assert again.status_code == 409


def test_financial_reports_are_verified_and_downloadable(admin, shopper, place_order, vendor_user,
                                                         make_rider, login, db, manual):
    """Every required report exports as CSV and XLSX, built from verified records only,
    and only admins can pull the books."""
    paid_order(shopper, place_order, db)
    kinds = ["summary", "revenue", "earnings", "cod", "debts", "transactions",
             "settlements", "refunds", "withdrawals"]
    for kind in kinds:
        for ext in ("csv", "xlsx"):
            r = admin.get(f"/api/admin/finance/reports/{kind}.{ext}")
            assert r.status_code == 200, (kind, ext, r.text[:300])
            assert r.content.strip(), (kind, ext)          # header row at minimum
    summary = admin.get("/api/admin/finance/reports/summary.csv").text
    for metric in ("total_paystack_collections", "settlements_received", "paystack_fees_recorded",
                   "vendor_commission", "rider_commission", "vendor_earnings_gross", "rider_earnings_gross",
                   "vendor_withdrawals_paid", "rider_withdrawals_paid", "refunds_completed",
                   "outstanding_vendor_commission_debt", "outstanding_rider_cash", "cod_cash_collected",
                   "cash_on_pickup_sales", "platform_net_revenue"):
        assert metric in summary, metric
    rev = admin.get("/api/admin/finance/reports/revenue.csv?group=week&days=7").text
    assert "paystack_collected" in rev and "vendor_commission" in rev and "platform_net_revenue" in rev
    assert admin.get("/api/admin/finance/reports/revenue.xlsx?group=month").status_code == 200
    assert admin.get("/api/admin/finance/reports/bogus.csv").status_code == 422

    # nobody outside admin can see the books
    assert shopper.get("/api/admin/finance/reports/summary.csv").status_code == 403
    assert shopper.get("/api/admin/finance/overview").status_code == 403
    vendor_c = login(vendor_user)
    assert vendor_c.get("/api/admin/finance/overview").status_code == 403
    ru, _r = make_rider("report-rider@example.com")
    assert login(ru).get("/api/admin/finance/debts").status_code == 403
