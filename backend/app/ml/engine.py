"""ML training + prediction engine.

Honesty rules enforced here:
- A run only SUCCEEDS when real labelled data clears the minimum sample gates.
- Every metric is measured on a holdout the model never trained on, and compared
  against a naive baseline (majority class / trailing average). A model that does
  not beat the baseline stays CHALLENGER — it is never auto-activated.
- Artifacts are joblib bytes stored in stored_images, so models survive redeploys.
- sklearn is imported lazily: the app keeps working if it is ever uninstalled.
"""
import io
import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models.ai import AiModel, AiTrainingRun
from app.models.files import StoredImage
from app.ml import data as ml_data

logger = logging.getLogger(__name__)

RETRAIN_AFTER = timedelta(days=7)

# model_key -> spec. frame(db) returns (names, X, y) or (names, X, y, keys);
# evaluate picks the primary metric used for baseline comparison.
SPECS = {
    "order_cancellation": {
        "name": "Order cancellation & failure predictor",
        "frame": lambda db: ml_data.cancellation_frame(db)[:3],
        "kind": "classifier",
        "metric": "f1",
        "min_rows": 60,
        "min_minority": 10,
    },
    "vendor_demand": {
        "name": "Vendor daily demand forecaster",
        "frame": lambda db: ml_data.demand_frame(db)[:3],
        "kind": "regressor",
        "metric": "mae",
        "min_rows": 200,
        "min_minority": 0,
    },
}


def _sklearn():
    try:
        import joblib  # noqa: F401
        from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
        from sklearn.dummy import DummyClassifier, DummyRegressor
        from sklearn.metrics import (accuracy_score, f1_score, log_loss, mean_absolute_error,
                                     precision_score, recall_score, roc_auc_score)
        from sklearn.model_selection import train_test_split
        return {"joblib": __import__("joblib"), "clf": HistGradientBoostingClassifier,
                "reg": HistGradientBoostingRegressor, "dummy_clf": DummyClassifier,
                "dummy_reg": DummyRegressor, "metrics": {"accuracy_score": accuracy_score, "f1_score": f1_score,
                "log_loss": log_loss, "mean_absolute_error": mean_absolute_error,
                "precision_score": precision_score, "recall_score": recall_score, "roc_auc_score": roc_auc_score},
                "split": train_test_split}
    except ImportError as e:
        raise RuntimeError(f"scikit-learn is not installed: {e}") from e


def _baseline(kind: str, y_train, sk):
    import numpy as np
    X = np.zeros((len(y_train), 1))
    if kind == "classifier":
        return sk["dummy_clf"](strategy="most_frequent").fit(X, y_train)
    return sk["dummy_reg"](strategy="mean").fit(X, y_train)


def _evaluate(kind: str, y_true, y_pred, y_proba, sk) -> dict:
    met = sk["metrics"]
    out = {}
    if kind == "classifier":
        out["accuracy"] = round(met["accuracy_score"](y_true, y_pred), 4)
        out["precision"] = round(met["precision_score"](y_true, y_pred, zero_division=0), 4)
        out["recall"] = round(met["recall_score"](y_true, y_pred, zero_division=0), 4)
        out["f1"] = round(met["f1_score"](y_true, y_pred, zero_division=0), 4)
        try:
            out["roc_auc"] = round(met["roc_auc_score"](y_true, y_proba), 4)
        except Exception:
            pass
        try:
            out["log_loss"] = round(met["log_loss"](y_true, y_proba), 4)
        except Exception:
            pass
    else:
        out["mae"] = round(met["mean_absolute_error"](y_true, y_pred), 4)
    return out


def _better(metric: str, new: float, old: float | None) -> bool:
    """Higher is better for f1/accuracy/roc_auc; lower for mae/log_loss."""
    if old is None:
        return True
    return new > old if metric in ("f1", "accuracy", "roc_auc") else new < old


