-- 0004_chat_sessions.sql
-- Multi-session chat support per principal with strict RLS isolation.

begin;

create table if not exists public.chat_sessions (
  id uuid primary key default gen_random_uuid(),
  principal_id uuid not null references public.principals(id) on delete cascade,
  title text not null default 'New Chat',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists chat_sessions_principal_updated_idx
  on public.chat_sessions (principal_id, updated_at desc, created_at desc);

alter table public.chat_sessions enable row level security;
alter table public.chat_sessions force row level security;

drop policy if exists chat_sessions_isolation_policy on public.chat_sessions;
create policy chat_sessions_isolation_policy on public.chat_sessions
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id);

alter table public.chat_messages
  add column if not exists session_id uuid references public.chat_sessions(id) on delete cascade;

create index if not exists chat_messages_principal_session_created_idx
  on public.chat_messages (principal_id, session_id, created_at asc, id asc);

commit;
