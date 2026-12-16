-- Step Y: a real site is connected by the one person whose login is saved for it.
--
-- A welcome signs in with the login that is saved for the site. For a practice site that
-- login is a test account, and any user may be signed in with it. For a real site it is
-- one person's own account. Signed in for anybody else, that person's account would be
-- kept in another user's connection and read into another user's data. So until now the
-- app could ask for a sign-in on a practice site only, and nothing stopped a welcome run
-- by hand with the wrong user.
--
-- 1. site_login_owners says whose login is saved for a real site: one user for a site. A
--    founder writes the row by hand, after that person saved their own login. Nothing in
--    the app or the pipeline writes it. With no row, nobody is signed in to the site.
-- 2. site_login_is_for is the one question asked everywhere: may this user be signed in
--    with the login saved for this site? Yes on a practice site, and on a real site only
--    for the user the row names.
-- 3. connection_signin_started asks it before it gives the start mark. A welcome types
--    nothing without the mark, so this holds for a pickup's welcome and for one run by
--    hand, and up to the moment before the login is typed: a row that was taken away
--    stops a sign-in that was already asked for or handed out.
-- 4. connection_open asks it as well. A welcome opens its connection first, before it
--    reads the login, and again just before it saves the session, so a welcome for the
--    wrong user stops with nothing read, and one whose row was taken away while it ran
--    keeps no session. connection_signin asks it last: a sign-in the site confirmed is
--    recorded as login_not_this_users, the connection does not become signed in, and
--    the reply says what was recorded. A session that welcome had already kept stays in
--    the connection's profile at Kernel. Nothing loads it (6).
-- 5. app_connect, pickup_claim and app_state ask it too, so that nothing is asked for,
--    handed out or shown that the start would refuse. A real site is shown in the app
--    only to the user the row names.
-- 6. Reading. A dream reads with the session a welcome kept. When the row for a site is
--    written, changed or removed, a signed-in connection to that site of anybody the
--    row does not name is set to needs_sign_in, so no dream reads with it again. Its
--    kept session goes when a founder deletes the connection. job_start asks the
--    question as well, where the profile is handed to a reader: a status written by
--    hand does not get a kept session loaded for a user the row does not name. And a
--    connection keeps its user, its site and its profile for good, so a kept session is
--    never moved to another user by changing its row, and a profile whose connection is
--    gone is never given to a new one.
-- 7. A practice site's login is for every user, so calling a real site a practice site
--    would undo all of this. Only the database owner says which sites are practice
--    sites, and only the owner renames a site: every other role is refused. When a site
--    stops being a practice site, its signed-in connections are cut in the same way.
--
-- What the database knows is the row, not which login a machine holds: the row has to
-- name the person whose login was saved. A practice site is as before, and a row for one
-- changes nothing. A site still has to be approved, with its read addresses and its
-- hosts, before anything is opened.

create table public.site_login_owners (
  site text primary key references public.site_registry (site) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  added_by text not null constraint site_login_owners_added_by check (btrim(added_by) <> ''),
  added_at timestamptz not null default now()
);
comment on table public.site_login_owners is
  'Whose login is saved for a real site: one user for a site. Written by a founder by hand. A welcome on a real site starts for this user only.';
create index site_login_owners_user on public.site_login_owners (user_id);
alter table public.site_login_owners enable row level security;
revoke all on table public.site_login_owners from public, anon, authenticated, service_role;
-- The pipeline reads it (pickup_claim and connection_signin_started run as service_role).
-- Nobody but the database owner writes it.
grant select on table public.site_login_owners to service_role;

create function public.site_login_is_for(p_site text, p_user_id uuid)
returns boolean
language sql stable security invoker set search_path = ''
as $$
  select exists (
    select 1 from public.site_registry s
    where s.site = p_site
      and (s.practice or exists (
        select 1 from public.site_login_owners o
        where o.site = s.site and o.user_id = p_user_id))
  )
$$;

-- ---------------------------------------------------------------------------------------
-- Reading. A connection to the site that belongs to anybody the row does not name is no
-- longer signed in for the pipeline: no dream opens its kept session.

