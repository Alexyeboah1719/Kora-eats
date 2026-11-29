# KORA EATS Payment, Wallet, and Commission System

## Overview

The KORA EATS system has a comprehensive wallet and ledger system that handles all financial transactions between customers, vendors, riders, and the platform (admin). All payments for food and deliveries are collected in the admin's Paystack account, and the system automatically calculates and distributes earnings to vendors and riders based on configurable commission rates.

## System Architecture

### 1. Wallet System

The wallet system uses a **ledger-based accounting** approach where every financial transaction is recorded as an immutable entry. This ensures complete auditability and prevents balance drift.

**Key Components:**

- **WalletAccount**: Represents a wallet for a vendor, rider, or platform
- **LedgerEntry**: Every money movement is recorded here (never edited, only reversed)
- **PayoutAccount**: Where vendors/riders want their money sent (MoMo or Bank)
- **Withdrawal**: Money sent to a payout account
- **WalletPayment**: Riders paying the platform for COD cash collected

### 2. Payment Flow — the four methods

Every order is `payment_mode` (ONLINE | COD) × `fulfillment_type` (DELIVERY | PICKUP). Only **online** payments touch Paystack; cash payments never do. The Admin Payout Wallet only ever counts money KORA EATS can actually reclaim.

#### A. Pay Online + Delivery

1. Customer pays via Paystack (Mobile Money / card — whatever channels the account has enabled) → money auto-settles to the owner's external account
2. Backend verifies the payment (hosted-checkout return AND webhook, HMAC-SHA512 signed, status re-verified server-side — frontend success messages are never trusted). Order becomes PAID only after verified confirmation; idempotency keys prevent duplicate payments/orders
3. After delivery, earnings post to the ledger: vendor = food sales − commission − vendor-funded discounts; rider = delivery fee × rider share; platform = commissions + platform-funded discounts. Held for the payout hold period, then withdrawable
4. Vendor/rider request a withdrawal → admin reviews → admin sends money by hand (Starter account, see §6) → admin records the external reference

#### B. Cash on Delivery (COD + DELIVERY)

1. Customer places order with "Pay on delivery"; order starts PLACED (not PAID)
2. Rider delivers and collects the **full order total** in cash (`cod_collected_at` recorded)
3. Ledger posts: rider gets `COD_CASH_COLLECTED −total` + `DELIVERY_PAY +rider share`; vendor gets food earnings; platform gets commissions — all funded by the cash in the rider's hand
4. A `provider="cash"` Payment row records the collection for reconciliation. It is **cash in circulation**: it counts toward what the admin can pay out only until a settlement/remittance covers it, and it is never counted as Paystack revenue
5. The rider owes back `total − their delivery share`. They remit via recorded cash remittances (`CashRemittance`) or it is recovered from future earnings; commission debts show in Admin → Payout wallet
6. **Rider COD blocking**: exceeding the negative-balance limit blocks further COD orders until remitted

#### C. Cash on Pickup (COD + PICKUP)

1. Customer pays the **vendor** directly in cash at collection (pickup code verified)
2. Ledger posts: vendor gets food earnings but `COD_CASH_COLLECTED −total`, so their wallet nets to **minus the commission they owe KORA EATS** (plus any discount they funded). The debt is repaid automatically from future earnings; the vendor sees the negative balance and an explicit "you owe KORA EATS" notice
3. A `provider="vendor_cash"` Payment row records the transaction **for accounting only** — KORA EATS never receives this money, so it is NOT settleable and NEVER counts toward the Admin Payout Wallet's available funds

#### D. Online Pickup (ONLINE + PICKUP)

1. Customer pays through Paystack exactly like §A — same verification, webhooks and settlement accounting
2. Customer collects from the vendor with a pickup code; no rider is assigned and **no rider earnings are created**
3. Vendor commission is calculated normally; earnings follow the same hold → withdrawable → manual payout path

### 3. Commission Structure

