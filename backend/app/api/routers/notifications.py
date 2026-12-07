from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.errors import api_error
from app.db.session import get_db
from app.models.notifications import Notification, NotificationPreference, PushSubscription
from app.models.user import User
from app.schemas.auth import MessageResponse
from app.services.notification_service import CATEGORIES, CATEGORY_COLUMNS

router = APIRouter(prefix="/notifications", tags=["notifications"])

def _prefs_out(p: NotificationPreference | None) -> dict:
    return {c: (getattr(p, CATEGORY_COLUMNS[c]) if p else True) for c in CATEGORIES}


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=10, max_length=200)
    auth: str = Field(min_length=5, max_length=100)


class PushIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000, pattern=r"^https://")
    keys: PushKeys


class PrefsIn(BaseModel):
    orders: bool | None = None
    delivery: bool | None = None
    payments: bool | None = None
    account: bool | None = None
    promotions: bool | None = None
    recommendations: bool | None = None


def _out(n: Notification) -> dict:
    return {"id": n.id, "type": n.type, "title": n.title, "body": n.body, "url": n.url, "is_read": n.is_read,
            "created_at": n.created_at.isoformat()}


@router.get("")
def list_notifications(unread_only: bool = False, limit: int = 50, user: User = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    q = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        q = q.where(Notification.is_read.is_(False))
    return [_out(n) for n in db.scalars(q.order_by(Notification.id.desc()).limit(min(limit, 100)))]


@router.get("/unread-count")
def unread_count(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"count": db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user.id, Notification.is_read.is_(False)))}


@router.post("/read-all", response_model=MessageResponse)
def read_all(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.execute(update(Notification).where(Notification.user_id == user.id, Notification.is_read.is_(False)).values(is_read=True))
    db.commit()
    return MessageResponse(message="All notifications marked as read.")


@router.post("/{notification_id}/read", response_model=MessageResponse)
def mark_read(notification_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    n = db.scalar(select(Notification).where(Notification.id == notification_id, Notification.user_id == user.id))
    if n is None:
        raise api_error(404, "not_found", "Notification not found.")
    n.is_read = True
    db.commit()
    return MessageResponse(message="Marked as read.")


@router.get("/push/public-key")
def push_public_key():
    """The VAPID *public* key the browser needs to subscribe. None = push isn't configured on this server."""
    return {"public_key": get_settings().vapid_public_key or None}


@router.post("/push/subscribe", response_model=MessageResponse)
def subscribe(data: PushIn, request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    device = (request.headers.get("user-agent") or "")[:200] or None
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == data.endpoint))
    if sub is None:
        db.add(PushSubscription(user_id=user.id, endpoint=data.endpoint, p256dh=data.keys.p256dh,
                                auth=data.keys.auth, device_info=device))
    else:   # same device, possibly a different account now — reactivate and refresh keys
        sub.user_id, sub.p256dh, sub.auth = user.id, data.keys.p256dh, data.keys.auth
        sub.device_info, sub.is_active = device or sub.device_info, True
    db.commit()
    return MessageResponse(message="Push notifications enabled.")


@router.get("/push/devices")
def push_devices(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The devices currently registered for push on this account."""
    rows = db.scalars(select(PushSubscription).where(
        PushSubscription.user_id == user.id, PushSubscription.is_active.is_(True))
        .order_by(PushSubscription.id.desc())).all()
    return [{"id": s.id, "device_info": s.device_info, "created_at": s.created_at.isoformat()} for s in rows]


@router.post("/push/unsubscribe", response_model=MessageResponse)
def unsubscribe(endpoint: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Turns alerts off on this device but keeps the row (is_active=False) so the device
    list stays accurate; resubscribing reactivates it."""
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint, PushSubscription.user_id == user.id))
    if sub:
        sub.is_active = False
        db.commit()
    return MessageResponse(message="Push notifications disabled.")


@router.delete("/push/devices/{device_id}", response_model=MessageResponse)
def remove_device(device_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub = db.scalar(select(PushSubscription).where(PushSubscription.id == device_id, PushSubscription.user_id == user.id))
    if sub is None:
        raise api_error(404, "not_found", "Device not found.")
    db.delete(sub)
    db.commit()
    return MessageResponse(message="Device removed.")


# ------------------------------------------------------------------ preferences + deletion
@router.get("/preferences")
def get_preferences(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Category toggles. Security alerts are always on and not listed here."""
    return {"preferences": _prefs_out(db.get(NotificationPreference, user.id)),
            "security_always_on": True}


@router.put("/preferences")
def set_preferences(data: PrefsIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.get(NotificationPreference, user.id) or NotificationPreference(user_id=user.id)
    for cat, col in CATEGORY_COLUMNS.items():
        v = getattr(data, cat)
        if v is not None:
            setattr(p, col, v)
    db.add(p)
    db.commit()
    return {"preferences": _prefs_out(p), "security_always_on": True}


@router.delete("/{notification_id}", response_model=MessageResponse)
def delete_notification(notification_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    n = db.scalar(select(Notification).where(Notification.id == notification_id, Notification.user_id == user.id))
    if n is None:
        raise api_error(404, "not_found", "Notification not found.")
    db.delete(n)
    db.commit()
    return MessageResponse(message="Notification deleted.")


@router.delete("", response_model=MessageResponse)
def clear_notifications(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Clears the whole notification centre for this user."""
    db.execute(delete(Notification).where(Notification.user_id == user.id))
    db.commit()
    return MessageResponse(message="All notifications cleared.")
