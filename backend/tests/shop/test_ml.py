"""ML engine: honest data gates, real training, registry lifecycle, admin endpoints."""
from datetime import timedelta

import pytest

from app.core.timeutil import utcnow
from sqlalchemy import select

from app.ml import engine, data
from app.models.ai import AiModel, AiTrainingRun
from app.models.orders import OrderStatus as S
from app.models.user import UserRole
from tests.shop.test_dispatch import C_NEAR, raw_order


@pytest.fixture()
def admin(make_user, login):
    return login(make_user("ml-admin@example.com", UserRole.ADMIN, "ML Admin"))


def _seed_orders(db, world, make_user, n_delivered=70, n_bad=12, days=30):
    """Resolved orders spread over `days`, across a few customers so history features vary."""
    customers = [make_user(f"ml-c{i}@example.com") for i in range(4)]
    now = utcnow()
    for i in range(n_delivered + n_bad):
        bad = i >= n_delivered
        status = S.CANCELLED if bad \
            else S.DELIVERED
        o = raw_order(db, world.near if i % 3 else world.far, customers[i % 4], C_NEAR, status=status)
        o.created_at = now - timedelta(days=(i * 7) % days, hours=i % 24)
        o.paid_at = o.created_at
        o.delivered_at = o.created_at + timedelta(minutes=40) if not bad else None
        db.add(o)
    db.commit()


def test_train_skips_when_data_is_insufficient(world, db):
    for key in engine.SPECS:
        run = engine.train(db, key, "test")
        assert run.status == "SKIPPED" and "insufficient_data" in (run.metrics or {}).get("reason", "")
        assert db.scalar(select(AiModel).where(AiModel.key == key)) is None


def test_cancellation_model_trains_and_registers(world, db, make_user):
    _seed_orders(db, world, make_user)
    run = engine.train(db, "order_cancellation", "test")
    assert run.status == "SUCCEEDED", run.error
    m = run.metrics
    assert {"accuracy", "precision", "recall", "f1", "baseline", "beats_baseline", "train_rows", "holdout_rows"} <= set(m)
    assert m["train_rows"] > 0 and m["holdout_rows"] > 0
    row = db.scalar(select(AiModel).where(AiModel.key == "order_cancellation"))
    assert row is not None and row.version == 1 and row.artifact_id
    assert row.status in ("ACTIVE", "CHALLENGER", "DRAFT")
    art = engine.load_active(db, "order_cancellation")
    if row.status == "ACTIVE":
        assert art is not None and "model" in art


def test_demand_model_trains_with_lowered_gate(world, db, make_user, monkeypatch):
    monkeypatch.setitem(engine.SPECS["vendor_demand"], "min_rows", 10)
    customers = [make_user(f"dm-c{i}@example.com") for i in range(2)]
    now = utcnow()
    for i in range(45):                                    # ~22 orders per vendor (gate is 20)
        o = raw_order(db, world.near if i % 2 else world.far, customers[i % 2], C_NEAR,
                      status=S.DELIVERED)
        o.created_at = now - timedelta(days=i % 15)
        db.add(o)
    db.commit()
    names, X, y, keys = data.demand_frame(db)
    assert len(X) >= 10 and all(k[0] in (world.near.id, world.far.id) for k in keys)
    run = engine.train(db, "vendor_demand", "test")
    assert run.status == "SUCCEEDED", run.error
    assert "mae" in run.metrics and "baseline" in run.metrics


def test_cancellation_risks_scores_open_orders(world, db, make_user):
    _seed_orders(db, world, make_user, n_delivered=70, n_bad=12)
    engine.train(db, "order_cancellation", "test")
    row = db.scalar(select(AiModel).where(AiModel.key == "order_cancellation",
                                                                 AiModel.status == "ACTIVE"))
    if row is None:                                          # model didn't qualify — nothing to score
        assert engine.cancellation_risks(db)["available"] is False
        return
    o = raw_order(db, world.near, make_user("ml-open@example.com"), C_NEAR,
                  status=S.PLACED)
    db.commit()
    out = engine.cancellation_risks(db)
    assert out["available"] and any(r["order_id"] == o.id and 0 <= r["risk"] <= 1 for r in out["orders"])


def test_engine_endpoints(admin, world, db):
    assert admin.get("/api/admin/ai/engine/overview").status_code == 200
    r = admin.get("/api/admin/ai/engine/overview").json()
    assert {m["key"] for m in r["models"]} == {"order_cancellation", "vendor_demand"}
    assert all("versions" in m and "active" in m for m in r["models"])
    assert admin.get("/api/admin/ai/engine/models").json()["models"] == []
    assert admin.get("/api/admin/ai/intelligence", params={"days": 400}).status_code == 422
    assert admin.get("/api/admin/ai/predictions").status_code == 200
    assert admin.get("/api/admin/ai/activity").status_code == 200


def test_train_endpoint_runs_in_background_and_is_admin_only(admin, shopper, client, world, db):
    r = admin.post("/api/admin/ai/engine/models/order_cancellation/train")
    assert r.status_code == 200 and r.json()["started"] is True
    runs = db.scalars(select(AiTrainingRun)
                      .where(AiTrainingRun.model_key == "order_cancellation")).all()
    assert runs and runs[-1].status in ("RUNNING", "SUCCEEDED", "SKIPPED", "FAILED")
    assert admin.post("/api/admin/ai/engine/models/nope/train").status_code == 404
    assert shopper.post("/api/admin/ai/engine/models/order_cancellation/train").status_code == 403
    assert client.post("/api/admin/ai/engine/models/order_cancellation/train").status_code == 401


def test_intelligence_reports_real_aggregates(admin, world, db, make_user):
    cust = make_user("ml-intel@example.com")
    o = raw_order(db, world.near, cust, C_NEAR,
                  status=S.DELIVERED)
    o.items[0].menu_item_id = world.spicy.id
    o.created_at = utcnow() - timedelta(days=2)
    db.commit()
    r = admin.get("/api/admin/ai/intelligence", params={"days": 30}).json()
    assert r["customers"]["active"] == 1 and r["customers"]["avg_orders_per_customer"] == 1.0
    assert r["top_dishes"] and r["top_dishes"][0]["orders"] == 1
    assert len(r["orders_by_hour"]) == 24
    assert "ml-intel@example.com" not in str(r)


def test_predictions_labels_measured_vs_model(admin, world, db, make_user):
    cust = make_user("ml-pred@example.com")
    o = raw_order(db, world.near, cust, C_NEAR,
                  status=S.DELIVERED)
    o.created_at = utcnow() - timedelta(days=1)
    o.delivered_at = o.created_at + timedelta(minutes=35)
    db.commit()
    r = admin.get("/api/admin/ai/predictions", params={"days": 30}).json()
    assert r["order_outcomes"]["completed"] == 1
    assert r["delivery_times"]["samples"] == 1 and r["delivery_times"]["avg_minutes"] == 35.0
    assert r["busy_periods"]["note"].startswith("Historical")
    assert r["cancellation_model"]["available"] is False                     # no active model: honest, not fake
    assert r["demand_forecast"]["available"] is False