#### Vendor Commission

- **Default**: 10% of food sales (after vendor-funded discounts)
- **Configurable**: Admin can adjust from dashboard (0-50%)
- **Calculated on**: Subtotal - Vendor-funded discounts
- **Platform-funded discounts** are NOT deducted from vendor commission

**Example:**
- Food subtotal: GH₵100
- Vendor-funded discount: GH₵10
- Platform-funded discount: GH₵0
- Commission base: GH₵100 - GH₵10 = GH₵90
- Platform commission (10%): GH₵9
- Vendor earnings: GH₵90 - GH₵9 = GH₵81

**COD Example (Rider):**
- Order total GH₵90 (food GH₵75 + delivery GH₵15); rider collects all GH₵90 in cash
- Rider wallet: `COD_CASH_COLLECTED −90` + `DELIVERY_PAY +12` (80% of the fee) = owes GH₵78 back
- Vendor is credited GH₵75 − commission from the same cash; platform keeps its commissions
- Rider remits the balance (recorded as a cash remittance) or it is recovered from future earnings

#### Rider Commission

- **Default**: Rider keeps 80% of delivery fee
- **Platform keeps**: 20% of delivery fee
- **Configurable**: Admin can adjust rider share (0-100%)
- **COD riders**: Commission is STILL deducted when they remit cash

**Example:**
- Delivery fee: GH₵15
- Rider share (80%): GH₵12
- Platform share (20%): GH₵3
- Online payment: Rider gets GH₵12 immediately
- COD: Rider collects GH₵15, but only keeps GH₵12 after remitting (GH₵3 commission deducted)

### 4. Promo/Coupon System

Promos and coupons can be created by either the **Platform (Admin)** or **Vendors**. The cost of the discount is borne by whoever created it.

#### Platform-Funded Coupons

- Created by admin in dashboard
- Discount cost: **Platform pays**
- **Vendor commission**: Calculated on FULL subtotal (no reduction)
- **Platform ledger**: Records PLATFORM_DISCOUNT (-amount)
- **Use case**: Promotional campaigns, new user acquisition

**Example:**
- Food subtotal: GH₵100
- Platform coupon: GH₵20 off
- Customer pays: GH₵80
- Vendor commission base: GH₵100 (full amount)
- Platform commission (10%): GH₵10
- Vendor earnings: GH₵100 - GH₵10 = GH₵90
- Platform cost: GH₵20 discount + GH₵10 commission = GH₵30
- Platform receives: GH₵80 from customer
- Platform net: GH₵80 - GH₵30 = GH₵50

#### Vendor-Funded Coupons

- Created by vendor in dashboard
- Discount cost: **Vendor pays**
- **Vendor commission**: Calculated on subtotal AFTER discount
- **Vendor ledger**: Records DISCOUNT_FUNDING (-amount)
- **Use case**: Vendor-specific promotions, clearing inventory

**Example:**
- Food subtotal: GH₵100
- Vendor coupon: GH₵20 off
- Customer pays: GH₵80
- Vendor commission base: GH₵100 - GH₵20 = GH₵80
- Platform commission (10%): GH₵8
- Vendor earnings: GH₵80 - GH₵8 = GH₵72
- Platform cost: GH₵0
- Platform receives: GH₵80 from customer
- Platform net: GH₵8 (commission only)

### 5. Ledger Entry Types

The system uses different ledger entry types to track all money movements:

**Vendor Ledger:**
- `ORDER_SALE`: +Food sales amount
- `ORDER_COMMISSION`: -Platform commission
- `DISCOUNT_FUNDING`: -Vendor-funded discount
- `REFUND_REVERSAL`: Reverses earnings on refunds

**Rider Ledger:**
- `DELIVERY_PAY`: +Rider's share of delivery fee (online payments)
- `DELIVERY_COMMISSION`: -Platform's share of delivery fee (both online and COD)
- `COD_CASH_COLLECTED`: -Delivery fee (COD: rider collected cash, owes platform)
- `COD_REMITTANCE`: +Delivery fee (COD: rider paid platform)

