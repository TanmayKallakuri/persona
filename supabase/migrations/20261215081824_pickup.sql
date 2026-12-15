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
-- 3. Started. A welcome marks the connection before it types anything (signin_started_at,
--    through connection_signin_started), and types nothing without the mark. The mark is
--    refused while the site is stopped for the user, and while another welcome is at work
--    on the connection. A pickup's welcome also names the claim it was handed
--    (signin_claim, a new one each time a sign-in is handed out), and gets the mark only
--    while that claim is the current one and no welcome has started or ended on it: once any pass was made, by a pickup or by hand, code never makes
--    another. A founder's welcome names no claim: a second pass is a founder's to make.
--    The mark also tells a sign-in that never reached the site from one that may have
--    typed the login.
-- 4. Lost. A pickup can die with its work claimed. A sign-in that was claimed or started
--    and has no outcome after 15 minutes is closed as process_ended. A claimed dream that
--    is still open and has had no job start or end for an hour is stopped and its running
--    job abandoned. Nothing is run again by code. Without this the app would show a
--    sign-in or a dream that never ends, and app_start_dream would refuse every later
--    dream.
-- 5. Asking again. Only a sign-in that never started can be asked for again, with a new
--    tap from the user: it was claimed, closed as process_ended, and no welcome ever
--    marked a start, so nothing was typed. A sign-in that started stays as it ended,
--    recorded or not: its answer from the site may be a block or a rejection that was
--    lost on the way, and only a founder runs a second pass after that.
-- 6. Which sign-ins. A pickup names the sites it holds a usable login for, and is handed
--    sign-ins for those only: a pickup with a login missing takes nothing it cannot do.
--    The login a pickup holds is one for a site, shared by every user, so the app can ask
--    for a sign-in on a practice site only, and only such a sign-in is handed out. A real
--    site needs the user's own login first.
--
-- The app is told two more things about a site: signin_failed, for a sign-in that started
-- and kept no session, and signin_retry, for one that never started and can be asked for
-- again. A connection nobody asked a sign-in for and no welcome started is shown as not
-- connected, so Connect asks for one.

