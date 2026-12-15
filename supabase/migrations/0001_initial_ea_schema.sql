-- 0001_initial_ea_schema.sql
-- Initial schema for the Executive Assistant Agent (Phase 1: Gmail Triage, Approval Gate, Audit Log)
-- Follows Supabase Postgres Best Practices:
--   - Private schema unexposed to PostgREST (anon/authenticated)
--   - bigint generated always as identity primary keys for sequential tables
--   - text + check constraints, timestamptz, and jsonb data types
--   - Enabled & forced RLS on all public.* tables with initPlan-cached current_setting()
--   - Indexes on all principal_id, foreign key, status, and correlation_id columns

begin;

-- =============================================================================
-- 1. Private schema (not exposed via PostgREST)
-- =============================================================================
create schema if not exists private;

revoke all on schema private from public;
revoke all on schema private from anon, authenticated;

create or replace function private.touch_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

revoke execute on function private.touch_updated_at() from public, anon, authenticated;

create table if not exists private.oauth_connections (
  id bigint generated always as identity primary key,
  principal_id uuid not null,
  provider text not null check (provider in ('google')),
  google_email text not null,
  scopes text[] not null,
  encrypted_access_token text not null,
  encrypted_refresh_token text not null,
  token_expires_at timestamptz,
  gmail_history_id text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (principal_id, provider)
);

revoke all on table private.oauth_connections from public, anon, authenticated;
alter table private.oauth_connections enable row level security;

create index if not exists oauth_connections_principal_id_idx
  on private.oauth_connections (principal_id);

drop trigger if exists oauth_connections_touch_updated_at on private.oauth_connections;
create trigger oauth_connections_touch_updated_at
  before update on private.oauth_connections
  for each row execute function private.touch_updated_at();

-- =============================================================================
-- 2. Public tables (RLS enabled & forced per principal)
-- =============================================================================
create table if not exists public.principals (
  id uuid primary key,
  email text not null unique,
  display_name text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

drop trigger if exists principals_touch_updated_at on public.principals;
create trigger principals_touch_updated_at
  before update on public.principals
  for each row execute function private.touch_updated_at();

create table if not exists public.assistant_rules (
  principal_id uuid primary key references public.principals(id) on delete cascade,
  access_permissions jsonb not null,
  sensitivity_keywords text[] not null,
  vip_senders text[] not null default '{}',
  reply_templates jsonb not null default '{}'::jsonb,
  daily_brief_time text not null default '08:30',
  timezone text not null default 'Asia/Kolkata',
  updated_at timestamptz not null default now()
);

drop trigger if exists assistant_rules_touch_updated_at on public.assistant_rules;
create trigger assistant_rules_touch_updated_at
  before update on public.assistant_rules
  for each row execute function private.touch_updated_at();

create table if not exists public.triaged_emails (
  id bigint generated always as identity primary key,
  principal_id uuid not null references public.principals(id) on delete cascade,
  gmail_message_id text not null,
  gmail_thread_id text not null,
  sender_email text not null,
  sender_name text,
  subject text not null,
  redacted_summary text,
  received_at timestamptz not null,
  classification text not null check (classification in ('ROUTINE', 'SENSITIVE')),
  sensitivity_reasons text[] not null default '{}',
  triage_status text not null check (triage_status in ('triaged', 'draft_staged', 'escalated', 'resolved', 'ignored')),
  correlation_id uuid not null,
  created_at timestamptz not null default now(),
  unique (principal_id, gmail_message_id)
);

create index if not exists triaged_emails_principal_received_idx
  on public.triaged_emails (principal_id, received_at desc);
create index if not exists triaged_emails_principal_status_idx
  on public.triaged_emails (principal_id, triage_status);
create index if not exists triaged_emails_correlation_id_idx
  on public.triaged_emails (correlation_id);

create table if not exists public.approval_queue (
  id bigint generated always as identity primary key,
  principal_id uuid not null references public.principals(id) on delete cascade,
  triaged_email_id bigint references public.triaged_emails(id) on delete set null,
  action_type text not null check (action_type in ('gmail_send_draft', 'gmail_escalated_review', 'calendar_create_event')),
  sensitivity_level text not null check (sensitivity_level in ('ROUTINE', 'SENSITIVE')),
  status text not null check (status in ('pending_approval', 'approved', 'rejected', 'escalated', 'executed', 'failed')),
  gmail_draft_id text,
  gmail_thread_id text,
  recipient_email text,
  subject text,
  draft_body text,
  escalation_note text,
  approved_by uuid,
  approved_at timestamptz,
  executed_at timestamptz,
  rejection_reason text,
  correlation_id uuid not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists approval_queue_principal_status_idx
  on public.approval_queue (principal_id, status, created_at desc);
create index if not exists approval_queue_triaged_email_id_idx
  on public.approval_queue (triaged_email_id);
create index if not exists approval_queue_status_idx
  on public.approval_queue (status);
create index if not exists approval_queue_correlation_id_idx
  on public.approval_queue (correlation_id);

drop trigger if exists approval_queue_touch_updated_at on public.approval_queue;
create trigger approval_queue_touch_updated_at
  before update on public.approval_queue
  for each row execute function private.touch_updated_at();

create table if not exists public.audit_logs (
  id bigint generated always as identity primary key,
  principal_id uuid not null references public.principals(id) on delete cascade,
  correlation_id uuid not null,
  action_type text not null,
  sensitivity_level text not null check (sensitivity_level in ('ROUTINE', 'SENSITIVE', 'SYSTEM')),
  approval_status text not null,
  payload_summary jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists audit_logs_principal_created_idx
  on public.audit_logs (principal_id, created_at desc);
create index if not exists audit_logs_correlation_id_idx
  on public.audit_logs (correlation_id);

-- =============================================================================
-- 3. Row-Level Security (enable & force on all public.* tables)
-- =============================================================================
alter table public.principals enable row level security;
alter table public.principals force row level security;
drop policy if exists principals_isolation_policy on public.principals;
create policy principals_isolation_policy on public.principals
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = id);

alter table public.assistant_rules enable row level security;
alter table public.assistant_rules force row level security;
drop policy if exists assistant_rules_isolation_policy on public.assistant_rules;
create policy assistant_rules_isolation_policy on public.assistant_rules
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id);

alter table public.triaged_emails enable row level security;
alter table public.triaged_emails force row level security;
drop policy if exists triaged_emails_isolation_policy on public.triaged_emails;
create policy triaged_emails_isolation_policy on public.triaged_emails
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id);

alter table public.approval_queue enable row level security;
alter table public.approval_queue force row level security;
drop policy if exists approval_queue_isolation_policy on public.approval_queue;
create policy approval_queue_isolation_policy on public.approval_queue
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id);

alter table public.audit_logs enable row level security;
alter table public.audit_logs force row level security;
drop policy if exists audit_logs_isolation_policy on public.audit_logs;
create policy audit_logs_isolation_policy on public.audit_logs
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id);

commit;
