-- Step BS: the person signs in to a site themselves.
--
-- A real site answers a password with a step of its own: a code, a choice of where to send
-- it, six boxes, a puzzle. Each site's is different, and code that types a login cannot
-- know them all. So for a real site the welcome types nothing. It opens the site's own
-- sign-in page in its browser, asks Kernel for an address at which that browser can be
-- seen and used for a few minutes, and hands the address to the backend. The app shows a
-- button, the person signs in on the site's own page, and when they come back the app says
-- so. The welcome then opens the site's check address, and keeps the session if the site
-- shows them signed in. Persona holds no password for such a site.
--
-- signin_views has one row for a connection:
--  1. signin_view_put    the welcome, while its sign-in runs: the address. Once a sign-in.
--  2. app_signin_view    the person, signed in to Persona, for a site of their own: the
--                         address, while the page waits for them (eight minutes at most).
--  3. app_signin_done    the person, back from the page: "I am done".
--  4. signin_view_done   the welcome, while it waits: whether the person is done.
--  5. signin_view_close  the welcome, when the wait ends however it ends: the address is
--                         wiped.
-- The address lets its holder use that one browser until Kernel ends it. It is handed only
-- to the person whose connection it is, and it is in the table only while the page waits.
--
-- A user and a visitor hold no right on the table. The three pipeline functions run for the
-- pipeline's role only (ops of the same names in the `dream` function). app_signin_view and
-- app_signin_done are the eleventh and twelfth functions of the app's door: neither takes
-- a user id.
--
-- A sign-in the person was to do and that did not end signed in may be asked for again
-- from the app (app_site_status, app_connect): Persona typed nothing in it.

create table public.signin_views (
  connection_id uuid primary key references public.account_connections (id) on delete cascade,
  url text constraint signin_views_url check (url ~ '^https://[^[:space:]]+$' and length(url) <= 2000),
  put_at timestamptz not null default now(),
  done_at timestamptz
);
comment on table public.signin_views is
  'For a connection whose person signs in themselves: the address at which the welcome''s browser can be used, while the site''s page waits for them, and when they said they were done.';
alter table public.signin_views enable row level security;
revoke all on table public.signin_views from public, anon, authenticated, service_role;
grant select, insert, update on table public.signin_views to service_role;

