-- 0003_calendar_and_prep.sql
-- Phase 2 schema for Google Calendar staged events and meeting prep notes.
-- Follows Supabase Postgres Best Practices:
--   - bigint generated always as identity primary keys
--   - timestamptz and text[] / text with check constraints
--   - Enabled & forced RLS on all public.* tables with initPlan-cached current_setting()
--   - Indexes on principal_id, approval_id, FK, and start_time columns
--   - private.touch_updated_at() triggers for updated_at maintenance

begin;

-- =============================================================================
-- 1. Staged Calendar Events (linked 1:1 with public.approval_queue)
-- =============================================================================
create table if not exists public.staged_calendar_events (
  id bigint generated always as identity primary key,
  principal_id uuid not null references public.principals(id) on delete cascade,
  approval_id bigint not null unique references public.approval_queue(id) on delete cascade,
  triaged_email_id bigint references public.triaged_emails(id) on delete set null,
  calendar_id text not null default 'primary',
  summary text not null,
  description text,
  location text,
  start_time timestamptz not null,
  end_time timestamptz not null,
  timezone text not null,
  attendees text[] not null default '{}',
  add_google_meet boolean not null default false,
  freebusy_checked_at timestamptz not null,
  google_event_id text,
  html_link text,
  meet_link text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists staged_calendar_events_principal_start_idx
  on public.staged_calendar_events (principal_id, start_time asc);
create index if not exists staged_calendar_events_approval_id_idx
  on public.staged_calendar_events (approval_id);
create index if not exists staged_calendar_events_triaged_email_id_idx
  on public.staged_calendar_events (triaged_email_id);
create index if not exists staged_calendar_events_start_time_idx
  on public.staged_calendar_events (start_time);

drop trigger if exists staged_calendar_events_touch_updated_at on public.staged_calendar_events;
create trigger staged_calendar_events_touch_updated_at
  before update on public.staged_calendar_events
  for each row execute function private.touch_updated_at();

-- =============================================================================
-- 2. Meeting Prep Notes & Reminders
-- =============================================================================
create table if not exists public.meeting_prep_notes (
  id bigint generated always as identity primary key,
  principal_id uuid not null references public.principals(id) on delete cascade,
  google_event_id text,
  event_summary text not null,
  event_start timestamptz,
  prep_notes text not null,
  reminder_at timestamptz,
  status text not null default 'active' check (status in ('active', 'completed', 'dismissed')),
  correlation_id uuid not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists meeting_prep_notes_principal_status_idx
  on public.meeting_prep_notes (principal_id, status, event_start asc);
create index if not exists meeting_prep_notes_correlation_id_idx
  on public.meeting_prep_notes (correlation_id);

drop trigger if exists meeting_prep_notes_touch_updated_at on public.meeting_prep_notes;
create trigger meeting_prep_notes_touch_updated_at
  before update on public.meeting_prep_notes
  for each row execute function private.touch_updated_at();

-- =============================================================================
-- 3. Row-Level Security (enable & force on both public.* tables)
-- =============================================================================
alter table public.staged_calendar_events enable row level security;
alter table public.staged_calendar_events force row level security;
drop policy if exists staged_calendar_events_isolation_policy on public.staged_calendar_events;
create policy staged_calendar_events_isolation_policy on public.staged_calendar_events
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id);

alter table public.meeting_prep_notes enable row level security;
alter table public.meeting_prep_notes force row level security;
drop policy if exists meeting_prep_notes_isolation_policy on public.meeting_prep_notes;
create policy meeting_prep_notes_isolation_policy on public.meeting_prep_notes
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id);

commit;
