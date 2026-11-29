"""End-to-end coverage for the financial workflow spec (§22-23): the rider payout
lifecycle through the admin desk, full/partial customer refunds with duplicate
guards, and role isolation of every financial record.

Vendor-side payout scenarios live in test_finance.py / test_payouts.py; the Paystack
charge + webhook scenarios live in test_paystack.py. This file fills the remaining
gaps: riders requesting and receiving manual payouts, refund amount draw-down, and
cross-role access checks on payment/refund/wallet data.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.models.finance import RefundRequest, RefundStatus
from app.models.payments import Payment, PaymentStatus
from app.models.user import UserRole
from app.models.wallet import LedgerEntry, LedgerKind as K, Withdrawal
from app.services import finance_service as fs, refund_service as rs, wallet_service as ws
from tests.shop.test_finance import MOMO, credit, paid_order, withdraw
from tests.shop.test_wallet import deliver

D = Decimal


@pytest.fixture()
def manual(monkeypatch):
    """PAYOUT_MODE=manual - what a Paystack Starter account requires."""
    monkeypatch.setattr(get_settings(), "payout_mode", "manual")
    monkeypatch.setattr(get_settings(), "payout_account_cooldown_hours", 0)


@pytest.fixture()
def admin(make_user, login):
    return login(make_user("wf-admin@example.com", UserRole.ADMIN, "Wf Admin"))


@pytest.fixture()
def rider_crew(world, vendor_user, make_rider, login, shopper):
    """A vendor+rider+shopper crew for delivery orders."""
    ru, rider = make_rider("wf-rider@example.com", name="Efua Rider")
    return SimpleNamespace(w=world, vendor=login(vendor_user), rider_user=ru, rider=rider,
                           shopper=shopper, login=login, vendor_user=vendor_user)


def rider_client(crew):
    return crew.login(crew.rider_user)


def rider_payout_setup(crew, db, amount=50):
    """Give the rider withdrawable money and a MoMo payout account."""
    acct = ws.rider_account(db, crew.rider.id)
    db.commit()
    credit(db, acct, amount)
    rc = rider_client(crew)
    r = rc.put("/api/rider/wallet/payout-account", json=MOMO)
    assert r.status_code == 200, r.text
    return acct, rc


# ---------------------------------------------------------------- rider payouts
def test_rider_earns_from_a_delivery_then_gets_paid_out(rider_crew, place_order, db, manual, admin):
    """Rider earns on delivery -> requests a withdrawal -> admin approves, sends by hand
    and records the external reference. The whole manual lifecycle, for a RIDER."""
    crew = rider_crew
    deliver(crew, place_order())
    # the online payment must be settled before the admin can pay anyone out of it
    p = db.scalar(select(Payment).where(Payment.status == PaymentStatus.SUCCESS))
    fs.create_settlement(db, reference="STL-WF-RIDER", settlement_date=date.today(),
                         actual_amount=p.amount, admin_id=None)
    db.commit()
    rc = rider_client(crew)
    wallet = rc.get("/api/rider/wallet").json()
    assert wallet["balance"]["pending"] == pytest.approx(4.0)          # 80% of the GH₵5 delivery fee, still held
    assert wallet["balance"]["lifetime_earnings"] == pytest.approx(4.0)

    acct, rc = rider_payout_setup(crew, db, amount=50)
    r = withdraw(rc, 30, prefix="/api/rider")
    assert r.status_code == 201, r.text
    wid = r.json()["id"]
    assert r.json()["status"] == "PENDING_ADMIN_REVIEW"
    assert ws.balances(db, acct.id)["available"] == D("20.00")          # GH₵50 credited - GH₵30 reserved

    # the admin desk sees it as a RIDER request with the masked MoMo destination
    rows = admin.get("/api/admin/wallets/withdrawals", params={"owner_type": "RIDER"}).json()
    row = next(x for x in rows if x["id"] == wid)
    assert row["owner_type"] == "RIDER" and row["payout_account_masked"].endswith("4567")

    # nothing is sent until the admin confirms it, with the external reference
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/paid",
                      json={"external_reference": ""}).status_code == 422
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/approve").json()["status"] == "APPROVED"
    assert admin.post(f"/api/admin/wallets/withdrawals/{wid}/processing").json()["status"] == "PROCESSING"
    done = admin.post(f"/api/admin/wallets/withdrawals/{wid}/paid",
                      json={"external_reference": "MM-RIDER-77881"}).json()
    assert done["status"] == "SUCCESS" and done["external_reference"] == "MM-RIDER-77881"
    assert ws.balances(db, acct.id)["available"] == D("20.00")
    # and the rider can never withdraw more than is actually available
    too_much = withdraw(rc, 25, prefix="/api/rider")
    assert too_much.status_code == 422 and "too_much" in too_much.text


def test_admin_reject_and_fail_release_a_riders_reserved_money(rider_crew, db, manual, admin):
    """Rejected and failed rider payouts return the reserved amount to the wallet."""
    crew = rider_crew
    acct, rc = rider_payout_setup(crew, db, amount=50)

    w1 = withdraw(rc, 30, prefix="/api/rider").json()["id"]
    assert admin.post(f"/api/admin/wallets/withdrawals/{w1}/reject",
                      json={"reason": "wrong MoMo number"}).json()["status"] == "REJECTED"
    assert ws.balances(db, acct.id)["available"] == D("50.00")

    w2 = withdraw(rc, 30, prefix="/api/rider").json()["id"]
    admin.post(f"/api/admin/wallets/withdrawals/{w2}/approve")
    admin.post(f"/api/admin/wallets/withdrawals/{w2}/processing")
    assert admin.post(f"/api/admin/wallets/withdrawals/{w2}/fail",
                      json={"reason": "MoMo wallet not found"}).json()["status"] == "FAILED"
    assert ws.balances(db, acct.id)["available"] == D("50.00")
    assert db.scalar(select(func.count()).select_from(Withdrawal)
                     .where(Withdrawal.id.in_([w1, w2]))) == 2
    reversals = db.scalars(select(LedgerEntry).where(LedgerEntry.kind == K.WITHDRAWAL_REVERSAL,
                                                     LedgerEntry.account_id == acct.id)).all()
    assert len(reversals) == 2 and all(e.amount == D("30.00") for e in reversals)


def test_riders_cannot_action_admin_payout_endpoints(rider_crew, db, manual):
    """A rider can never approve/process/pay/fail/reject a payout - not even their own."""
    crew = rider_crew
    _acct, rc = rider_payout_setup(crew, db, amount=50)
    wid = withdraw(rc, 30, prefix="/api/rider").json()["id"]
    for action in ("approve", "processing", "paid", "fail", "reject"):
        r = rc.post(f"/api/admin/wallets/withdrawals/{wid}/{action}", json={"reason": "x"})
        assert r.status_code == 403, (action, r.status_code)
    # and the rider's own withdrawal list shows the request - to them, not to admins-via-rider
    assert rc.get("/api/rider/wallet/withdrawals").json()[0]["id"] == wid


# ---------------------------------------------------------------- refunds: full, partial, capped
def test_full_refund_then_partial_refunds_draw_down_the_remainder(shopper, place_order, admin, db, manual):
    """A refund request with no amount means 'everything still refundable'. After a partial
    refund succeeds, the next request is capped at what is actually left - never more."""
    o, _p = paid_order(shopper, place_order, db)                        # GH₵95 paid online

    # a second open request on the same order is refused while one is pending
    first = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER",
                                               "explanation": "full amount please"}).json()
    assert first["requested_amount"] == pytest.approx(95.0)             # no amount -> the full paid total
    dup = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER"})
    assert dup.status_code == 409 and "refund_exists" in dup.text

    # admin approves a PARTIAL amount of the full request
    a = admin.post(f"/api/admin/refunds/{first['id']}/approve",
                   json={"amount": "40"}).json()
    assert a["approved_amount"] == pytest.approx(40.0)
    rs.verify_open_refunds(db)
    db.expire_all()
    assert db.get(RefundRequest, first["id"]).status == RefundStatus.SUCCESSFUL

    # only GH₵55 remains refundable: asking for more is refused, asking for exactly 55 works
    over = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER", "amount": "56"})
    assert over.status_code == 422
    second = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER",
                                                "amount": "55"}).json()
    assert second["requested_amount"] == pytest.approx(55.0)
    admin.post(f"/api/admin/refunds/{second['id']}/approve")
    rs.verify_open_refunds(db)
    db.expire_all()
    assert db.get(RefundRequest, second["id"]).status == RefundStatus.SUCCESSFUL
    # the whole GH₵95 is back: no third refund can ever be requested
    third = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER", "amount": "0.01"})
    assert third.status_code in (409, 422)


# ---------------------------------------------------------------- isolation of financial records
def test_payment_and_refund_records_are_invisible_to_other_customers(shopper, place_order, make_user,
                                                                    login, db, manual):
    """Customer A's payments/refunds never leak to customer B."""
    o, p = paid_order(shopper, place_order, db)
    rid = shopper.post("/api/refunds", data={"order_id": str(o["id"]), "reason": "OTHER",
                                             "amount": "10"}).json()["id"]
    other = login(make_user("nosy2@example.com", name="Nosy Customer"))

    # payment history is scoped to the owner
    mine = {x["reference"] for x in shopper.get("/api/payments").json()}
    theirs = other.get("/api/payments").json()
    assert p.reference in mine and all(x["reference"] not in mine for x in theirs)
    # cannot verify someone else's order payment, by order id or by reference
    assert other.get(f"/api/payments/orders/{o['id']}/verify").status_code == 404
    assert other.get(f"/api/payments/by-reference/{p.reference}/verify").status_code == 404
    # cannot read, cancel or otherwise touch someone else's refund
    assert other.get(f"/api/refunds/{rid}").status_code == 404
    assert other.post(f"/api/refunds/{rid}/cancel").status_code == 404


def test_riders_and_vendors_cannot_reach_each_others_or_admin_money(world, vendor_user, make_rider,
                                                                    login, db, manual, admin):
    """Every financial surface is role-gated: rider<->vendor wallets are separate worlds,
    and neither can touch the admin books."""
    ru, _r = make_rider("iso-rider2@example.com")
    rc, vc = login(ru), login(vendor_user)
    assert rc.get("/api/vendor/wallet").status_code in (403, 404)
    assert vc.get("/api/rider/wallet").status_code in (403, 404)
    assert rc.get("/api/admin/wallets/overview").status_code == 403
    assert vc.get("/api/admin/wallets/overview").status_code == 403
    assert rc.get("/api/admin/finance/overview").status_code == 403
    assert vc.get("/api/admin/finance/reports/summary.csv").status_code == 403
    assert rc.get("/api/admin/finance/reports/revenue.xlsx").status_code == 403
    # admin endpoints still work for the admin (sanity)
    assert admin.get("/api/admin/finance/overview").status_code == 200
