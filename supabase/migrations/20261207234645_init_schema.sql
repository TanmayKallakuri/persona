-- Persona skeleton schema: five tables, each readable only by its own user.
-- Writes come only from the ingest endpoint, which uses the service role.

create table public.site_registry (
  site text primary key,
  signin_url text,
  signed_in_marker text,
  account_map jsonb not null default '{}'::jsonb,
  readonly_post_allowlist jsonb not null default '[]'::jsonb,
  forbidden_patterns jsonb not null default '[]'::jsonb,
  export_method jsonb,
  agent_policy_quote text,
  agent_policy_checked_at date,
  collector_order text[] not null default '{}',
  approved_by text,
  approved_at timestamptz,
  updated_at timestamptz not null default now()
);

create table public.events (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  site text not null references public.site_registry (site),
  collector text not null check (collector in ('export', 'email', 'session', 'api')),
  type text not null check (type in ('viewed', 'searched', 'saved', 'purchased', 'returned', 'reviewed', 'booked')),
  occurred_at timestamptz not null,
  item_ref text not null,
  merchant text,
  category text,
  amount numeric(12, 2),
  currency char(3),
  payload jsonb not null default '{}'::jsonb,
  raw_ref text,
  run_id uuid,
  captured_at timestamptz not null default now(),
  constraint events_no_duplicates unique (user_id, site, type, item_ref, occurred_at)
);
create index events_user_time on public.events (user_id, occurred_at desc);
create index events_site on public.events (site);

create table public.traits (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  name text not null,
  value jsonb not null,
  confidence real not null check (confidence between 0 and 1),
  evidence uuid[] not null default '{}',
  time_window tstzrange,
  computed_at timestamptz not null default now(),
  constraint traits_one_per_window unique nulls not distinct (user_id, name, time_window)
);

create table public.danger_ledger (
  id bigint generated always as identity primary key,
  user_id uuid references auth.users (id) on delete cascade,
  site text not null,
  run_id uuid,
  kind text not null check (kind in ('captcha', 'challenge', 'http_403', 'http_429', 'unexpected_mfa', 'tos_notice', 'blocked_action')),
  detail jsonb,
  fallback_collector text,
  occurred_at timestamptz not null default now()
);
create index danger_ledger_site_time on public.danger_ledger (site, occurred_at desc);
create index danger_ledger_user on public.danger_ledger (user_id);

create table public.trace_steps (
  id bigint generated always as identity primary key,
  user_id uuid references auth.users (id) on delete cascade,
  run_id uuid not null,
  site text not null,
  step int not null,
  tool text not null,
  args_redacted jsonb,
  url text,
  allowed boolean not null,
  latency_ms int,
  tokens_in int,
  tokens_out int,
  created_at timestamptz not null default now(),
  constraint trace_steps_one_per_step unique (run_id, step)
);
create index trace_steps_user_run on public.trace_steps (user_id, run_id, step);

alter table public.site_registry enable row level security;
alter table public.events enable row level security;
alter table public.traits enable row level security;
alter table public.danger_ledger enable row level security;
alter table public.trace_steps enable row level security;

-- Least privilege: signed-in users may only read. Nothing for anonymous callers.
revoke all on public.site_registry, public.events, public.traits, public.danger_ledger, public.trace_steps from anon, authenticated;
grant select on public.site_registry, public.events, public.traits, public.danger_ledger, public.trace_steps to authenticated;
grant select, insert, update, delete on public.site_registry, public.events, public.traits, public.danger_ledger, public.trace_steps to service_role;

create policy "read own events" on public.events
  for select to authenticated using ((select auth.uid()) = user_id);
create policy "read own traits" on public.traits
  for select to authenticated using ((select auth.uid()) = user_id);
create policy "read own danger ledger" on public.danger_ledger
  for select to authenticated using ((select auth.uid()) = user_id);
create policy "read own trace steps" on public.trace_steps
  for select to authenticated using ((select auth.uid()) = user_id);
create policy "read site registry" on public.site_registry
  for select to authenticated using (true);
