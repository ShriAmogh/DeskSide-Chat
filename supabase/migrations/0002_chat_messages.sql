-- 0002_chat_messages.sql
-- Persist conversational assistant messages, referenced email metadata, and linked approval IDs.

begin;

create table if not exists public.chat_messages (
  id bigint generated always as identity primary key,
  principal_id uuid not null references public.principals(id) on delete cascade,
  role text not null check (role in ('user', 'assistant')),
  content text not null,
  tool_calls jsonb not null default '[]'::jsonb,
  email_refs jsonb not null default '[]'::jsonb,
  approval_id bigint references public.approval_queue(id) on delete set null,
  correlation_id uuid not null,
  created_at timestamptz not null default now()
);

create index if not exists chat_messages_principal_created_idx
  on public.chat_messages (principal_id, created_at asc, id asc);

create index if not exists chat_messages_approval_id_idx
  on public.chat_messages (approval_id);

alter table public.chat_messages enable row level security;
alter table public.chat_messages force row level security;

drop policy if exists chat_messages_isolation_policy on public.chat_messages;
create policy chat_messages_isolation_policy on public.chat_messages
  for all
  using ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id)
  with check ((select nullif(current_setting('app.current_principal_id', true), '')::uuid) = principal_id);

commit;