**Platform Ledger:**
- `ORDER_COMMISSION`: +Vendor commission
- `DELIVERY_COMMISSION`: +Rider commission
- `PLATFORM_DISCOUNT`: -Platform-funded discount
- `COD_REFUSED_LOSS`: -Cost when customer refuses to pay COD
- `WITHDRAWAL_FEE`: +Withdrawal processing fee

### 6. Withdrawal System

Vendors and riders can withdraw their earnings after the payout hold period (default 24 hours).

**Paystack account constraint (important):** the platform runs on a Paystack **Starter Business** account. Starter accounts settle collections automatically into the owner's external bank/MoMo account and **cannot use the Transfers API** — there is no Paystack balance to pay out from. `PAYOUT_MODE=manual` (the default) therefore sends every payout **by hand**: the admin pays the vendor/rider from the settlement account and records the external reference. The Transfers code path remains in the codebase behind `PAYOUT_MODE=paystack_transfers` for a future Registered Business upgrade — it is never used on this account.

**Manual withdrawal flow:**
1. User requests withdrawal from dashboard (idempotency-key protected, wallet row-locked)
2. User selects payout account (MoMo or Bank — stored locally, no Paystack recipient needed)
3. System checks:
   - Available balance > minimum withdrawal (GH₵20)
   - Payout account is not in cooldown period (24h after adding)
   - No other withdrawal in flight; daily limit respected
   - **Reconciled funds check**: the payout must be coverable by `settlements received + admin adjustments + COD cash in circulation − payouts sent − committed obligations − unsettled Paystack collections` (unsettled collections are reserved — they are still with Paystack and already owed to wallets)
4. Withdrawal is created `PENDING_ADMIN_REVIEW`; the amount is reserved in the ledger immediately; the available balance at request time is snapshotted into `withdrawals.balance_before`; admins are notified (link → Admin → Withdrawal mgmt)
5. Admin reviews → `APPROVED` (still nothing sent) → admin sends money by hand → `PROCESSING` → admin uploads the MoMo/bank receipt (`POST /admin/wallets/withdrawals/{id}/proof`, private file) and/or records the bank/MoMo transaction reference → `SUCCESS`
6. Any failure/rejection returns the reserved amount to the wallet via a reversing ledger entry
7. Owners can cancel while still `PENDING_ADMIN_REVIEW`

**Admin → Withdrawal mgmt (`admin-withdrawals.js`):** every vendor and rider request in one table with filters for owner type, status (pending/approved/processing/success/failed/rejected/cancelled/reversed), date range and amount range. Each row shows request ID, owner name/role/phone, amount (fee + net), payout provider, masked account, request date, status, `balance_before`, and outstanding platform debt / COD cash held. Opening a request shows the full detail — including the **unmasked** payout destination the admin must pay into — plus approve / reject (mandatory reason) / mark-processing / confirm-paid / mark-failed actions. Every action writes an `audit_service` record; `SUCCESS` is only reachable via `confirm_paid` with an external reference, and only when reconciled funds cover the send.

**Withdrawal Fee:**
- Default: GH₵0 (platform absorbs any payout cost)
- Configurable: Can set flat fee per withdrawal

### 7. Dashboard Visibility

#### Vendor Dashboard Shows:
- Total earnings, available balance, pending earnings
- Commission deductions (lifetime) and outstanding balance owed to the platform
- Total withdrawals and current withdrawal requests / history
- Payout account management (MoMo networks MTN/Telecel/AT + banks, or bank accounts)
- Recent ledger entries, orders breakdown

#### Rider Dashboard Shows:
- Total delivery earnings, available balance, pending earnings
- Rider commissions and outstanding cash reconciliation (COD cash in hand)
- Total withdrawals and current withdrawal requests / history
- Payout account management (MoMo or bank)
- Recent ledger entries, orders breakdown

