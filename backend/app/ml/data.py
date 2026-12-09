"""Training-data builders for the ML engine. Every feature is computed only from
information that existed at prediction time — no target leakage."""
from bisect import bisect_left
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.orders import Order, OrderItem, OrderStatus

RESOLVED_GOOD = {OrderStatus.DELIVERED, OrderStatus.COLLECTED, OrderStatus.RETURNED_TO_VENDOR}
RESOLVED_BAD = {OrderStatus.CANCELLED, OrderStatus.PAYMENT_FAILED}
OPEN_STATUSES = {OrderStatus.PENDING_PAYMENT, OrderStatus.PLACED, OrderStatus.PAID, OrderStatus.CONFIRMED,
                 OrderStatus.PREPARING, OrderStatus.READY_FOR_PICKUP, OrderStatus.RIDER_ASSIGNED,
                 OrderStatus.PICKED_UP, OrderStatus.OUT_FOR_DELIVERY, OrderStatus.RIDER_ARRIVED}


def _order_rows(db: Session) -> list[Order]:
    return list(db.scalars(select(Order).where(Order.status.in_(RESOLVED_GOOD | RESOLVED_BAD)).order_by(Order.created_at)))


def _history_index(orders: list[Order]):
    """entity_id -> (sorted timestamps, prefix-count of bad outcomes) for prior-count lookups."""
    raw: dict = defaultdict(lambda: defaultdict(list))
    for o in orders:
        bad = o.status in RESOLVED_BAD
        raw["c"][o.customer_id].append((o.created_at, bad))
        raw["v"][o.vendor_id].append((o.created_at, bad))
    out = {"c": {}, "v": {}}
    for kind, mapping in raw.items():
        for k, lst in mapping.items():
            lst.sort(key=lambda t: t[0])
            times = [t[0] for t in lst]
            pref = [0]
            for _, b in lst:
                pref.append(pref[-1] + int(b))
            out[kind][k] = (times, pref)
    return out["c"], out["v"]


def _prior(idx: dict, key, ts) -> tuple[int, int]:
    """(total prior events, prior bad events) strictly before ts."""
    e = idx.get(key)
    if not e:
        return 0, 0
    times, pref = e
    n = bisect_left(times, ts)
    return n, pref[n]


def history_context(db: Session, orders: list[Order] | None = None):
    """Shared lookups for cancellation features: entity history indexes + item counts."""
    orders = orders if orders is not None else _order_rows(db)
    cust_idx, vend_idx = _history_index(orders)
    item_counts = dict(db.execute(select(Order.id, func.count(OrderItem.id)).join(OrderItem, OrderItem.order_id == Order.id)
                                  .group_by(Order.id)).all())
    return cust_idx, vend_idx, item_counts


def cancellation_features(o: Order, cust_idx, vend_idx, item_counts) -> list[float]:
    ts = o.created_at
    cp, cb = _prior(cust_idx, o.customer_id, ts)
    vp, vb = _prior(vend_idx, o.vendor_id, ts)
    return [ts.hour, ts.weekday(), int(ts.weekday() >= 5), int(o.fulfillment_type.value == "DELIVERY"),
            int(o.payment_mode == "COD"), int(o.scheduled_for is not None), float(o.total),
            float(o.delivery_fee or 0), float(o.discount or 0), int(item_counts.get(o.id, 0)),
            cp, cb, vp, vb]


CANCELLATION_FEATURES = ["hour", "dow", "weekend", "delivery", "cod", "scheduled", "total", "delivery_fee",
                         "discount", "item_count", "cust_prior_orders", "cust_prior_bad", "vend_prior_orders", "vend_prior_bad"]


def cancellation_frame(db: Session) -> tuple[list[str], list[list], list[int]]:
    """Features + labels for P(order goes wrong). Returns (feature_names, X, y)."""
    orders = _order_rows(db)
    cust_idx, vend_idx, item_counts = history_context(db, orders)
    X, y = [], []
    for o in orders:
        X.append(cancellation_features(o, cust_idx, vend_idx, item_counts))
        y.append(int(o.status in RESOLVED_BAD))
    return CANCELLATION_FEATURES, X, y


def _order_day_counts(db: Session) -> dict[tuple[int, object], int]:
    rows = db.execute(select(Order.vendor_id, func.date(Order.created_at), func.count())
                      .group_by(Order.vendor_id, func.date(Order.created_at))).all()
    return {(v, d): n for v, d, n in rows}


def demand_frame(db: Session, min_vendor_orders: int = 20) -> tuple[list[str], list[list], list[float], list[tuple[int, object]]]:
    """Per-vendor-per-day order counts for demand forecasting.
    Returns (feature_names, X, y, keys) where keys[i] = (vendor_id, date) for each row."""
    from app.models.catalog import ApprovalStatus, Vendor
    vendors = {v.id: v for v in db.scalars(select(Vendor).where(Vendor.approval_status == ApprovalStatus.APPROVED))}
    if not vendors:
        return [], [], [], []
    counts = _order_day_counts(db)
    names = ["dow", "vendor_age_days", "vend_avg_7d", "vend_avg_28d", "vend_total_prior"]
    X, y, keys = [], [], []
    for vid, v in vendors.items():
        order_days = sorted(d for (vv, d) in counts if vv == vid)
        if not order_days:
            continue
        total = sum(counts[(vid, d)] for d in order_days)
        if total < min_vendor_orders:
            continue
        first, last = order_days[0], order_days[-1]
        # every calendar day in the window — zero-order days are real demand signal
        prior: list[int] = []
        d = first
        while d <= last:
            if prior:
                last7 = prior[-7:]
                X.append([d.weekday(), (d - first).days, sum(last7) / len(last7),
                          sum(prior) / len(prior), sum(prior)])
                y.append(float(counts.get((vid, d), 0)))
                keys.append((vid, d))
            prior.append(counts.get((vid, d), 0))
            d += timedelta(days=1)
    return names, X, y, keys


def open_orders(db: Session) -> list[Order]:
    return list(db.scalars(select(Order).where(Order.status.in_(OPEN_STATUSES)).order_by(Order.created_at)))
