-- Step J backend, part 2: a stop on a site that outlives the dream.
--
-- 1. site_stops keeps one open stop per user and site. It is opened when an account_reader
--    job ends blocked, or failed with a rejected sign-in or without its page block.
-- 2. A new account_reader job for a stopped site is refused, in any dream.
-- 3. A job that ends without its page block may not have stored events.
-- 4. dream_state also lists the user's stopped sites. Only a person clears a stop.

create table public.site_stops (
  id bigint generated always as identity primary key,
  user_id uuid not null,
  site text not null constraint site_stops_site check (site ~ '^[a-z0-9-]{1,60}$'),
  reason_code text not null constraint site_stops_reason check (reason_code ~ '^[a-z0-9_]{1,40}$'),
  job_id uuid references public.jobs (id) on delete set null,
  created_at timestamptz not null default now(),
  cleared_at timestamptz,
  cleared_by text constraint site_stops_cleared_by check (cleared_by is null or cleared_by ~ '^[a-z0-9_.:-]{1,80}$')
);
comment on table public.site_stops is
  'A site the pipeline may not sign in to again for this user until a person clears the stop.';
create unique index site_stops_one_open on public.site_stops (user_id, site) where cleared_at is null;
alter table public.site_stops enable row level security;
revoke all on table public.site_stops from public, anon, authenticated;
grant select, insert, update on table public.site_stops to service_role;

create or replace function public.jobs_stop_guard()
returns trigger
language plpgsql security invoker set search_path = ''
as $$
declare
  v_user uuid;
begin
  if tg_op = 'INSERT' then
    if new.role = 'account_reader' then
      select d.user_id into v_user from public.dreams d where d.id = new.dream_id;
      if exists (
        select 1 from public.site_stops s
        where s.user_id = v_user and s.site = new.site and s.cleared_at is null
      ) then
        raise exception 'this site is stopped';
      end if;
    end if;
    return new;
  end if;

  if new.role = 'account_reader' and new.state is distinct from old.state then
    if new.state = 'failed' and new.reason_code in ('page_block_lost', 'page_block_not_set')
       and exists (select 1 from public.events e where e.run_id = new.id) then
      raise exception 'a job that ends without its page block stores no events';
    end if;
    if new.state = 'blocked'
       or (new.state = 'failed'
           and new.reason_code in ('signin_rejected', 'page_block_lost', 'page_block_not_set')) then
      select d.user_id into v_user from public.dreams d where d.id = new.dream_id;
      insert into public.site_stops (user_id, site, reason_code, job_id)
      values (v_user, new.site, new.reason_code, new.id)
      on conflict (user_id, site) where cleared_at is null do nothing;
    end if;
  end if;
  return new;
end;
$$;

create trigger jobs_stop_guard
  before insert or update on public.jobs
  for each row execute function public.jobs_stop_guard();

alter function public.dream_state(uuid) rename to dream_state_base;

create function public.dream_state(p_dream_id uuid)
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select public.dream_state_base(p_dream_id) || jsonb_build_object(
    'stopped_sites', coalesce((
      select jsonb_agg(s.site order by s.site)
      from public.site_stops s
      join public.dreams d on d.user_id = s.user_id
      where d.id = p_dream_id and s.cleared_at is null), '[]'::jsonb));
$$;

create or replace function public.site_stop_clear(p_user_id uuid, p_site text, p_cleared_by text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_n integer;
begin
  if p_user_id is null or p_site is null then
    raise exception 'user_id and site are required';
  end if;
  if p_cleared_by is null or p_cleared_by !~ '^[a-z0-9_.:-]{1,80}$' then
    raise exception 'cleared_by must say who cleared the stop';
  end if;
  update public.site_stops
  set cleared_at = now(), cleared_by = p_cleared_by
  where user_id = p_user_id and site = p_site and cleared_at is null;
  get diagnostics v_n = row_count;
  return jsonb_build_object('cleared', v_n);
end;
$$;

revoke all on function public.jobs_stop_guard() from public, anon, authenticated;
revoke all on function public.dream_state(uuid) from public, anon, authenticated;
revoke all on function public.dream_state_base(uuid) from public, anon, authenticated;
revoke all on function public.site_stop_clear(uuid, text, text) from public, anon, authenticated;
grant execute on function public.jobs_stop_guard() to service_role;
grant execute on function public.dream_state(uuid) to service_role;
grant execute on function public.dream_state_base(uuid) to service_role;
grant execute on function public.site_stop_clear(uuid, text, text) to service_role;