#### Admin Dashboard Shows:
- **Withdrawal mgmt tab**: all vendor + rider payout requests, filters (owner type, status, date range, amount), full detail with unmasked payout destination, receipt upload, approve/reject/processing/paid/failed actions — all audited
- **Wallets tab**: platform revenue, vendor/rider commission settings, all wallets, COD rider balances, Paystack reconciliation
- **Payout wallet tab**: settlements, Admin Payout Wallet overview, refunds, COD remittances, transaction feed
- **Refunds tab**: refund request review queue
- **Customer debts tab**: no-show/COD-refusal debts owed by customers, repayment history, adjust/write-off

### 8. Admin Commission Management

Admins can adjust commission rates via the API:

**API Endpoints:**
- `GET /api/admin/commission-settings` - View current rates
- `POST /api/admin/commission-settings` - Update rates

**Settings:**
- `vendor_commission_percent`: 0-50% (default 10%)
- `rider_share_percent`: 0-100% (default 80%)

**Rate immutability:** the rate applied to each order is stamped into the ledger entry's `meta` (`vendor_rate` / `rider_rate`) at posting time — vendor commission entries, rider commission/deduction entries, COD cash-collection entries and the platform's mirror entries all carry it. Changing the settings later never rewrites history: old orders keep their original rates (covered by `test_changing_the_rates_only_affects_new_orders`). Earnings post exactly once per order (`earnings_posted_at` + a ledger-existence guard), so a commission can never be charged twice.

**Note:** Settings changes require server restart (stored in .env). In production, these should be stored in a database table for dynamic updates.

### 9. COD Rider Blocking

To prevent riders from accumulating too much unremitted cash:

**Blocking Logic:**
- Rider collects COD cash → Negative balance increases
- If balance < -GH₵300 → Rider blocked from COD orders
- Blocked rider can still take online payment orders
- Rider must remit cash to unblock

**Unblocking:**
- Rider pays via Paystack payment link
- Platform deducts commission from remitted amount
- Rider receives their share (e.g., 80% of delivery fee)
- Or online orders automatically deduct from negative balance
- Once balance ≥ -GH₵300 → Rider unblocked

**Configuration:**
- `cod_rider_max_cash_in_hand`: GH₵300 (default)
- `cod_enabled`: Toggle COD on/off system-wide
- `cod_max_order_total`: GH₵150 (orders above this must pay online)

### 10. Paystack Integration

**Payment Collection:**
- All online payments go to admin's Paystack account
- Paystack Secret Key stored in server config (never exposed to frontend)
- Webhooks: Paystack sends payment success/failure events

**Settlement reconciliation (Starter account):**
- Paystack auto-settles collections into the owner's external account. The admin records each settlement in **Admin → Payout wallet** (`PaystackSettlement` + `SettlementTransaction`): reference, date, expected vs actual amount, fees. Expected amounts come from verified payments not yet covered — including COD cash collections (recorded as `provider="cash"` payments when orders complete).
- A settlement can be SETTLED / PARTIALLY_SETTLED / RECONCILIATION_REQUIRED / DISPUTED.
- `available_for_payouts` = settlements received + admin adjustments + unsettled COD cash − payouts sent − manual refunds sent − committed obligations − unsettled Paystack collections. The strict check at the moment money actually leaves (`confirm_paid`, `manual-paid`) excludes unsettled COD cash: it must be recorded as received first.
- COD cash a rider/vendor collected is platform-accessible money: it counts toward what can be committed, and a settlement marks it received.
- Admins can also record **cash remittances** (`CashRemittance`) for COD settled outside Paystack — they run through the same commission-split logic as a Paystack remittance.
- Unified transaction feed + CSV reports (transactions, settlements, refunds, withdrawals) are generated only from verified financial records.