alter table public.account_connections
  add column signin_asked_at timestamptz,
  add column signin_claimed_at timestamptz,
  add column signin_claim uuid,
  add column signin_started_at timestamptz;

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
  p_status text, p_asked_at timestamptz, p_started_at timestamptz, p_outcome text
)
returns text
language sql immutable set search_path = ''
as $$
  select case
    when p_status is null then 'not_connected'
    when p_status <> 'new' then p_status
    -- Taken by a pickup and closed with no welcome ever started: the user may ask again.
    when p_outcome = 'process_ended' and p_started_at is null then 'signin_retry'
    -- A sign-in started and no session was kept.
    when p_outcome is not null then 'signin_failed'
    -- Nobody asked for a sign-in and no welcome is at work: Connect is the next step.
    when p_asked_at is null and p_started_at is null then 'not_connected'
    -- Asked for or started: a welcome signs in.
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
  -- The sign-in a pickup makes uses a login that is one for the site and not the user's
  -- own. That is right for a practice site and for no other.
  if not exists (select 1 from public.site_registry s where s.site = p_site and s.practice) then
    raise exception 'the site is not approved for a sign-in from the app';
  end if;
  -- connection_open refuses a site that is not approved or is stopped for the user.
  v_opened := public.connection_open(v_user, p_site);
  -- Ask for the sign-in. A connection whose sign-in is asked for, taken, started or ended
  -- is left as it is: a second tap never asks for a second pass. The one exception is a
  -- sign-in that was closed as process_ended with no welcome ever started: nothing was
  -- typed, so it is asked for again.
  update public.account_connections
  set signin_asked_at = now(), signin_claimed_at = null, signin_claim = null, signin_outcome = null
  where id = (v_opened->>'connection_id')::uuid and status = 'new'
    and signin_started_at is null
    and ((signin_asked_at is null and signin_outcome is null) or signin_outcome = 'process_ended');
  select * into v_connection from public.account_connections c
  where c.id = (v_opened->>'connection_id')::uuid;
  -- The profile name and the host list stay with the pipeline.
  return jsonb_build_object(
    'site', v_opened->>'site',
    'status', public.app_site_status(
      v_connection.status, v_connection.signin_asked_at, v_connection.signin_started_at,
      v_connection.signin_outcome)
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
        'status', public.app_site_status(
          c.status, c.signin_asked_at, c.signin_started_at, c.signin_outcome),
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
-- The welcome's side: mark the start before anything is typed.

create or replace function public.connection_signin_started(
  p_connection_id uuid, p_claim uuid default null
)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_connection public.account_connections%rowtype;
begin
  -- The row is locked to the end of the transaction: two starts are decided one by one.
  select * into v_connection from public.account_connections c
  where c.id = p_connection_id for update;
  if not found then
    raise exception 'connection not found';
  end if;
  -- A stop may have been opened since the welcome opened its connection.
  if exists (
    select 1 from public.site_stops s
    where s.user_id = v_connection.user_id and s.site = v_connection.site and s.cleared_at is null
  ) then
    raise exception 'this site is stopped';
  end if;
  -- One welcome at a time for a connection. A start with no outcome is a welcome at work,
  -- for as long as a welcome can take.
  if v_connection.signin_started_at is not null and v_connection.signin_outcome is null
     and v_connection.signin_started_at > now() - interval '15 minutes' then
    raise exception 'a sign-in is already running for this connection';
  end if;
  -- A pickup's welcome names the claim it was handed. It starts only while that claim is
  -- the current one and nothing has started or ended on it. A welcome that was held up
  -- while its sign-in was closed, asked for again or run by hand is refused here.
  if p_claim is not null and (
    v_connection.status <> 'new'
    or v_connection.signin_claim is distinct from p_claim
    or v_connection.signin_started_at is not null
    or v_connection.signin_outcome is not null
  ) then
    raise exception 'this sign-in is no longer the one that was handed out';
  end if;
  -- The outcome is the latest pass's: a new pass starts with none.
  update public.account_connections
  set signin_started_at = now(), signin_outcome = null
  where id = p_connection_id;
  -- The claim that was checked goes back with the reply. A caller that named one and does
  -- not get it back knows it was not looked at, and types nothing.
  return jsonb_build_object('connection_id', p_connection_id, 'started', true, 'claim', p_claim);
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
  -- Lost sign-ins: claimed or started, and no outcome came. Closed, never run again.
  -- greatest() passes over a mark that is not set.
  update public.account_connections
  set signin_outcome = 'process_ended'
  where status = 'new' and signin_outcome is null
    and greatest(signin_claimed_at, signin_started_at) < now() - interval '15 minutes';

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
  -- With no list nothing matches. Not one a welcome has started on: a founder is running
  -- it by hand. The site has to be a practice site (the login is one for the site, not
  -- the user's own), approved still, and not stopped for the user.
  select c.* into v_connection
  from public.account_connections c
  join public.site_registry s on s.site = c.site
  where c.status = 'new' and c.signin_asked_at is not null
    and c.signin_claimed_at is null and c.signin_outcome is null
    and c.signin_started_at is null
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
    update public.account_connections
    set signin_claimed_at = now(), signin_claim = gen_random_uuid()
    where id = v_connection.id
    returning * into v_connection;
    -- claim names this handing-out: the welcome gives it back when it marks its start.
    return jsonb_build_object('work', jsonb_build_object(
      'kind', 'welcome', 'user_id', v_connection.user_id, 'site', v_connection.site,
      'claim', v_connection.signin_claim));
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

-- The app's functions keep the grants they had: create or replace does not change them.
revoke all on function public.pickup_claim(text[]) from public, anon, authenticated;
grant execute on function public.pickup_claim(text[]) to service_role;
revoke all on function public.connection_signin_started(uuid, uuid) from public, anon, authenticated;
grant execute on function public.connection_signin_started(uuid, uuid) to service_role;
revoke all on function public.app_site_status(text, timestamptz, timestamptz, text)
  from public, anon, authenticated;