create function public.site_login_cut(p_site text)
returns void
language sql security invoker set search_path = ''
as $$
  update public.account_connections c
  set status = 'needs_sign_in', checked_at = now()
  where c.site = p_site and c.status = 'signed_in'
    and not public.site_login_is_for(c.site, c.user_id)
$$;

create function public.site_login_owners_cut()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op <> 'INSERT' then
    perform public.site_login_cut(old.site);
  end if;
  if tg_op <> 'DELETE' then
    perform public.site_login_cut(new.site);
  end if;
  return null;
end;
$$;

create trigger site_login_owners_cut
  after insert or update or delete on public.site_login_owners
  for each row execute function public.site_login_owners_cut();

-- Which sites are practice sites is said by the database owner only, by hand. So is a
-- site's key: the saved login and the row above go by it, and a practice site's row
-- renamed to a real site's key would hand that site's login to everybody.
create function public.site_registry_practice_guard()
returns trigger
language plpgsql security invoker set search_path = ''
as $$
begin
  if (tg_op = 'INSERT' and new.practice)
     or (tg_op = 'UPDATE' and (new.practice is distinct from old.practice
                               or new.site is distinct from old.site)) then
    -- The caller owns the table, or is a superuser. Every other role is refused, the
    -- pipeline's and any that is added later.
    if not coalesce((
      select r.rolsuper or exists (
        select 1 from pg_catalog.pg_class c
        where c.oid = 'public.site_registry'::pg_catalog.regclass and c.relowner = r.oid)
      from pg_catalog.pg_roles r where r.rolname = current_user), false) then
      raise exception 'only the database owner marks a practice site or renames a site';
    end if;
  end if;
  return new;
end;
$$;

create trigger site_registry_practice_guard
  before insert or update on public.site_registry
  for each row execute function public.site_registry_practice_guard();

create function public.site_registry_practice_cut()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  perform public.site_login_cut(new.site);
  return null;
end;
$$;

create trigger site_registry_practice_cut
  after update of practice on public.site_registry
  for each row when (old.practice and not new.practice)
  execute function public.site_registry_practice_cut();

-- A connection is one user's link to one site, and its profile holds that user's kept
-- session. None of these changes after the row is made, for any role: a row moved to
-- another user would take the kept session with it. Nothing in the pipeline changes them.
-- And a profile that belonged to a connection that is gone is never given to a new one:
-- its kept session may still be at Kernel, whatever the deletion list says was done.
create function public.account_connections_identity_guard()
returns trigger
language plpgsql security invoker set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    if exists (select 1 from public.kept_session_deletions k where k.profile_name = new.profile_name) then
      raise exception 'this profile belonged to a connection that is gone';
    end if;
    return new;
  end if;
  if new.id is distinct from old.id or new.user_id is distinct from old.user_id
     or new.site is distinct from old.site
     or new.profile_name is distinct from old.profile_name then
    raise exception 'a connection keeps its user, its site and its profile';
  end if;
  return new;
end;
$$;

create trigger account_connections_identity_guard
  before insert or update on public.account_connections
  for each row execute function public.account_connections_identity_guard();

-- ---------------------------------------------------------------------------------------
-- The welcome's first call and its last look before it saves a session. As in step L,
-- with the one question added.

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
  -- On a real site the saved login, and the session kept from it, are one person's.
  if not public.site_login_is_for(p_site, p_user_id) then
    raise exception 'the login saved for this site is not this user''s';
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