**Withdrawals (manual mode):**
- Admin reviews every withdrawal, sends money by hand (MoMo/bank), records the external reference and optional proof
- Idempotency keys prevent duplicate requests; funds are reserved in the ledger at request time
- Money is only "sent" when the admin confirms it — approval alone never moves anything

**Webhook Endpoints:**
- `/api/payments/webhook` - Payment status updates
- `/api/wallets/webhook` - Transfer status updates (transfers mode only; unused on Starter)

**Paystack float monitoring:**
- On a Starter account there is no Paystack balance to monitor for payouts — the relevant balance is the owner's external settlement account, tracked through recorded settlements instead. The `paystack_float` job still runs and only matters for Paystack-side refunds (which draw from pending payouts); in manual mode its liability figure covers pending food refunds only.

### 11. Customer Refund Requests

Customers can ask for money back on their own orders (`/refunds` customer API, Admin → Refunds desk).

- One open request per order; amount capped at what was actually paid minus earlier refunds.
- **Online orders**: an approved refund first tries the Paystack Refunds API on the original transaction. We never mark it successful until Paystack confirms (verify/webhook). `NEEDS_ATTENTION` is normal on a Starter account (refunds draw from pending payouts, which auto-settlement empties) — the admin can then switch to a manual refund after confirming Paystack didn't already send it.
- **COD orders**: never refundable through this desk — the customer paid the restaurant/rider directly, so there is no platform-held money to return (`cod_not_refundable`, blocked at request creation AND at admin approval). Undelivered COD orders become a customer debt instead (see §11a).
- Manual refunds are gated by the same reconciled-funds check as payouts: the money must actually be receivable (recorded settlement or admin adjustment) before the admin can confirm it was sent.
- A refund that returns everything still refundable closes the order as REFUNDED, which reverses posted earnings exactly once (ledger `REFUND_REVERSAL`).

### 11a. Undelivered Orders — returns, no-show refunds and customer debts

When the rider can't deliver (customer refused COD, never showed up after the rider arrived, wrong address), the food goes back to the vendor — the vendor must accept the return and confirm receipt (`RETURNED_TO_VENDOR`). The vendor and rider are **always paid** for their work (`post_return_earnings`); KORA EATS fronts the cost. What happens to the customer depends on how they paid:

- **COD order** → a `CustomerDebt` for the **full order total** (food + delivery) is created (`kind` = `COD_REFUSED`/`NO_SHOW`). Nothing is refunded — there was nothing to refund. The customer must settle online: the debt is added to their next order's total, or paid standalone (`/api/payments/debt/*`). While a debt is open, pay-on-delivery is blocked. Repeat no-shows pause COD for escalating periods (`cod_max_failures`/`cod_block_days`).
- **Online order** → `FOOD_REFUND` outcome: the customer *requests* a refund (Admin → Orders or the order page), an admin approves, and `no_show_refund_percent`% of the **food cost** goes back through the original Paystack route (default 50%, adjustable in Admin → System settings). The delivery fee is never refunded (the rider made the trip) and the platform keeps the rest of the food cost — it absorbed the vendor+rider payouts.
- **Wrong address / ambiguous reason** → `PLATFORM_LOSS`: nobody is charged, KORA EATS carries the cost.

