-- Step V: work the app asks for waits until a pickup takes it.
--
-- Until now nothing listed waiting work. A site the app connected and a dream the app
-- opened sat until a founder ran a script with their ids. This adds the marks a pickup
-- needs and the one function that hands work out.
--
-- 1. Asked. app_connect marks the connection (signin_asked_at) and app_start_dream marks
--    the dream (runner_asked_at). A connection or a dream a founder makes by hand has no
--    mark and is never handed out, so a hand-run script and a pickup do not meet.
-- 2. Claimed. pickup_claim hands out one piece of work and marks it in the same
--    transaction (signin_claimed_at, runner_claimed_at). What is claimed is never handed
--    out again: a welcome sign-in is one pass (CLAUDE.md rule 15) and a dream the app
--    opened is run once.
-- 3. Lost. A pickup can die with its work claimed. A claimed sign-in with no outcome
--    after 15 minutes is closed as process_ended. A claimed dream that is still open and
--    has had no job start or end for an hour is stopped and its running job abandoned.
--    Nothing is run again by code. Without this the app would show a sign-in or a dream
--    that never ends, and app_start_dream would refuse every later dream.
--
-- 4. Which sign-ins. A pickup names the sites it holds a usable login for, and is handed
--    sign-ins for those only: a pickup with a login missing takes nothing it cannot do.
--    The login a pickup holds is one for a site, shared by every user, so a sign-in is
--    handed out for a practice site only. A real site needs the user's own login first.
-- 5. Asking again. A sign-in that was closed as process_ended never reported an end, so
--    the user may ask for it again with a new tap. Any other end stays as it is: only a
--    founder runs a second pass after a sign-in the site answered.
--
-- The app is told two more things about a site: signin_failed, for a sign-in that ended
-- without a kept session, and signin_retry, for one that never reported an end and can be
-- asked for again. A connection nobody asked a sign-in for is shown as not connected, so
-- Connect asks for one. connection_open tells a caller when a pickup has the sign-in, so
-- that the welcome script is not run by hand beside it.

alter table public.account_connections
  add column signin_asked_at timestamptz,
  add column signin_claimed_at timestamptz;

alter table public.dreams
  add column runner_asked_at timestamptz,
  add column runner_claimed_at timestamptz;

create index account_connections_signin_waiting on public.account_connections (signin_asked_at)
  where signin_claimed_at is null and signin_outcome is null and status = 'new';
create index dreams_runner_waiting on public.dreams (runner_asked_at)
  where runner_claimed_at is null and status = 'open';

-- ---------------------------------------------------------------------------------------
-- What the app is told about a connection. Nulls stand for no connection.

create or replace function public.app_site_status(
  p_status text, p_asked_at timestamptz, p_outcome text
)
returns text
language sql immutable set search_path = ''
as $$
  select case
    when p_status is null then 'not_connected'
    when p_status <> 'new' then p_status
    -- Taken by a pickup, and no end was ever reported: the user may ask again.
    when p_outcome = 'process_ended' then 'signin_retry'
    -- A sign-in ended and no session was kept.
    when p_outcome is not null then 'signin_failed'
    -- Nobody asked for a sign-in yet, so Connect is still the next step.
    when p_asked_at is null then 'not_connected'
    -- Asked for: a pickup signs in.
    else 'new'
  end
$$;

-- ---------------------------------------------------------------------------------------
-- The app's side: mark what it asks for.

