"""Images uploaded by users (menu photos, logos, covers, review photos).

Bytes live in Postgres, not on local disk: Render's free tier has an ephemeral
filesystem, so /uploads/ files vanished on every redeploy. Serving them from the
database makes photos survive restarts and work on every device."""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import utcnow
from app.db.base import Base


class StoredImage(Base):
    __tablename__ = "stored_images"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