def train(db: Session, key: str, triggered_by: str = "manual") -> AiTrainingRun:
    """Run one full training cycle for a model key. Always records a run row."""
    spec = SPECS.get(key)
    if spec is None:
        raise ValueError(f"Unknown model key: {key}")
    run = AiTrainingRun(model_key=key, status="RUNNING", triggered_by=triggered_by)
    db.add(run)
    db.commit()
    try:
        sk = _sklearn()
        names, X, y = spec["frame"](db)
        n = len(y)
        minority = min(sum(y), n - sum(y)) if spec["kind"] == "classifier" else 0
        if n < spec["min_rows"] or minority < spec["min_minority"]:
            run.status = "SKIPPED"
            run.metrics = {"reason": f"insufficient_data: {n} rows" + (f", minority class {minority}" if minority else "")}
            run.finished_at = utcnow()
            db.commit()
            return run

        import numpy as np
        X = np.asarray(X, dtype=float)
        y = np.asarray(y)
        Xt, Xv, yt, yv = sk["split"](X, y, test_size=0.25, random_state=42,
                                   stratify=y if spec["kind"] == "classifier" else None)

        if spec["kind"] == "classifier":
            model = sk["clf"](max_iter=200, learning_rate=0.08, max_leaf_nodes=15, random_state=42)
            base = _baseline("classifier", yt, sk)
        else:
            model = sk["reg"](max_iter=200, learning_rate=0.08, max_leaf_nodes=15, random_state=42)
            base = _baseline("regressor", yt, sk)
        model.fit(Xt, yt)
        pred = model.predict(Xv)
        proba = model.predict_proba(Xv)[:, 1] if spec["kind"] == "classifier" else None
        metrics = _evaluate(spec["kind"], yv, pred, proba, sk)
        base_pred = base.predict(np.zeros((len(yv), 1))) if spec["kind"] == "classifier" else base.predict(np.zeros((len(yv), 1)))
        base_metrics = _evaluate(spec["kind"], yv, base_pred,
                                 base.predict_proba(np.zeros((len(yv), 1)))[:, 1] if spec["kind"] == "classifier" else None, sk)
        primary = spec["metric"]
        metrics["baseline"] = base_metrics
        metrics["beats_baseline"] = _better(primary, metrics.get(primary, 0), base_metrics.get(primary))
        metrics["train_rows"], metrics["holdout_rows"] = len(Xt), len(Xv)

        # persist artifact
        import joblib
        buf = io.BytesIO()
        joblib.dump({"model": model, "features": names, "kind": spec["kind"], "version": None}, buf)
        img = StoredImage(data=buf.getvalue(), content_type="application/octet-stream")
        db.add(img)
        db.flush()

        prev_active = db.scalar(select(AiModel).where(AiModel.key == key, AiModel.status == "ACTIVE"))
        version = (db.scalar(select(func.max(AiModel.version)).where(AiModel.key == key)) or 0) + 1
        incumbent_metric = (prev_active.metrics or {}).get(primary) if prev_active else None
        beats_incumbent = _better(primary, metrics.get(primary, 0), incumbent_metric)
        qualifies = metrics["beats_baseline"] and beats_incumbent
        status = "ACTIVE" if qualifies else ("CHALLENGER" if metrics["beats_baseline"] else "DRAFT")
        notes = []
        if not metrics["beats_baseline"]:
            notes.append("did not beat baseline")
        elif not beats_incumbent:
            notes.append("beats baseline but not the active model")

        row = AiModel(key=key, name=spec["name"], version=version, status=status, artifact_id=img.id,
                      metrics=metrics, sample_count=n, trained_at=utcnow(),
                      activated_at=utcnow() if status == "ACTIVE" else None,
                      notes="; ".join(notes)[:300] or None)
        db.add(row)
        if status == "ACTIVE" and prev_active is not None:
            prev_active.status = "RETIRED"
        run.status = "SUCCEEDED"
        run.metrics = metrics
        run.finished_at = utcnow()
        db.commit()
        logger.info("ML train %s v%d -> %s (%s=%s)", key, version, status, primary, metrics.get(primary))
        return run
    except Exception as e:
        db.rollback()
        run = db.get(AiTrainingRun, run.id) or AiTrainingRun(model_key=key, status="FAILED", triggered_by=triggered_by,
                                                           started_at=utcnow(), finished_at=utcnow(), error=str(e)[:500])
        if run.status == "RUNNING":
            run.status, run.error, run.finished_at = "FAILED", str(e)[:500], utcnow()
            db.add(run)
        db.commit()
        logger.exception("ML training failed for %s", key)
        return run