-- Sent by the welcome only, with the site's sign-in page open. Refused unless that
-- connection's sign-in is running, and refused a second time in the same sign-in.
create function public.signin_view_put(p_connection_id uuid, p_url text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_connection public.account_connections%rowtype;
begin
  select * into v_connection from public.account_connections c
  where c.id = p_connection_id for update;
  if not found then
    raise exception 'connection not found';
  end if;
  if v_connection.signin_started_at is null or v_connection.signin_outcome is not null
     or v_connection.signin_started_at <= now() - interval '15 minutes' then
    raise exception 'no sign-in is running for this connection';
  end if;
  if p_url is null or p_url !~ '^https://[^[:space:]]+$' or length(p_url) > 2000 then
    raise exception 'the address has to be an https address';
  end if;
  if exists (
    select 1 from public.signin_views w
    where w.connection_id = p_connection_id and w.put_at >= v_connection.signin_started_at
  ) then
    raise exception 'this sign-in has shown its page already';
  end if;
  insert into public.signin_views (connection_id, url) values (p_connection_id, p_url)
  on conflict (connection_id) do update
  set url = excluded.url, put_at = now(), done_at = null;
  return jsonb_build_object('put', true);
end;
$$;

-- Sent by the welcome only, while it waits: whether the person said they were done.
create function public.signin_view_done(p_connection_id uuid)
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select jsonb_build_object('done', exists (
    select 1 from public.signin_views w
    join public.account_connections c on c.id = w.connection_id
    where w.connection_id = p_connection_id and w.done_at is not null
      -- Only the sign-in that showed the page, and only while it runs.
      and c.signin_outcome is null and w.put_at >= c.signin_started_at))
$$;

-- Sent by the welcome only, when its wait has ended. The address is wiped.
create function public.signin_view_close(p_connection_id uuid)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
begin
  if p_connection_id is null then
    raise exception 'connection_id is required';
  end if;
  update public.signin_views set url = null where connection_id = p_connection_id;
  return jsonb_build_object('closed', true);
end;
$$;

-- The app's eleventh function. The address of the page that waits for the signed-in user,
-- for a site of their own, or null when none waits.
create function public.app_signin_view(p_site text)
returns jsonb
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_url text;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  select w.url into v_url
  from public.signin_views w
  join public.account_connections c on c.id = w.connection_id
  where c.user_id = v_user and c.site = p_site
    and c.status = 'new' and c.signin_outcome is null
    and c.signin_started_at > now() - interval '15 minutes'
    and w.put_at >= c.signin_started_at
    and w.put_at > now() - interval '8 minutes'
    and w.url is not null and w.done_at is null;
  return jsonb_build_object('url', v_url);
end;
$$;

-- The app's twelfth function. The signed-in user is back from the page: the welcome now
-- looks whether the site shows them signed in. Said once.
create function public.app_signin_done(p_site text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_done integer;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  update public.signin_views w
  set done_at = now()
  from public.account_connections c
  where c.id = w.connection_id and c.user_id = v_user and c.site = p_site
    and c.status = 'new' and c.signin_outcome is null
    and c.signin_started_at > now() - interval '15 minutes'
    and w.put_at >= c.signin_started_at
    and w.url is not null and w.done_at is null;
  get diagnostics v_done = row_count;
  return jsonb_build_object('done', v_done = 1);
end;
$$;

revoke all on function public.signin_view_put(uuid, text) from public, anon, authenticated;
revoke all on function public.signin_view_done(uuid) from public, anon, authenticated;
revoke all on function public.signin_view_close(uuid) from public, anon, authenticated;
grant execute on function public.signin_view_put(uuid, text) to service_role;
grant execute on function public.signin_view_done(uuid) to service_role;
grant execute on function public.signin_view_close(uuid) to service_role;
revoke all on function public.app_signin_view(text) from public, anon;
revoke all on function public.app_signin_done(text) from public, anon;
grant execute on function public.app_signin_view(text) to authenticated;
grant execute on function public.app_signin_done(text) to authenticated;

-- app_site_status as it was (the pickup's step), with the sign-ins a person may ask for
-- again.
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
    -- The person was to sign in themselves and did not finish, or the site did not show
    -- them signed in, or its page could not be shown: Persona typed nothing, and the
    -- person may ask again.
    when p_outcome in ('user_signin_not_finished', 'user_signin_not_confirmed', 'user_signin_error', 'signin_view_failed')
      then 'signin_retry'
    -- A sign-in started and no session was kept.
    when p_outcome is not null then 'signin_failed'
    -- Nobody asked for a sign-in and no welcome is at work: Connect is the next step.
    when p_asked_at is null and p_started_at is null then 'not_connected'
    -- Asked for or started: a welcome signs in.
    else 'new'
  end
$$;

-- app_connect as it was (step AS), asking again for those.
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
  -- is left as it is: a second tap never asks for a second pass. Two exceptions, and in
  -- both Persona typed nothing: a sign-in that was closed as process_ended with no welcome
  -- ever started, and one the person was to do themselves that did not end signed in
  -- (step BS). Those are asked for again.
  update public.account_connections
  set signin_asked_at = now(), signin_claimed_at = null, signin_claim = null, signin_outcome = null,
      signin_started_at = null
  where id = (v_opened->>'connection_id')::uuid and status = 'new'
    and ((signin_started_at is null
          and ((signin_asked_at is null and signin_outcome is null) or signin_outcome = 'process_ended'))
      or signin_outcome in ('user_signin_not_finished', 'user_signin_not_confirmed', 'user_signin_error', 'signin_view_failed'));
  -- A connection whose kept session was found signed out waits for the user (rule 15).
  -- This is the user asking: the connection goes back to new and one new pass is asked
  -- for. Nothing but this tap does it, and a second tap finds it new and asks nothing more.
  update public.account_connections
  set status = 'new', signin_asked_at = now(), signin_claimed_at = null, signin_claim = null,
      signin_started_at = null, signin_outcome = null, checked_at = now()
  where id = (v_opened->>'connection_id')::uuid and status = 'needs_sign_in';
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

-- app_state as it was (step BR), with one more thing told about a site: view_wanted.
create or replace function public.app_state()
returns jsonb
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_dream public.dreams%rowtype;
  v_google public.google_connections%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  select * into v_dream from public.dreams d
  where d.user_id = v_user order by d.created_at desc limit 1;
  select * into v_google from public.google_connections g where g.user_id = v_user;

  return jsonb_build_object(
    -- True for a test account only. The app then offers to skip a dream.
    'testing', exists (select 1 from public.test_users t where t.user_id = v_user),
    -- The name the newest signed-in site shows for the user's account, or else the one
    -- Google gave. Null: none is known.
    'name', coalesce((
      select c.account_name from public.account_connections c
      where c.user_id = v_user and c.status = 'signed_in' and c.account_name is not null
      order by c.created_at desc, c.id
      limit 1), v_google.name),
    -- The Google account, by its address. Never a token.
    'google', case when v_google.user_id is null then jsonb_build_object('status', 'not_connected')
                   else jsonb_build_object('status', v_google.status, 'email', v_google.email) end,
    -- The bank connected through Plaid, by the name Plaid gives it. Never a token.
    'bank', coalesce((
      select jsonb_build_object('status', 'connected', 'name', i.institution)
      from public.plaid_items i where i.user_id = v_user
      order by i.connected_at desc, i.item_id limit 1), jsonb_build_object('status', 'not_connected')),
    'sites', coalesce((
      select jsonb_agg(jsonb_build_object(
        'site', s.site,
        'status', public.app_site_status(
          c.status, c.signin_asked_at, c.signin_started_at, c.signin_outcome),
        'paused', exists (
          select 1 from public.site_stops st
          where st.user_id = v_user and st.site = s.site and st.cleared_at is null),
        -- The site asked for a code in the sign-in that is running now, and the user has
        -- not given one yet. The app then shows a box for it.
        'code_wanted', exists (
          select 1 from public.signin_codes k
          where k.connection_id = c.id and k.given_at is null and k.taken_at is null
            and k.wanted_at > now() - interval '3 minutes'
            and k.wanted_at >= c.signin_started_at
            and c.status = 'new' and c.signin_outcome is null
            and c.signin_started_at > now() - interval '15 minutes'),
        -- The site's own sign-in page is open in the welcome's browser and waits for the
        -- person. The app then offers to open it.
        'view_wanted', exists (
          select 1 from public.signin_views w
          where w.connection_id = c.id and w.url is not null and w.done_at is null
            and w.put_at > now() - interval '8 minutes'
            and w.put_at >= c.signin_started_at
            and c.status = 'new' and c.signin_outcome is null
            and c.signin_started_at > now() - interval '15 minutes')
      ) order by s.site)
      from public.site_registry s
      left join public.account_connections c on c.site = s.site and c.user_id = v_user
      where s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
        and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
        -- A real site is shown only to the person whose login is saved for it.
        and public.site_login_is_for(s.site, v_user)
    ), '[]'::jsonb),
    'dream', case when v_dream.id is null then null else jsonb_build_object(
      -- A dream whose sites are done is still open to the person while its reads run.
      'status', case when public.dream_is_working(v_dream.id) then 'open' else v_dream.status end,
      'started_at', v_dream.created_at,
      'finished_at', public.dream_ended_at(v_dream.id),
      -- The reads that follow the sites, in the order they run, each with its state.
      'reads', public.dream_reads_of(v_dream.id),
      -- What this dream brought in, as numbers. Null: that read did not happen.
      'kept', public.dream_kept(v_dream.id),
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
