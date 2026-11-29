-- KORA EATS — full reset, keeping ONLY the admin user account (+ its profile).
-- Run this in the Neon SQL Editor (console.neon.tech) against the SAME database
-- that Render uses (the DATABASE_URL secret on the kora-eats service), or with:
--   psql "<your Neon DATABASE_URL>" -f wipe_keep_admin.sql
--
-- It empties every business/transactional table (orders, payments, wallets,
-- vendors, menu, riders, chats, notifications...) and deletes every user except
-- ADMIN. system_settings and alembic_version are kept (app config, not data).

BEGIN;

-- 1) All business data. CASCADE also clears anything referencing these tables.
TRUNCATE TABLE
  addresses,
  ai_messages, ai_conversations,
  audit_logs,
  cart_items, carts,
  categories, coupons, coupon_usage,
  customer_preferences,
  deliveries, delivery_tracking, delivery_riders,
  dev_provider_sessions,
  email_verifications,
  favorites,
  group_order_items, group_order_members, group_order_preferences, group_orders,
  ledger_entries,
  menu_items,
  notifications,
  order_items, order_status_history, orders,
  password_reset_tokens, payments, payout_accounts,
  promotions, push_subscriptions,
  recommendation_events, refresh_tokens,
  reviews,
  support_tickets,
  vendor_documents, vendor_hours, vendors,
  wallet_accounts, wallet_payments, waste_logs
CASCADE;

-- 2) Delete every non-admin user and their profile (all other user-linked
--    tables were emptied above).
DELETE FROM user_profiles
 WHERE user_id IN (SELECT id FROM users WHERE role::text <> 'ADMIN');
DELETE FROM users WHERE role::text <> 'ADMIN';

COMMIT;

-- 3) Sanity check — should show only ADMIN rows:
--    SELECT id, email, role::text FROM users;
