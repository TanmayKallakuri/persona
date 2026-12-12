-- Step L: account connections and kept sessions.
--
-- A connection is one user's link to one site. It names the Kernel profile that keeps the
-- user's signed-in session for that site. The user signs in once, at the welcome. A dream
-- never signs in.
--
-- 1. account_connections holds one connection per user and site.
-- 2. connection_open makes or returns it. connection_signin records what a welcome sign-in
--    ended with, and opens a stop when the site blocked it or rejected the login.
-- 3. job_start starts an account_reader job only on a connection that is signed in. The job
--    carries the connection's id, and the reply names its profile.
-- 4. dream_state lists a site as a reader site only when the dream's user has a signed-in
--    connection to it. An approved site without one is listed under waiting_sites.
-- 5. A job that finds the kept session signed out, or finds no kept session, sets the
--    connection to needs_sign_in. Nothing signs in again until the user does.

create table public.account_connections (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  site text not null references public.site_registry (site),
  profile_name text not null unique
    constraint account_connections_profile_name check (profile_name ~ '^persona-[0-9a-f]{32}$'),
  status text not null default 'new'
    constraint account_connections_status check (status in ('new', 'signed_in', 'needs_sign_in')),
  signin_outcome text
    constraint account_connections_outcome check (signin_outcome is null or signin_outcome ~ '^[a-z0-9_]{1,40}$'),
  created_at timestamptz not null default now(),
  signed_in_at timestamptz,
  checked_at timestamptz,
  constraint account_connections_one_per_site unique (user_id, site)
);
comment on table public.account_connections is
  'One user''s link to one site, and the name of the Kernel profile that keeps its signed-in session.';
alter table public.account_connections enable row level security;
revoke all on table public.account_connections from public, anon, authenticated;
grant select, insert, update on table public.account_connections to service_role;

alter table public.jobs
  add column connection_id uuid references public.account_connections (id) on delete set null;