def load_active(db: Session, key: str) -> dict | None:
    """Returns {'model','features','kind'} for the ACTIVE version, or None."""
    row = db.scalar(select(AiModel).where(AiModel.key == key, AiModel.status == "ACTIVE"))
    if row is None or not row.artifact_id:
        return None
    img = db.get(StoredImage, row.artifact_id)
    if img is None:
        return None
    import io
    import joblib
    return joblib.load(io.BytesIO(img.data))


def cancellation_risks(db: Session, limit: int = 20) -> dict:
    """Scores open orders with the ACTIVE model. Returns {available, orders:[...]}."""
    art = load_active(db, "order_cancellation")
    if art is None:
        return {"available": False, "reason": "no_active_model", "orders": []}
    import numpy as np
    orders = ml_data.open_orders(db)
    # one shared history context for all open orders (resolved orders never include them)
    resolved = ml_data._order_rows(db)
    cust_idx, vend_idx, item_counts = ml_data.history_context(db, resolved)
    scored = []
    for o in orders:
        try:
            feats = ml_data.cancellation_features(o, cust_idx, vend_idx, item_counts)
            p = float(art["model"].predict_proba(np.asarray([feats]))[0, 1])
            scored.append({"order_id": o.id, "code": o.code, "status": o.status.value,
                           "total": float(o.total), "risk": round(p, 3)})
        except Exception:
            logger.exception("cancellation scoring failed for order %s", o.id)
    scored.sort(key=lambda r: -r["risk"])
    return {"available": True, "orders": scored[:limit], "open_orders": len(orders)}


def demand_forecast(db: Session, days: int = 7) -> dict:
    """Next-`days` daily order predictions per approved vendor, using the ACTIVE model."""
    art = load_active(db, "vendor_demand")
    if art is None:
        return {"available": False, "reason": "no_active_model", "vendors": []}
    import numpy as np
    from datetime import date, timedelta as td
    from app.models.catalog import ApprovalStatus, Vendor
    counts = ml_data._order_day_counts(db)
    today = utcnow().date()
    vendors = list(db.scalars(select(Vendor).where(Vendor.approval_status == ApprovalStatus.APPROVED)))
    out = []
    for v in vendors:
        order_days = sorted(d for (vv, d) in counts if vv == v.id)
        if not order_days:
            continue
        first = order_days[0]
        # full calendar history up to today so zero-order days count in the averages
        hist, d = [], first
        while d <= today:
            hist.append(counts.get((v.id, d), 0))
            d += td(days=1)
        preds = []
        for i in range(1, days + 1):
            d = today + td(days=i)
            prior = hist[:]                                # everything before the forecast day
            last7 = prior[-7:] if prior else []
            feats = [[d.weekday(), (d - first).days, sum(last7) / len(last7) if last7 else 0.0,
                      sum(prior) / len(prior) if prior else 0.0, sum(prior)]]
            preds.append({"date": d.isoformat(), "predicted_orders": round(max(0.0, float(art["model"].predict(np.asarray(feats))[0])), 1)})
        out.append({"vendor_id": v.id, "name": v.name, "days": preds,
                    "total_predicted": round(sum(p["predicted_orders"] for p in preds), 1)})
    out.sort(key=lambda r: -r["total_predicted"])
    return {"available": True, "days": days, "vendors": out}


def retrain_due(db: Session) -> dict:
    """Scheduler entry point: retrain a model at most once per RETRAIN_AFTER, whatever the last outcome."""
    out = {}
    for key in SPECS:
        last = db.scalar(select(func.max(AiTrainingRun.started_at)).where(AiTrainingRun.model_key == key))
        if last is not None and utcnow() - last < RETRAIN_AFTER:
            continue
        out[key] = train(db, key, "scheduler").status
    return out