**Admin → Customer debts** (`admin-debts.js`, `/admin/finance/customer-debts`): total outstanding, total cleared, per-customer debt list with order code, food/delivery split, live outstanding balance, full repayment history (each payment's reference and applied/reversed amounts), and an adjust/write-off action (audited; can never go below what was already repaid). Debt repayments collected through Paystack already count toward `expected_paystack_balance` in the Admin Payout Wallet.

### 12. Financial Safety Features

**Fund control (every manual payout and manual refund):**
- `available_for_payouts` = settlements **received** (SETTLED/PARTIALLY_SETTLED only — pending or disputed settlements never count) + admin-attested adjustments + (at review time) COD cash in circulation − payouts already sent − committed obligations (in-flight withdrawals + approved manual refunds) − unsettled Paystack collections (still with the provider, already owed to wallets).
- Checked at three points: withdrawal/refund **approval** (lenient — collected COD cash counts), **processing** (same check, early warning), and the moment money actually leaves — `confirm_paid` / `manual-paid` (**strict**: only recorded settlements and admin adjustments count; cash must be remitted/recorded first).
- The same payment can never be counted twice (`SettlementTransaction` coverage links each verified payment to exactly one settlement), and each owner can only withdraw their own ledger balance — one participant's earnings never fund another's payout.
- Admins see `funds_available` on every withdrawal and refund detail; when the obligation exceeds it, the UI warns and the API refuses with `insufficient_settled_funds`.

**Payout Hold Period:**
- Default: 24 hours after order completion
- Purpose: Allow time for disputes/refunds
- Configurable: `payout_hold_hours`

**Withdrawal Limits:**
- Minimum: GH₵20
- Maximum per day: GH₵5,000
- Large withdrawals (>GH₵1,000): Require admin approval

**Account Takeover Protection:**
- Payout account cooldown: 24 hours after adding/changing
- Prevents stolen accounts from immediately withdrawing

**Ledger Immutability:**
- Ledger entries are never edited
- Mistakes are fixed with reversing entries
- Complete audit trail

### 13. Rider COD Cash Reconciliation

For every COD delivery order the rider physically collects `order.total` in cash (`provider="cash"` payment). The reconciliation desk (Admin → Payout wallet → COD cash, `admin-finance.js`) tracks, per rider and per order:

- **Collected** — the full cash total the customer handed over
- **Food vs delivery split** — `total − delivery_fee` is food money owed onward; `delivery_fee` is the rider's gross earning
- **Vendor earnings** — what the vendor's ledger nets from that order (sale − commission + discount funding)
- **Rider gross / commission / net** — gross = delivery fee; commission = the platform's 20% deduction; net = the `DELIVERY_PAY` ledger credit the rider keeps
- **To remit** — `collected − rider_net` (food money + platform's commission share), i.e. everything the rider does NOT keep
- **Remitted / outstanding** — `CashRemittance` records (reference, method, note, admin recorder) against what is still owed

Backend: `finance_service.rider_cash` (per-rider totals) powers the table; `finance_service.rider_cash_detail` + `GET /admin/finance/rider-cash/{rider_id}` powers the per-order reconciliation modal. Outstanding cash counts toward the rider's negative balance (`cash_in_hand`), which blocks further COD orders past `cod_rider_max_cash_in_hand` until remitted — riders can never withdraw money that is still required for outstanding reconciliation.

### 14. Data Retention

All financial records are retained for **6 months** after account deletion:

- Wallet accounts (soft deleted)
- Payout accounts (soft deleted)
- Withdrawals (soft deleted)
- Payments (soft deleted)

After 6 months, sensitive data is permanently deleted (account numbers, names, etc.) but transaction records are anonymized for compliance. **Ledger entries are never deleted or edited** — they have no `deleted_at` and are exempt from retention cleanup; corrections only ever happen through reversing entries.

### 15. Financial Database & Ledger Guarantees

The spec's entity list maps onto existing tables — no redundant tables were created:

| Spec entity | Implementation |
|---|---|
| wallets / wallet_transactions | `wallet_accounts` + `ledger_entries` (the signed-entry ledger IS the transaction log) |
| financial_ledger_entries | `ledger_entries` — `Numeric(12,2)` amounts, indexed on account/order/available_at, `meta` JSONB stores the rates applied |
| payment_transactions / payment_webhooks | `payments` (unique `idempotency_key`, `provider_reference`); webhook events are verified idempotently against the provider rather than stored raw — every settle path re-checks amount/currency before releasing anything |
| paystack_settlements / settlement_reconciliations | `paystack_settlements` + `settlement_transactions` (`payment_id` UNIQUE — a payment can be covered by at most one settlement) + `CashRemittance` for off-Paystack cash |
| vendor_earnings / rider_earnings / commission_records | ledger entries (`ORDER_SALE`, `DELIVERY_PAY`, `ORDER_COMMISSION`, `DELIVERY_COMMISSION`) with rates in `meta` |
| commission_debts | negative wallet balances + `commission_debts` view in `/admin/finance/debts` |
| payout_accounts / withdrawal_requests / withdrawal_transactions | `payout_accounts`, `withdrawals` (unique `reference` + `idempotency_key`), and the `WITHDRAWAL`/`WITHDRAWAL_REVERSAL` ledger entries |
| refund_requests / refund_transactions | `refund_requests` (unique `reference`, one open request per order) + `REFUND_REVERSAL` ledger entries |
| cash_collections / cash_reconciliations | `payments` rows with `provider="cash"`/`"vendor_cash"` + `cash_remittances` + `finance_service.rider_cash*` |
| financial_adjustments / admin_financial_audit_logs | `ADJUSTMENT` ledger entries (reason mandatory) + `debt_service.admin_adjust` + `audit_service.record` on every admin financial action |

**Invariants enforced in code:**

- **Immutable ledger** — entries are only ever `INSERT`ed (via `wallet_service._ledger`); there is no update or delete path. Corrections are reversing entries: `WITHDRAWAL_REVERSAL` (failed/rejected/cancelled payouts), `REFUND_REVERSAL` (`reverse_order`, idempotent — a second call nets to zero and no-ops), `ADJUSTMENT` (admin, reason required, audited).
- **Double-entry conservation** — every completed order posts legs to vendor, rider AND platform accounts; the nets always sum to what the customer paid (`economics()`), so the books balance.
- **Decimal-safe money** — all amounts are `Decimal`/`Numeric(12,2)`; `float()` appears only when serializing API responses, never in calculation. `pricing_service.money()` quantizes to cents (`ROUND_HALF_UP`).
- **Concurrency** — order status transitions take `SELECT ... FOR UPDATE` on the order row before `post_order` runs; withdrawals and refunds lock their rows; `earnings_posted_at` + the `(account_id, order_id, kind)` unique constraint make double-posting impossible; payments/withdrawals/debts carry unique idempotency keys.
- **Backend-only balances** — no endpoint accepts a balance; the only manual override is `POST /admin/wallets/accounts/{id}/adjust`, which writes an `ADJUSTMENT` entry with a mandatory reason and an audit record.

### 16. Security & Financial Protection

- **RBAC** — every `/admin/*` financial endpoint sits behind `require_roles(UserRole.ADMIN)`; customer wallet endpoints resolve the caller's own `WalletAccount` server-side (`vendor_wallet`/`rider_wallet` deps) so a user can only ever see or move their own money.
- **Paystack secret** — `PAYSTACK_SECRET_KEY` lives only in server config/env; no endpoint or frontend asset ever returns it.
- **Webhook verification** — `x-paystack-signature` is HMAC-SHA512 over the raw body, compared constant-time; the body is then only used to find the reference — the real status is always re-fetched from Paystack (`authenticate_webhook` + `verify`). Replayed webhooks are harmless: settle paths are status-guarded and idempotent.
- **Idempotency** — payments (`idempotency_key` unique), withdrawals (`reference` + `idempotency_key` unique, required header), refund requests (unique reference, one open per order, amount caps), settlements (`reference` unique), remittances (`reference` unique), cash payments (`cod-cash:{order_id}` key), ledger posting (`earnings_posted_at` + unique constraint).
- **Audit logging** — `audit_service.record` on every admin financial action: settlement create/status, remittance, withdrawal approve/process/paid/fail/reject/proof, wallet adjust, refund approve/reject/manual-paid/fail/switch, debt adjust, report export.
- **Input validation** — pydantic bounds on every money field (`decimal_places=2`, min/max), enum-checked statuses, mandatory reasons/references.
- **No silent edits** — completed financial records are never mutated; corrections are reversing ledger entries (§15). The only manual balance override is the audited `ADJUSTMENT` endpoint.
- **Self-dealing blocked** — `_forbid_self` rejects any admin action on a withdrawal whose owner is the admin's own user account (approve/process/paid/fail/reject, incl. the legacy transfers path).
- **Rate limiting** — `app/core/rate_limit.py` guards the sensitive operations: payment initiate/verify (existing), withdrawal requests + payout-account changes (10/5min), refund create/cancel (10/20 per 5min), and every admin financial mutation (20–30/min per action).
- **Payout account secrecy** — account numbers are masked everywhere except the admin withdrawal detail view (which needs the real destination to send money); audit logs and notifications only ever carry the masked form.
- **High-value confirmation** — manual payouts already require two distinct admin acts (approve → processing → confirm-paid with the external MoMo/bank reference) and the strict settled-funds check at the moment money leaves; refunds similarly require approve → Paystack-or-manual-paid with reference+proof.

### 17. Starter Account Restrictions

KORA EATS runs on a **Paystack Starter Business** account. The code enforces:

- **Collections only** — Paystack is used for customer payment collection (checkout + verify + Refunds API). Nothing else.
- **No Transfers** — `payout_mode` defaults to `"manual"` (the only valid production value for Starter). In manual mode `dispatch()` hard-raises, `reconcile_processing()` is a no-op, `handle_transfer_webhook()` returns immediately, and `set_payout_account` never calls `create_recipient`. The Transfers code path (`initiate_transfer`, `verify_transfer`, `create_recipient`) still exists but is unreachable unless `PAYOUT_MODE=paystack_transfers` is explicitly configured — that is the deliberate seam for a future Registered Business upgrade, which will add a separate payout provider module rather than editing this one.
- **No fake balances** — the Admin Payout Wallet is internal accounting only; `available_for_payouts` is derived from recorded settlements, adjustments and cash — never from Paystack balance APIs.
- **Manual payouts** — vendors/riders are paid by the admin from the external settlement account, with external reference + optional receipt proof required before `SUCCESS`.
- **Refunds** — online orders try the Paystack Refunds API first (subject to Paystack's pending-payout rules; `NEEDS_ATTENTION` is handled, never faked); manual refund only after Paystack definitively fails and the admin approves the switch. COD orders are never refundable.
- **No bypass attempts** — nothing creates Paystack transfer recipients, initiates transfers, or assumes Manual Payouts is enabled.

## Summary

The KORA EATS payment and wallet system is designed to:

1. **Collect all payments centrally** in the admin's Paystack account
2. **Automatically calculate and distribute** earnings based on configurable commissions
3. **Support both online and COD payments** with proper balance tracking
4. **Block riders with excessive COD debt** to protect platform revenue
5. **Allow admin control** over commission rates via dashboard
6. **Distinguish between platform and vendor discounts** for fair cost allocation
7. **Provide full visibility** to vendors, riders, and admins of all financial transactions
8. **Ensure financial safety** with hold periods, limits, and audit trails
9. **Pay vendors/riders by hand** from the settlement account (Starter account) with full audit trail
10. **Retain financial records** for 6 months for compliance
11. **Deduct rider commission on ALL deliveries** - including COD when rider remits cash

### Important: COD Commission Deduction

**Riders ALWAYS pay commission on COD deliveries:**
- Rider collects full delivery fee from customer (e.g., GH₵15)
- Rider wallet shows negative balance (-GH₵15)
- When rider remits cash to platform:
  - Platform deducts commission (e.g., 20% = GH₵3)
  - Rider receives their share (e.g., 80% = GH₵12)
  - Commission is recorded in platform's ledger
- This ensures platform revenue from ALL deliveries, not just online payments

The system is production-ready and handles all edge cases including refunds, disputes, failed payments, and account security.
