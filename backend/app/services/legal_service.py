"""Terms & conditions: a single admin-editable document every new account must accept.

The text lives in the database so an admin can update it without a redeploy; until one is
saved, DEFAULT_TERMS below is what users see and accept."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import api_error
from app.core.timeutil import utcnow
from app.models.admin import LegalDocument

TERMS_KEY = "terms"

DEFAULT_TITLE = "Terms and Conditions of Use"

DEFAULT_BODY = """Welcome to KORA EATS. These Terms and Conditions govern your use of the KORA EATS website, mobile application and services (together, "the Platform"). By creating an account or placing an order, you agree to be bound by these Terms. If you do not agree, please do not use the Platform.

1. Your account and personal details

To create an account you must provide accurate information, including your full name, email address, phone number and delivery address. You are responsible for keeping your login credentials confidential and for all activity that happens under your account.

The Platform collects and stores the personal details you give us — such as your name, contact details, delivery addresses, order history and payment information — solely to provide and improve the service: to process your orders, arrange deliveries, process payments, prevent fraud and provide customer support.

Your personal details are safe and confidential. We do not sell your personal information to third parties, and we only share the minimum information necessary with the vendor preparing your food, the rider delivering it, and our payment providers (such as Paystack) so your order can be fulfilled. We retain your data only as long as needed for these purposes and as required by law.

2. Ordering and payment

Prices, availability and delivery fees shown on the Platform are provided in good faith but may change. An order is an offer to purchase; a vendor may decline or cancel an order (for example if an item is unavailable), in which case any money paid is refunded.

You may pay online (Mobile Money or card via our payment partner) or choose cash on delivery where offered. For cash on delivery you must have the exact or sufficient cash ready when the rider arrives. Riders and vendors record cash collections against your order for reconciliation.

3. Deliveries and cash on delivery responsibilities

Delivery times are estimates. For cash-on-delivery orders you must be reachable at the phone number and address provided and pay the rider the order total. If you refuse to pay, cannot be reached, or provide a wrong address, the order may be returned to the vendor and you may lose access to cash on delivery.

4. Acceptable use

You must not misuse the Platform: no false accounts, no fraudulent orders or payments, no harassment of vendors, riders or staff, and no attempts to disrupt or reverse-engineer the service. We may suspend accounts that break these rules.

5. Vendors, riders and the Platform

KORA EATS connects customers with independent vendors and riders. Vendors are responsible for food quality, hygiene and legality; riders are responsible for the safe handling and timely delivery of orders. KORA EATS is not liable for the acts or omissions of vendors or riders beyond what the law requires, but we will investigate reported problems and act on verified misconduct.

6. Refunds and cancellations

Orders may be cancelled before preparation where the rules allow. Refunds for completed orders are handled under our refund policy and may take time to reflect depending on your payment provider.

7. Limitation of liability

To the maximum extent permitted by law, KORA EATS is not liable for indirect or consequential losses, or for losses caused by events outside our reasonable control (such as vendor closures, weather, strikes or payment-network outages).

8. Changes to these Terms

We may update these Terms from time to time. The current version is always shown before you create an account, and material changes will be notified through the Platform. Continuing to use the Platform after an update means you accept the revised Terms.

9. Governing law

These Terms are governed by the laws of the Republic of Ghana. Disputes will be handled in the courts of Ghana.

10. Contact

Questions about these Terms or your personal data can be sent through the in-app support channel or to the KORA EATS support team."""


def current(db: Session) -> dict:
    """The live terms document (the built-in default until an admin saves one)."""
    doc = db.scalar(select(LegalDocument).where(LegalDocument.key == TERMS_KEY))
    if doc is None:
        return {"key": TERMS_KEY, "title": DEFAULT_TITLE, "body": DEFAULT_BODY, "version": 1, "updated_at": None}
    return {"key": doc.key, "title": doc.title, "body": doc.body, "version": doc.version,
            "updated_at": doc.updated_at.isoformat() if doc.updated_at else None}


def version(db: Session) -> str:
    """Short tag recorded on each account at sign-up (e.g. 'v3')."""
    return f"v{current(db)['version']}"


def save(db: Session, title: str, body: str, admin_id) -> dict:
    title, body = title.strip(), body.strip()
    if len(title) < 3 or len(title) > 160:
        raise api_error(422, "bad_title", "Give the document a title (3-160 characters).")
    if len(body) < 100 or len(body) > 50000:
        raise api_error(422, "bad_body", "The terms text must be between 100 and 50,000 characters.")
    doc = db.scalar(select(LegalDocument).where(LegalDocument.key == TERMS_KEY))
    if doc is None:
        doc = LegalDocument(key=TERMS_KEY, version=1)      # v1 is the built-in default; first save is v2
        db.add(doc)
    doc.title, doc.body = title, body
    doc.version = (doc.version or 0) + 1
    doc.updated_by, doc.updated_at = admin_id, utcnow()
    db.commit()
    return current(db)