create or replace function public.connection_open(p_user_id uuid, p_site text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_site public.site_registry%rowtype;
  v_connection public.account_connections%rowtype;
  v_id uuid;
begin
  if p_user_id is null or p_site is null then
    raise exception 'user_id and site are required';
  end if;
  select * into v_site from public.site_registry s where s.site = p_site;
  if not found or v_site.approved_at is null or jsonb_array_length(v_site.read_addresses) = 0
     or v_site.hosts_approved_at is null or jsonb_array_length(v_site.allowed_hosts) = 0 then
    raise exception 'the site is not approved for a signed-in read';
  end if;
  if exists (
    select 1 from public.site_stops s
    where s.user_id = p_user_id and s.site = p_site and s.cleared_at is null
  ) then
    raise exception 'this site is stopped';
  end if;

  select * into v_connection from public.account_connections c
  where c.user_id = p_user_id and c.site = p_site for update;
  if not found then
    v_id := gen_random_uuid();
    insert into public.account_connections (id, user_id, site, profile_name)
    values (v_id, p_user_id, p_site, 'persona-' || replace(v_id::text, '-', ''))
    returning * into v_connection;
  end if;

  return jsonb_build_object(
    'connection_id', v_connection.id, 'site', v_connection.site,
    'profile_name', v_connection.profile_name, 'status', v_connection.status,
    'allowed_hosts', v_site.allowed_hosts
  );
end;
$$;

create or replace function public.connection_signin(
  p_connection_id uuid, p_run_id uuid, p_outcome text, p_trace_steps jsonb default null
)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_connection public.account_connections%rowtype;
  v_danger jsonb;
  v_stored jsonb := '{}'::jsonb;
  v_stopped boolean := false;
begin
  select * into v_connection from public.account_connections c
  where c.id = p_connection_id for update;
  if not found then
    raise exception 'connection not found';
  end if;
  if p_run_id is null then
    raise exception 'run_id is required';
  end if;
  if p_outcome is null or p_outcome !~ '^[a-z0-9_]{1,40}$' then
    raise exception 'outcome must be a reason code';
  end if;

  if p_outcome in ('http_403', 'http_429', 'captcha', 'unexpected_mfa') then
    v_danger := jsonb_build_array(jsonb_build_object('kind', p_outcome, 'detail', '{}'::jsonb));
  end if;
  if p_trace_steps is not null or v_danger is not null then
    v_stored := public.ingest_batch(
      v_connection.user_id, v_connection.site, p_run_id, null, p_trace_steps, v_danger, null
    );
  end if;

  -- The site blocked the sign-in or rejected the login: no second try by code.
  if v_danger is not null or p_outcome = 'signin_rejected' then
    insert into public.site_stops (user_id, site, reason_code)
    values (v_connection.user_id, v_connection.site, p_outcome)
    on conflict (user_id, site) where cleared_at is null do nothing;
    v_stopped := true;
  end if;

  update public.account_connections
  set signin_outcome = p_outcome,
      status = case when p_outcome = 'signed_in' then 'signed_in' else status end,
      signed_in_at = case when p_outcome = 'signed_in' then now() else signed_in_at end
  where id = p_connection_id
  returning * into v_connection;

  return jsonb_build_object(
    'connection_id', v_connection.id, 'status', v_connection.status,
    'stopped', v_stopped, 'stored', v_stored
  );
end;
$$;

create or replace function public.job_start(p_dream_id uuid, p_role text, p_site text, p_chosen_by text, p_fallback boolean default false)
returns jsonb
language plpgsql
set search_path to ''
as $fn$
declare
  v_dream public.dreams%rowtype;
  v_jobs int;
  v_attempts int;
  v_job uuid;
  v_read jsonb;
  v_hosts jsonb;
  v_connection uuid;
  v_profile text;
begin
  select * into v_dream from public.dreams where id = p_dream_id for update;
  if not found then
    raise exception 'dream not found';
  end if;
  if v_dream.status <> 'open' then
    raise exception 'the dream is %', v_dream.status;
  end if;
  if p_site is null or not (p_site = any (v_dream.sites)) then
    raise exception 'the site is not in this dream';
  end if;
  if exists (select 1 from public.jobs where dream_id = p_dream_id and state = 'running') then
    raise exception 'a job is still running in this dream';
  end if;
  select count(*) into v_jobs from public.jobs where dream_id = p_dream_id;
  if v_jobs >= v_dream.max_jobs then
    raise exception 'the job limit of this dream is reached';
  end if;
  if exists (
    select 1 from public.jobs
    where dream_id = p_dream_id and role = p_role and site = p_site
      and state in ('done', 'blocked')
  ) then
    raise exception 'this site is already done or blocked in this dream';
  end if;
  select count(*) into v_attempts from public.jobs
  where dream_id = p_dream_id and role = p_role and site = p_site;
  if v_attempts >= 2 then
    raise exception 'this site has had its two attempts';
  end if;

  if p_role = 'account_reader' then
    select s.read_addresses into v_read from public.site_registry s
    where s.site = p_site and s.approved_at is not null
      and jsonb_array_length(s.read_addresses) > 0;
    if v_read is null then
      raise exception 'the site is not approved for a signed-in read';
    end if;
    select s.allowed_hosts into v_hosts from public.site_registry s
    where s.site = p_site and s.hosts_approved_at is not null
      and jsonb_array_length(s.allowed_hosts) > 0;
    if v_hosts is null then
      raise exception 'the site has no approved hosts for a signed-in browser';
    end if;
    select c.id, c.profile_name into v_connection, v_profile
    from public.account_connections c
    where c.user_id = v_dream.user_id and c.site = p_site and c.status = 'signed_in';
    if v_connection is null then
      raise exception 'the user has no signed-in connection to this site';
    end if;
  end if;

  insert into public.jobs (dream_id, seq, role, site, attempt, chosen_by, fallback, connection_id)
  values (p_dream_id, v_jobs + 1, p_role, p_site, v_attempts + 1, p_chosen_by,
          coalesce(p_fallback, false), v_connection)
  returning id into v_job;

  return public.dream_state(p_dream_id)
    || jsonb_build_object('job_id', v_job)
    || case when v_read is null then '{}'::jsonb
            else jsonb_build_object('read_addresses', v_read, 'allowed_hosts', v_hosts,
              'connection_id', v_connection, 'profile_name', v_profile) end;
end;
$fn$;

create or replace function public.dream_state_base(p_dream_id uuid)
returns jsonb
language sql
stable
set search_path to ''
as $fn$
  select jsonb_build_object(
    'dream_id', d.id,
    'status', d.status,
    'sites', to_jsonb(d.sites),
    'reader_sites', coalesce((
      select jsonb_agg(u.site order by u.position)
      from unnest(d.sites) with ordinality as u(site, position)
      join public.site_registry s on s.site = u.site
      where s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
        and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
        and exists (select 1 from public.account_connections c
                    where c.user_id = d.user_id and c.site = u.site and c.status = 'signed_in')
    ), '[]'::jsonb),
    'waiting_sites', coalesce((
      select jsonb_agg(u.site order by u.position)
      from unnest(d.sites) with ordinality as u(site, position)
      join public.site_registry s on s.site = u.site
      where s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
        and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
        and not exists (select 1 from public.account_connections c
                        where c.user_id = d.user_id and c.site = u.site and c.status = 'signed_in')
    ), '[]'::jsonb),
    'max_jobs', d.max_jobs,
    'jobs', coalesce((
      select jsonb_agg(jsonb_build_object(
        'job_id', j.id, 'seq', j.seq, 'role', j.role, 'site', j.site, 'attempt', j.attempt,
        'state', j.state, 'reason_code', j.reason_code, 'chosen_by', j.chosen_by,
        'fallback', j.fallback, 'counts', j.counts
      ) order by j.seq)
      from public.jobs j where j.dream_id = d.id
    ), '[]'::jsonb)
  )
  from public.dreams d where d.id = p_dream_id;
$fn$;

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
    if new.connection_id is not null then
      if new.state = 'failed' and new.reason_code in ('session_not_signed_in', 'no_kept_session') then
        update public.account_connections
        set status = 'needs_sign_in', checked_at = now() where id = new.connection_id;
      elsif new.state = 'done' then
        update public.account_connections set checked_at = now() where id = new.connection_id;
      end if;
    end if;
  end if;
  return new;
end;
$$;

revoke all on function public.connection_open(uuid, text) from public, anon, authenticated;
revoke all on function public.connection_signin(uuid, uuid, text, jsonb) from public, anon, authenticated;
grant execute on function public.connection_open(uuid, text) to service_role;
grant execute on function public.connection_signin(uuid, uuid, text, jsonb) to service_role;