create or replace function public.app_connect(p_site text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_opened jsonb;
  v_connection public.account_connections%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  -- A token outlives its account for a while.
  if not exists (select 1 from auth.users u where u.id = v_user) then
    raise exception 'sign in first';
  end if;
  -- connection_open refuses a site that is not approved or is stopped for the user.
  v_opened := public.connection_open(v_user, p_site);
  -- Ask for the sign-in. A connection whose sign-in is asked for or taken, or ended with
  -- an answer from the site, is left as it is: a second tap never asks for a second pass.
  -- One that was closed as process_ended never reported an end, and is asked for again.
  update public.account_connections
  set signin_asked_at = now(), signin_claimed_at = null, signin_outcome = null
  where id = (v_opened->>'connection_id')::uuid and status = 'new'
    and ((signin_asked_at is null and signin_outcome is null) or signin_outcome = 'process_ended');
  select * into v_connection from public.account_connections c
  where c.id = (v_opened->>'connection_id')::uuid;
  -- The profile name and the host list stay with the pipeline.
  return jsonb_build_object(
    'site', v_opened->>'site',
    'status', public.app_site_status(
      v_connection.status, v_connection.signin_asked_at, v_connection.signin_outcome)
  );
end;
$$;

create or replace function public.app_start_dream()
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_sites text[];
  v_dream uuid := gen_random_uuid();
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  -- One call at a time for a user, so two taps cannot open two dreams.
  perform pg_advisory_xact_lock(hashtextextended('app_start_dream:' || v_user::text, 0));

  -- A dream that is still open is the answer: no second one.
  if exists (select 1 from public.dreams d where d.user_id = v_user and d.status = 'open') then
    return public.app_state();
  end if;
  -- A dream costs model calls and browser time. One start a day for a user.
  if exists (
    select 1 from public.dreams d
    where d.user_id = v_user and d.created_at > now() - interval '24 hours'
  ) then
    raise exception 'a dream was started less than a day ago';
  end if;

  select array_agg(c.site order by c.site) into v_sites
  from public.account_connections c
  join public.site_registry s on s.site = c.site
  where c.user_id = v_user and c.status = 'signed_in'
    and s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
    and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
    and not exists (
      select 1 from public.site_stops st
      where st.user_id = v_user and st.site = c.site and st.cleared_at is null);
  if v_sites is null then
    raise exception 'no site is signed in';
  end if;

  perform public.dream_open(
    v_dream, v_user, v_sites[1:20], least(50, 2 * least(20, cardinality(v_sites)))
  );
  -- The mark a pickup looks for. A dream a founder opens by hand has none.
  update public.dreams set runner_asked_at = now() where id = v_dream;
  return public.app_state();
end;
$$;

create or replace function public.app_state()
returns jsonb
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_dream public.dreams%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  select * into v_dream from public.dreams d
  where d.user_id = v_user order by d.created_at desc limit 1;

  return jsonb_build_object(
    'sites', coalesce((
      select jsonb_agg(jsonb_build_object(
        'site', s.site,
        'status', public.app_site_status(c.status, c.signin_asked_at, c.signin_outcome),
        'paused', exists (
          select 1 from public.site_stops st
          where st.user_id = v_user and st.site = s.site and st.cleared_at is null)
      ) order by s.site)
      from public.site_registry s
      left join public.account_connections c on c.site = s.site and c.user_id = v_user
      where s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
        and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
    ), '[]'::jsonb),
    'dream', case when v_dream.id is null then null else jsonb_build_object(
      'status', v_dream.status,
      'started_at', v_dream.created_at,
      'finished_at', v_dream.finished_at,
      'sites', cardinality(v_dream.sites),
      'sites_read', (
        select count(distinct j.site) from public.jobs j
        where j.dream_id = v_dream.id and j.role = 'account_reader' and j.state = 'done')
    ) end
  );
end;
$$;

-- ---------------------------------------------------------------------------------------
-- connection_open as it was (20261212192729), with one more thing in its reply: signin
-- is waiting when the app asked for a sign-in that no pickup has taken, taken when a
-- pickup has it and no end is recorded, and null otherwise.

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
    'allowed_hosts', v_site.allowed_hosts,
    'signin', case
      when v_connection.status <> 'new' or v_connection.signin_outcome is not null then null
      when v_connection.signin_claimed_at is not null then 'taken'
      when v_connection.signin_asked_at is not null then 'waiting'
    end
  );
end;
$$;

-- ---------------------------------------------------------------------------------------
-- The pickup's side: one piece of work for each call.

create or replace function public.pickup_claim(p_signin_sites text[])
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_connection public.account_connections%rowtype;
  v_dream public.dreams%rowtype;
begin
  -- Lost sign-ins: claimed, and no outcome came. Closed, never run again.
  update public.account_connections
  set signin_outcome = 'process_ended'
  where status = 'new' and signin_outcome is null
    and signin_claimed_at < now() - interval '15 minutes';

  -- Lost dreams: claimed, still open, and no job has started or ended for an hour. A job
  -- runs for 20 minutes at most, so an hour of silence means the pickup is gone.
  for v_dream in
    select d.* from public.dreams d
    where d.status = 'open' and d.runner_claimed_at is not null
      and greatest(
        d.runner_claimed_at,
        coalesce((
          select max(greatest(j.started_at, coalesce(j.finished_at, j.started_at)))
          from public.jobs j where j.dream_id = d.id), d.runner_claimed_at)
      ) < now() - interval '1 hour'
    for update of d skip locked
  loop
    update public.jobs
    set state = 'abandoned', reason_code = 'process_ended', finished_at = now()
    where dream_id = v_dream.id and state = 'running';
    update public.dreams set status = 'stopped', finished_at = now() where id = v_dream.id;
  end loop;

  -- A sign-in the app asked for, oldest first, on a site the caller holds a login for.
  -- With no list nothing matches. The site has to be a practice site (the login is one
  -- for the site, not the user's own), approved still, and not stopped for the user.
  select c.* into v_connection
  from public.account_connections c
  join public.site_registry s on s.site = c.site
  where c.status = 'new' and c.signin_asked_at is not null
    and c.signin_claimed_at is null and c.signin_outcome is null
    and c.site = any (p_signin_sites)
    and s.practice
    and s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
    and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
    and not exists (
      select 1 from public.site_stops st
      where st.user_id = c.user_id and st.site = c.site and st.cleared_at is null)
  order by c.signin_asked_at, c.id
  limit 1
  for update of c skip locked;
  if found then
    update public.account_connections set signin_claimed_at = now() where id = v_connection.id;
    return jsonb_build_object('work', jsonb_build_object(
      'kind', 'welcome', 'user_id', v_connection.user_id, 'site', v_connection.site));
  end if;

  -- A dream the app opened, oldest first.
  select d.* into v_dream
  from public.dreams d
  where d.status = 'open' and d.runner_asked_at is not null and d.runner_claimed_at is null
  order by d.runner_asked_at, d.id
  limit 1
  for update of d skip locked;
  if found then
    update public.dreams set runner_claimed_at = now() where id = v_dream.id;
    return jsonb_build_object('work', jsonb_build_object(
      'kind', 'dream', 'dream_id', v_dream.id, 'user_id', v_dream.user_id));
  end if;

  return jsonb_build_object('work', null);
end;
$$;

-- The app's functions and connection_open keep the grants they had: create or replace
-- does not change them.
revoke all on function public.pickup_claim(text[]) from public, anon, authenticated;
grant execute on function public.pickup_claim(text[]) to service_role;
revoke all on function public.app_site_status(text, timestamptz, text) from public, anon, authenticated;
