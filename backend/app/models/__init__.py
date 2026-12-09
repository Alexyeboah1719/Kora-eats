# Importing every model here registers it on Base.metadata (needed by Alembic).
from app.models.audit import AuditLog  # noqa: F401
from app.models.auth import EmailVerification, PasswordResetToken, RefreshToken  # noqa: F401
from app.models.user import User, UserProfile, UserRole  # noqa: F401
from app.models.catalog import (  # noqa: F401,E402
    ApprovalStatus, BUSINESS_LABELS, BusinessType, Category, MenuItem, Promotion, Vendor, VendorDocument, VendorHour, WasteLog)
from app.models.customer import Address, Favorite  # noqa: F401,E402
from app.models.orders import (  # noqa: F401,E402
    Cart, CartItem, FulfillmentType, Order, OrderItem, OrderStatus, OrderStatusHistory)
from app.models.payments import DevProviderSession, Payment, PaymentPurpose, PaymentStatus  # noqa: F401,E402
from app.models.riders import Delivery, DeliveryRider, DeliveryTracking, RiderDecline, VehicleType  # noqa: F401,E402
from app.models.notifications import Notification, PushSubscription  # noqa: F401,E402
from app.models.reviews import Review  # noqa: F401,E402
from app.models.ai import (AiConversation, AiMessage, AiModel, AiTrainingRun, CustomerPreference,  # noqa: F401,E402
                          RecommendationEvent)  # noqa: F401,E402
from app.models.promos import Coupon, CouponType, CouponUsage  # noqa: F401,E402
from app.models.groups import GroupOrder, GroupOrderItem, GroupOrderMember, GroupOrderPreference, GroupStatus  # noqa: F401,E402
from app.models.admin import LegalDocument, SupportTicket, SystemSetting, TicketStatus  # noqa: F401,E402

from app.models.wallet import (LedgerEntry, LedgerKind, PayoutAccount, PayoutAccountType, WalletAccount, WalletOwner, WalletPayment, Withdrawal,  # noqa: E402,F401
                               WithdrawalStatus)
from app.models.debt import CustomerDebt, DebtRepayment  # noqa: E402,F401
from app.models.finance import (CashRemittance, PaystackSettlement, RefundRequest, RefundReason, RefundRoute,  # noqa: E402,F401
                                RefundStatus, SettlementStatus, SettlementTransaction)
from app.models.monitoring import RequestLog  # noqa: E402,F401
from app.models.files import StoredImage  # noqa: E402,F401
