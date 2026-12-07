"""One function - notify() - for every kind of notification: in-app row, optional email, optional web push."""
import json
import logging

from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.notifications import Notification, NotificationPreference, PushSubscription
from app.services import email_service

logger = logging.getLogger(__name__)

# Notification categories a user can toggle. Security alerts are NOT in this list:
# they always go through — a user must never be able to silence a security warning.
CATEGORIES = ("orders", "delivery", "payments", "account", "promotions", "recommendations")
CATEGORY_COLUMNS = {"orders": "orders_enabled", "delivery": "delivery_enabled", "payments": "payments_enabled",
                "account": "account_enabled", "promotions": "promotions_enabled",
                "recommendations": "recommendations_enabled"}
_SECURITY_TYPES = {"security_alert", "export_alert", "account_flagged"}


def _category(type_: str) -> str:
    """Maps a notification type to the preference category that gates it."""
    if type_.startswith(("promotion", "promo")):
        return "promotions"
    if type_ == "review_reminder":
        return "recommendations"
    if (type_ in ("vendor_approved", "vendor_rejected", "rider_approved", "rider_rejected",
                  "support_reply", "payout_account") or type_.startswith(("support", "account_"))):
        return "account"
    if type_.startswith(("payment", "wallet", "withdrawal", "payout", "debt", "cod_", "refund")):
        return "payments"
    if type_.startswith(("delivery", "rider_", "out_for_delivery", "return_")):
        return "delivery"
    return "orders"                                   # order_*, food_*, new_order, everything else


def _wants(db: Session, user_id, type_: str) -> bool:
    """False when the user muted this notification's category. Security types always pass."""
    if type_ in _SECURITY_TYPES:
        return True
    col = CATEGORY_COLUMNS.get(_category(type_))
    if col is None:
        return True
    pref = db.get(NotificationPreference, user_id)
    return getattr(pref, col, True) if pref else True


def _run(background: BackgroundTasks | None, fn, *args) -> None:
    """Background task when we have a request; otherwise run inline (used by the scheduler)."""
    if background is not None:
        background.add_task(fn, *args)
    else:
        fn(*args)


def _send_push(subs: list[dict], payload: dict) -> None:
    """Sends a Web Push message to each subscription. DEVELOPMENT PLACEHOLDER when VAPID keys are
    missing: the message is logged instead. Production needs VAPID_PUBLIC_KEY/VAPID_PRIVATE_KEY
    (generate with: python -m scripts.generate_vapid)."""
    s = get_settings()
    if not s.vapid_private_key:
        logger.warning("[DEV PUSH - not sent] %s -> %d device(s)", payload.get("title"), len(subs))
        return
    from pywebpush import WebPushException, webpush
    dead: list[str] = []
    for sub in subs:
        try:
            webpush(subscription_info={"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
                    data=json.dumps(payload), vapid_private_key=s.vapid_private_key, vapid_claims={"sub": s.vapid_subject}, ttl=3600)
        except WebPushException as e:
            if getattr(e.response, "status_code", None) in (404, 410):   # browser unsubscribed: forget it
                dead.append(sub["endpoint"])
            else:
                logger.warning("Web push failed: %s", e)
        except Exception:
            logger.exception("Web push error")
    if dead:
        with SessionLocal() as db:
            for ep in dead:
                row = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == ep))
                if row:
                    db.delete(row)
            db.commit()


def notify(db: Session, user_id, type_: str, title: str, body: str, url: str | None = None,
           email: tuple[str, str] | None = None, email_to: str | None = None, push: bool = True,
           background: BackgroundTasks | None = None, push_extra: dict | None = None) -> Notification:
    """Creates the in-app notification now (inside the caller's transaction) and queues email + push.
    push_extra merges into the Web Push payload — e.g. {"actions": [...], "action_url": ...} for
    buttons the service worker can run (like "Accept delivery") while the phone is locked.
    Returns None (and stores/sends nothing) when the user muted this notification's category."""
    if not _wants(db, user_id, type_):
        return None
    n = Notification(user_id=user_id, type=type_, title=title[:120], body=body[:300], url=url)
    db.add(n)
    if email and email_to:
        _run(background, email_service.send_email, email_to, email[0], email[1])
    if push:
        subs = [{"endpoint": x.endpoint, "p256dh": x.p256dh, "auth": x.auth}
                for x in db.scalars(select(PushSubscription).where(
                    PushSubscription.user_id == user_id, PushSubscription.is_active.is_(True)))]
        if subs:
            payload = {"title": title, "body": body, "url": url or "/", "type": type_, **(push_extra or {})}
            _run(background, _send_push, subs, payload)
    return n
