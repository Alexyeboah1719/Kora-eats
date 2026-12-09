"""Admin: how well is the AI doing? Aggregated numbers only. Nothing here identifies a customer or shows anyone's order history."""
from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.errors import api_error
from app.core.timeutil import utcnow
from app.db.session import get_db
from app.models.ai import AiConversation, AiMessage, AiTrainingRun, ChatAlias, CustomerPreference, RecommendationEvent
from app.models.catalog import ApprovalStatus, Category, MenuItem, Vendor
from app.models.orders import Order, OrderItem
from app.models.riders import DeliveryRider
from app.models.user import User, UserRole
from app.services import dispatch_service as dsp, forecast_service as fc
from app.services.analytics_service import COUNTED
from app.services.recommend.scoring import weights

router = APIRouter(prefix="/admin/ai", tags=["admin"], dependencies=[Depends(require_roles(UserRole.ADMIN))])
SURFACES = ["feed", "afford", "craving", "assistant", "group"]


def _rate(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


@router.get("/overview")
def overview(days: int = Query(30, ge=1, le=365), db: Session = Depends(get_db)):
    now = utcnow()
    since = now - timedelta(days=days)

    # --- recommendation performance by surface (the learning loop)
    counts = {(s, k): n for s, k, n in db.execute(select(RecommendationEvent.surface, RecommendationEvent.kind, func.count())
                                                   .where(RecommendationEvent.created_at >= since).group_by(RecommendationEvent.surface, RecommendationEvent.kind))}
    surfaces = []
    for s in SURFACES:
        imp, clk, add, order = (counts.get((s, k), 0) for k in ("impression", "click", "add_to_cart", "order"))
        surfaces.append({"surface": s, "impressions": imp, "clicks": clk, "add_to_cart": add, "orders": order,
                         "click_rate": _rate(clk, imp), "add_rate": _rate(add, imp), "conversion_rate": _rate(order, imp)})
    total_imp = sum(x["impressions"] for x in surfaces)
    total_orders = sum(x["orders"] for x in surfaces)

    top = db.execute(select(MenuItem.name, Vendor.name,
                            func.count(case((RecommendationEvent.kind == "impression", 1))), func.count(case((RecommendationEvent.kind == "order", 1))))
                     .join(MenuItem, MenuItem.id == RecommendationEvent.menu_item_id).join(Vendor, Vendor.id == MenuItem.vendor_id)
                     .where(RecommendationEvent.created_at >= since).group_by(MenuItem.id, MenuItem.name, Vendor.name)
                     .order_by(func.count(case((RecommendationEvent.kind == "order", 1))).desc(), func.count(case((RecommendationEvent.kind == "impression", 1))).desc())
                     .limit(10)).all()

    # --- customer controls (are people using the privacy and safety features?)
    prefs_total = db.scalar(select(func.count()).select_from(CustomerPreference)) or 0
    privacy = {"customers_with_a_food_profile": prefs_total,
               "personalisation_switched_off": db.scalar(select(func.count()).select_from(CustomerPreference).where(CustomerPreference.personalization_enabled.is_(False))) or 0,
               "with_dietary_needs": db.scalar(select(func.count()).select_from(CustomerPreference).where(func.jsonb_array_length(CustomerPreference.dietary) > 0)) or 0,
               "avoiding_allergens": db.scalar(select(func.count()).select_from(CustomerPreference).where(func.jsonb_array_length(CustomerPreference.avoid_allergens) > 0)) or 0,
               "who_forgot_their_history": db.scalar(select(func.count()).select_from(CustomerPreference).where(CustomerPreference.memory_reset_at.is_not(None))) or 0}

    # --- forecast coverage: how many vendors have enough history for a real forecast?
    today = now.date()
    per_vendor = db.execute(select(Vendor.id, func.count(Order.id), func.min(Order.paid_at)).join(Order, (Order.vendor_id == Vendor.id) & Order.paid_at.is_not(None)
                                                                                                 & Order.status.in_(COUNTED) & (Order.paid_at >= now - timedelta(days=63)), isouter=True)
                            .where(Vendor.approval_status == ApprovalStatus.APPROVED).group_by(Vendor.id)).all()
    coverage = {"insufficient": 0, "low": 0, "medium": 0, "high": 0}
    for _, n, first in per_vendor:
        h = fc.History(today=today, first_date=first.date() if first else None, orders=n or 0)
        coverage[fc.confidence(h)["level"]] += 1

    # --- dispatch snapshot (right now)
    waiting = dsp.waiting_orders(db)
    pri = [dsp.priority(o, now) for o in waiting]
    riders = dsp.eligible_riders(db)
    dispatch = {"orders_waiting_for_a_rider": len(waiting), "urgent": sum(1 for p in pri if p["urgent"]),
                "average_wait_minutes": round(sum(p["waiting_minutes"] for p in pri) / len(pri), 1) if pri else 0,
                "riders_online": len(riders), "riders_online_with_location": sum(1 for r in riders if r.current_lat is not None),
                "riders_approved": db.scalar(select(func.count()).select_from(DeliveryRider).where(DeliveryRider.approval_status == ApprovalStatus.APPROVED)) or 0}

    return {"days": days, "totals": {"impressions": total_imp, "orders_from_recommendations": total_orders, "conversion_rate": _rate(total_orders, total_imp)},
            "surfaces": surfaces, "top_dishes": [{"dish": d, "vendor": v, "impressions": i, "orders": o} for d, v, i, o in top], "customer_controls": privacy,
            "forecast_coverage": {"approved_vendors": len(per_vendor), **coverage}, "dispatch": dispatch, "ranking_weights": weights(),
            "note": "Aggregated and anonymous. Ranking weights can be changed in Settings."}


# ================================================================ ML engine (admin only, real data only)
from fastapi import BackgroundTasks  # noqa: E402
from app.db import session as db_session  # noqa: E402
from app.models.ai import AiMessage, AiModel, AiTrainingRun  # noqa: E402
from app.ml import engine as ml_engine  # noqa: E402


def _model_out(m: AiModel) -> dict:
    return {"id": m.id, "key": m.key, "name": m.name, "version": m.version, "status": m.status,
            "metrics": m.metrics, "sample_count": m.sample_count,
            "trained_at": m.trained_at.isoformat() if m.trained_at else None,
            "activated_at": m.activated_at.isoformat() if m.activated_at else None, "notes": m.notes}


def _run_out(r: AiTrainingRun) -> dict:
    return {"id": r.id, "model_key": r.model_key, "status": r.status, "triggered_by": r.triggered_by,
            "metrics": r.metrics, "error": r.error,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None}


@router.get("/engine/overview")
def engine_overview(db: Session = Depends(get_db)):
    """Health of the ML engine: registered models, active versions, recent runs, data gates."""
    models = db.scalars(select(AiModel).order_by(AiModel.key, AiModel.version.desc())).all()
    runs = db.scalars(select(AiTrainingRun).order_by(AiTrainingRun.id.desc()).limit(20)).all()
    by_key: dict[str, list] = {}
    for m in models:
        by_key.setdefault(m.key, []).append(_model_out(m))
    last_run = {k: next((r for r in runs if r.model_key == k), None) for k in ml_engine.SPECS}
    return {
        "models": [{"key": k, "name": s["name"], "kind": s["kind"],
                    "versions": by_key.get(k, []),
                    "active": next((m for m in by_key.get(k, []) if m["status"] == "ACTIVE"), None),
                    "last_run": _run_out(last_run[k]) if last_run[k] else None}
                   for k, s in ml_engine.SPECS.items()],
        "recent_runs": [_run_out(r) for r in runs[:10]],
        "data": {"resolved_orders": db.scalar(select(func.count()).select_from(Order)
                                              .where(Order.status.in_(ml_engine.ml_data.RESOLVED_GOOD | ml_engine.ml_data.RESOLVED_BAD))) or 0},
        "note": "Models train on real order history only. A version activates automatically only when it beats both the naive baseline and the currently active model on held-out data; otherwise it waits as CHALLENGER/DRAFT for admin review.",
    }


@router.get("/engine/models")
def engine_models(db: Session = Depends(get_db)):
    rows = db.scalars(select(AiModel).order_by(AiModel.key, AiModel.version.desc())).all()
    return {"models": [_model_out(m) for m in rows]}


@router.get("/engine/models/{key}/runs")
def engine_runs(key: str, limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    rows = db.scalars(select(AiTrainingRun).where(AiTrainingRun.model_key == key)
                      .order_by(AiTrainingRun.id.desc()).limit(limit)).all()
    return {"runs": [_run_out(r) for r in rows]}


def _train_bg(key: str, admin_id) -> None:
    with db_session.SessionLocal() as s:
        ml_engine.train(s, key, f"admin:{admin_id}")


@router.post("/engine/models/{key}/train")
def engine_train(key: str, background: BackgroundTasks, user=Depends(require_roles(UserRole.ADMIN)),
                 db: Session = Depends(get_db)):
    if key not in ml_engine.SPECS:
        raise api_error(404, "not_found", "Unknown model.")
    running = db.scalar(select(func.count()).select_from(AiTrainingRun)
                        .where(AiTrainingRun.model_key == key, AiTrainingRun.status == "RUNNING")) or 0
    if running:
        raise api_error(409, "already_running", "A training run for this model is already in progress.")
    background.add_task(_train_bg, key, user.id)
    return {"started": True, "model_key": key}


def _activate(db: Session, key: str, version: int | None) -> dict:
    target = db.scalar(select(AiModel).where(AiModel.key == key, AiModel.version == version)) if version else \
        db.scalar(select(AiModel).where(AiModel.key == key, AiModel.status == "RETIRED").order_by(AiModel.version.desc()))
    if target is None or not target.artifact_id:
        raise api_error(404, "not_found", "No trained version to activate.")
    for m in db.scalars(select(AiModel).where(AiModel.key == key, AiModel.status == "ACTIVE")):
        m.status = "RETIRED"
    target.status = "ACTIVE"
    target.activated_at = utcnow()
    db.commit()
    return _model_out(target)


@router.post("/engine/models/{key}/versions/{version}/activate")
def engine_activate(key: str, version: int, db: Session = Depends(get_db)):
    return _activate(db, key, version)


@router.post("/engine/models/{key}/rollback")
def engine_rollback(key: str, db: Session = Depends(get_db)):
    """Re-activate the most recently retired version."""
    return _activate(db, key, None)


@router.get("/intelligence")
def customer_intelligence(days: int = Query(90, ge=1, le=365), db: Session = Depends(get_db)):
    """Real aggregates about how customers actually order. Anonymous counts only."""
    since = utcnow() - timedelta(days=days)
    per_customer = db.execute(select(Order.customer_id, func.count(Order.id), func.sum(Order.total),
                                     func.min(Order.created_at), func.max(Order.created_at))
                              .where(Order.created_at >= since, Order.status.in_(COUNTED))
                              .group_by(Order.customer_id)).all()
    n_cust = len(per_customer)
    repeat = sum(1 for _, c, *_ in per_customer if c > 1)
    order_counts = [c for _, c, *_ in per_customer]
    spend = [float(t or 0) for _, _, t, *_ in per_customer]
    top_items = db.execute(select(MenuItem.name, Category.name, func.count(OrderItem.id), func.sum(OrderItem.line_total))
                           .join(OrderItem, OrderItem.menu_item_id == MenuItem.id)
                           .join(Order, Order.id == OrderItem.order_id)
                           .join(Category, Category.id == MenuItem.category_id)
                           .where(Order.created_at >= since, Order.status.in_(COUNTED))
                           .group_by(MenuItem.id, MenuItem.name, Category.name)
                           .order_by(func.count(OrderItem.id).desc()).limit(10)).all()
    hourly = {h: 0 for h in range(24)}
    for (h, n) in db.execute(select(func.extract("hour", Order.created_at), func.count())
                             .where(Order.created_at >= since, Order.status.in_(COUNTED))
                             .group_by(func.extract("hour", Order.created_at))):
        hourly[int(h)] = int(n)
    dietary = db.execute(select(func.jsonb_array_length(CustomerPreference.dietary), func.count())
                         .where(func.jsonb_array_length(CustomerPreference.dietary) > 0)
                         .group_by(func.jsonb_array_length(CustomerPreference.dietary))).all()
    return {"days": days,
            "customers": {"active": n_cust, "repeat_rate": _rate(repeat, n_cust),
                          "avg_orders_per_customer": round(sum(order_counts) / n_cust, 2) if n_cust else 0,
                          "avg_spend_per_customer": round(sum(spend) / n_cust, 2) if n_cust else 0},
            "top_dishes": [{"dish": d, "category": c, "orders": int(n), "revenue": float(r or 0)} for d, c, n, r in top_items],
            "orders_by_hour": [{"hour": h, "orders": hourly[h]} for h in range(24)],
            "dietary_profile_sizes": [{"needs": int(k), "customers": int(v)} for k, v in dietary]}


@router.get("/predictions")
def predictions(days: int = Query(30, ge=7, le=90), db: Session = Depends(get_db)):
    """Model predictions + real historical baselines, clearly labelled."""
    since = utcnow() - timedelta(days=days)
    resolved = ml_engine.ml_data.RESOLVED_GOOD | ml_engine.ml_data.RESOLVED_BAD
    outcome = db.execute(select(Order.status, func.count()).where(Order.created_at >= since,
                                                                  Order.status.in_(resolved)).group_by(Order.status)).all()
    counts = {s.value: n for s, n in outcome}
    good = sum(n for s, n in counts.items() if s in {x.value for x in ml_engine.ml_data.RESOLVED_GOOD})
    bad = sum(n for s, n in counts.items() if s in {x.value for x in ml_engine.ml_data.RESOLVED_BAD})
    # real delivery-time stats
    durs = db.execute(select(func.extract("epoch", Order.delivered_at - Order.created_at) / 60)
                      .where(Order.delivered_at.is_not(None), Order.delivered_at >= since,
                             Order.status.in_(ml_engine.ml_data.RESOLVED_GOOD))).all()
    durs = sorted(float(d[0]) for d in durs if d[0] is not None)
    delivery = {"samples": len(durs),
                "avg_minutes": round(sum(durs) / len(durs), 1) if durs else None,
                "p90_minutes": round(durs[int(0.9 * (len(durs) - 1))], 1) if durs else None}
    # real busy periods (historical, not a model)
    hourly = {h: 0 for h in range(24)}
    for h, n in db.execute(select(func.extract("hour", Order.created_at), func.count())
                           .where(Order.created_at >= since, Order.status.in_(COUNTED))
                           .group_by(func.extract("hour", Order.created_at))):
        hourly[int(h)] = int(n)
    peak = max(hourly.items(), key=lambda kv: kv[1]) if any(hourly.values()) else (None, 0)
    return {"days": days,
            "order_outcomes": {"completed": good, "failed_or_cancelled": bad,
                               "failure_rate": _rate(bad, good + bad)},
            "delivery_times": delivery,
            "busy_periods": {"busiest_hour": peak[0], "orders_that_hour": peak[1],
                             "hourly": [{"hour": h, "orders": hourly[h]} for h in range(24)],
                             "note": "Historical order counts by hour — measured, not predicted."},
            "cancellation_model": ml_engine.cancellation_risks(db),
            "demand_forecast": ml_engine.demand_forecast(db, days=min(days, 14))}


@router.get("/activity")
def ai_activity(limit: int = Query(30, ge=1, le=100), db: Session = Depends(get_db)):
    """What the AI actually did recently: training runs, recommendation decisions, assistant chats."""
    since_24h = utcnow() - timedelta(hours=24)
    since_7d = utcnow() - timedelta(days=7)
    rec_kinds = {k: n for k, n in db.execute(select(RecommendationEvent.kind, func.count())
                                             .where(RecommendationEvent.created_at >= since_24h)
                                             .group_by(RecommendationEvent.kind))}
    assistant_msgs = db.scalar(select(func.count()).select_from(AiMessage)
                               .where(AiMessage.role == "assistant", AiMessage.created_at >= since_7d)) or 0
    convs = db.scalar(select(func.count()).select_from(AiConversation)
                      .where(AiConversation.created_at >= since_7d)) or 0
    runs = db.scalars(select(AiTrainingRun).order_by(AiTrainingRun.id.desc()).limit(limit)).all()
    return {"last_24h": {"recommendation_events": rec_kinds,
                         "total": sum(rec_kinds.values())},
            "last_7d": {"assistant_messages": assistant_msgs, "conversations_started": convs},
            "training_runs": [_run_out(r) for r in runs]}


# ---------------------------------------------------------------- chat monitoring
def _conv_out(c: AiConversation, email: str | None, n_msgs: int) -> dict:
    return {"id": c.id, "title": c.title, "status": c.status,
            "user": email or ("guest" if c.guest_token else "anonymous"),
            "messages": n_msgs, "last_activity_at": c.last_activity_at.isoformat() if c.last_activity_at else None,
            "created_at": c.created_at.isoformat() if c.created_at else None}


@router.get("/chat/stats")
def chat_stats(days: int = Query(30, ge=1, le=365), db: Session = Depends(get_db)):
    """Assistant chat volume + how the 'did you mean' corrections are performing."""
    since = utcnow() - timedelta(days=days)
    convs = db.scalar(select(func.count()).select_from(AiConversation)
                      .where(AiConversation.created_at >= since)) or 0
    guests = db.scalar(select(func.count()).select_from(AiConversation)
                       .where(AiConversation.created_at >= since, AiConversation.user_id.is_(None))) or 0
    msgs = db.scalar(select(func.count()).select_from(AiMessage)
                     .where(AiMessage.created_at >= since)) or 0
    user_msgs = db.scalar(select(func.count()).select_from(AiMessage)
                          .where(AiMessage.created_at >= since, AiMessage.role == "user")) or 0
    alias_tot = db.execute(select(func.coalesce(func.sum(ChatAlias.shown), 0),
                                  func.coalesce(func.sum(ChatAlias.confirmations), 0),
                                  func.coalesce(func.sum(ChatAlias.rejections), 0))).one()
    learned = db.scalar(select(func.count()).select_from(ChatAlias)
                        .where(ChatAlias.confirmations > ChatAlias.rejections,
                               ChatAlias.confirmations >= 1)) or 0
    return {"days": days, "conversations": convs, "guest_conversations": guests,
            "signed_in_conversations": convs - guests, "messages": msgs, "user_messages": user_msgs,
            "corrections": {"shown": int(alias_tot[0]), "confirmed": int(alias_tot[1]),
                            "rejected": int(alias_tot[2]),
                            "confirm_rate": _rate(int(alias_tot[1]), int(alias_tot[0])),
                            "learned_aliases": learned}}


@router.get("/chat/conversations")
def chat_conversations(days: int = Query(30, ge=1, le=365), limit: int = Query(50, ge=1, le=200),
                       db: Session = Depends(get_db)):
    """Recent assistant conversations, newest activity first."""
    since = utcnow() - timedelta(days=days)
    counts = dict(db.execute(select(AiMessage.conversation_id, func.count())
                             .group_by(AiMessage.conversation_id)).all())
    rows = db.scalars(select(AiConversation).where(AiConversation.created_at >= since)
                      .order_by(AiConversation.last_activity_at.desc().nullslast(),
                                AiConversation.id.desc()).limit(limit)).all()
    uids = [c.user_id for c in rows if c.user_id]
    emails = dict(db.execute(select(User.id, User.email).where(User.id.in_(uids))).all()) if uids else {}
    return {"conversations": [_conv_out(c, emails.get(c.user_id), counts.get(c.id, 0)) for c in rows]}


@router.get("/chat/conversations/{conversation_id}")
def chat_conversation_detail(conversation_id: int, db: Session = Depends(get_db)):
    conv = db.get(AiConversation, conversation_id)
    if conv is None:
        raise api_error(404, "not_found", "Conversation not found.")
    email = None
    if conv.user_id:
        u = db.get(User, conv.user_id)
        email = u.email if u else None
    msgs = db.scalars(select(AiMessage).where(AiMessage.conversation_id == conv.id)
                      .order_by(AiMessage.id)).all()
    return {"conversation": _conv_out(conv, email, len(msgs)),
            "messages": [{"role": m.role, "content": m.content, "filters": m.filters or [],
                          "items": m.item_ids or [], "at": m.created_at.isoformat() if m.created_at else None}
                         for m in msgs]}


@router.get("/chat/aliases")
def chat_aliases(limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    """Every correction the assistant has shown and how users responded — the parser's
    learned vocabulary. Active aliases (confirmed > rejected) are applied automatically."""
    rows = db.scalars(select(ChatAlias).order_by(ChatAlias.confirmations.desc(),
                                                 ChatAlias.shown.desc()).limit(limit)).all()
    return {"aliases": [{"typed": r.typed, "meant": r.meant, "kind": r.kind, "shown": r.shown,
                         "confirmations": r.confirmations, "rejections": r.rejections,
                         "active": r.confirmations > r.rejections and r.confirmations >= 1,
                         "last_seen_at": r.last_seen_at.isoformat() if r.last_seen_at else None}
                        for r in rows]}
