"""Public legal documents (terms & conditions) users must read before registering."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.services import legal_service

router = APIRouter(prefix="/legal", tags=["legal"])


@router.get("/terms")
def terms(db: Session = Depends(get_db)):
    return legal_service.current(db)