-- ---------------------------------------------------------------------------------------
-- The app's side. As in step V, with the one question in place of "a practice site".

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
  -- The sign-in a pickup makes uses the login saved for the site. On a practice site any
  -- user may ask for it. On a real site only the person whose login it is. The words are
  -- the same for a site that does not exist, so nothing is told about a site by asking.
  if not public.site_login_is_for(p_site, v_user) then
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
    -- The name the newest signed-in site shows for the user's account. Null: none was read.
    'name', (
      select c.account_name from public.account_connections c
      where c.user_id = v_user and c.status = 'signed_in' and c.account_name is not null
      order by c.created_at desc, c.id
      limit 1),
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
        -- A real site is shown only to the person whose login is saved for it.
        and public.site_login_is_for(s.site, v_user)
    ), '[]'::jsonb),
    'dream', case when v_dream.id is null then null else jsonb_build_object(
      'status', v_dream.status,
      'started_at', v_dream.created_at,
      'finished_at', v_dream.finished_at,
      'sites', cardinality(v_dream.sites),
      'sites_read', (
        select count(distinct j.site) from public.jobs j
        where j.dream_id = v_dream.id and j.role = 'account_reader' and j.state = 'done'),
      -- What the dream's reading jobs kept, as each job counted it. A number only.
      'items_kept', (
        select coalesce(sum(case when jsonb_typeof(j.counts->'items_kept') = 'number'
                                 then (j.counts->>'items_kept')::numeric else 0 end), 0)::integer
        from public.jobs j
        where j.dream_id = v_dream.id and j.role = 'account_reader' and j.state = 'done')
    ) end
  );
end;
$$;

-- ---------------------------------------------------------------------------------------
-- The welcome's side: the start mark, and with it the last look before a login is typed.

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
  -- The login that is about to be typed is the one saved for the site. On a real site it
  -- is one person's own account, and the connection has to be that person's. Asked here
  -- for every welcome, a pickup's and one run by hand.
  if not public.site_login_is_for(v_connection.site, v_connection.user_id) then
    raise exception 'the login saved for this site is not this user''s';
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

-- What a welcome sends after its one pass. As in step L, with the one question added: a
-- sign-in the site confirmed counts only while the login is still this user's.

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
  -- The row was changed while the welcome ran: the connection does not become signed in,
  -- and the outcome says why.
  if p_outcome = 'signed_in'
     and not public.site_login_is_for(v_connection.site, v_connection.user_id) then
    p_outcome := 'login_not_this_users';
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

  -- The outcome goes back as it was recorded, so a welcome does not call a sign-in kept
  -- that was not.
  return jsonb_build_object(
    'connection_id', v_connection.id, 'status', v_connection.status,
    'outcome', v_connection.signin_outcome, 'stopped', v_stopped, 'stored', v_stored
  );
end;
$$;

-- ---------------------------------------------------------------------------------------
-- Where a reader is handed a kept session. As in step L, with the one question added.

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
    -- A kept session on a real site is one person's account, whatever a status says.
    if not public.site_login_is_for(p_site, v_dream.user_id) then
      raise exception 'the login saved for this site is not this user''s';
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

-- ---------------------------------------------------------------------------------------
-- The pickup's side. As in step V, with the one question in place of "a practice site".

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
  -- it by hand. The login has to be one this user may be signed in with (a practice
  -- site's, or the user's own), and the site approved still and not stopped for the user.
  select c.* into v_connection
  from public.account_connections c
  join public.site_registry s on s.site = c.site
  where c.status = 'new' and c.signin_asked_at is not null
    and c.signin_claimed_at is null and c.signin_outcome is null
    and c.signin_started_at is null
    and c.site = any (p_signin_sites)
    and public.site_login_is_for(c.site, c.user_id)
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

-- The six functions that were there before keep the grants they had: create or replace
-- does not change them.
revoke all on function public.site_login_is_for(text, uuid) from public, anon, authenticated;
grant execute on function public.site_login_is_for(text, uuid) to service_role;
-- Run by the triggers only.
revoke all on function public.site_login_cut(text) from public, anon, authenticated, service_role;
revoke all on function public.site_login_owners_cut() from public, anon, authenticated, service_role;
revoke all on function public.site_registry_practice_guard() from public, anon, authenticated, service_role;
revoke all on function public.site_registry_practice_cut() from public, anon, authenticated, service_role;
revoke all on function public.account_connections_identity_guard() from public, anon, authenticated, service_role;

-- Connections that were signed in before this migration get the same cut, once: a real
-- site with nobody named has nobody signed in.
select public.site_login_cut(s.site) from public.site_registry s where not s.practice;
