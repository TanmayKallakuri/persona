-- Step BR: a sign-in code the user types into the app.
--
-- Some sites answer the password with a code sent to the user's phone or mail. The welcome
-- is the one time a login is typed, and it cannot read that code. So while the site waits,
-- the welcome says so, the app shows a box, the user types the code they were sent, and the
-- welcome types it once, by code. No model sees it. Nothing is forwarded from the phone and
-- no message is read: the user gives one code, for one sign-in, by their own hand.
--
-- signin_codes has one row for a connection, and it lives through four moments:
--  1. signin_code_want   the welcome, while its sign-in runs: "this site asked for a code".
--                         Once a sign-in, so a sign-in types one code at most.
--  2. app_signin_code    the user, signed in, for a site of their own: the code. Taken only
--                         while that sign-in runs, within three minutes of the ask, once.
--  3. signin_code_take   the welcome: the code, once. It is wiped from the row as it is
--                         handed out, and never handed out five minutes after the ask.
--  4. signin_code_close  the welcome, when its code step ends however it ends: whatever is
--                         left is wiped.
-- So a code is in the table for the seconds between 2 and 3, and nowhere after.
--
-- A user and a visitor hold no right on the table. The three pipeline functions run for the
-- pipeline's role only (the `dream` function's ops signin_code_want, signin_code_take and
-- signin_code_close). app_signin_code is the tenth function of the app's door: it takes no
-- user id, and it tells its caller only whether the code was taken.

create table public.signin_codes (
  connection_id uuid primary key references public.account_connections (id) on delete cascade,
  wanted_at timestamptz not null default now(),
  code text constraint signin_codes_code check (code ~ '^[0-9]{4,8}$'),
  given_at timestamptz,
  taken_at timestamptz
);
comment on table public.signin_codes is
  'For a connection whose sign-in met a code step: when the welcome asked, and the code the user typed into the app until the welcome takes it. Never a message.';
alter table public.signin_codes enable row level security;
revoke all on table public.signin_codes from public, anon, authenticated, service_role;
grant select, insert, update on table public.signin_codes to service_role;

-- Sent by the welcome only, when the site shows its one field for a code. Refused unless
-- that connection's sign-in is running, and refused a second time in the same sign-in.
create function public.signin_code_want(p_connection_id uuid)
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
  if exists (
    select 1 from public.signin_codes s
    where s.connection_id = p_connection_id and s.wanted_at >= v_connection.signin_started_at
  ) then
    raise exception 'this sign-in has asked for its code already';
  end if;
  insert into public.signin_codes (connection_id) values (p_connection_id)
  on conflict (connection_id) do update
  set wanted_at = now(), code = null, given_at = null, taken_at = null;
  return jsonb_build_object('wanted', true);
end;
$$;

-- Sent by the welcome only, while it waits. The code the user gave for this sign-in, or
-- null. It is wiped as it is handed out, so it is handed out once.
create function public.signin_code_take(p_connection_id uuid)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_code text;
  v_wanted timestamptz;
begin
  if p_connection_id is null then
    raise exception 'connection_id is required';
  end if;
  select s.code, s.wanted_at into v_code, v_wanted
  from public.signin_codes s
  join public.account_connections c on c.id = s.connection_id
  where s.connection_id = p_connection_id
    and s.given_at is not null and s.taken_at is null
    -- Only the sign-in that asked takes the code, and only while it runs.
    and c.signin_outcome is null and s.wanted_at >= c.signin_started_at
  for update of s;
  if not found then
    return jsonb_build_object('code', null);
  end if;
  update public.signin_codes set code = null, taken_at = now()
  where connection_id = p_connection_id;
  if v_wanted <= now() - interval '5 minutes' then
    v_code := null;
  end if;
  return jsonb_build_object('code', v_code);
end;
$$;

-- Sent by the welcome only, when its code step has ended. Nothing of a code is left.
create function public.signin_code_close(p_connection_id uuid)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
begin
  if p_connection_id is null then
    raise exception 'connection_id is required';
  end if;
  update public.signin_codes
  set code = null, taken_at = coalesce(taken_at, now())
  where connection_id = p_connection_id;
  return jsonb_build_object('closed', true);
end;
$$;

-- The app's tenth function. The signed-in user gives the code a site sent them, for a site
-- of their own whose sign-in is waiting for it. Spaces and hyphens are dropped, so a code
-- written "123 456" is taken. Anything that is not four to eight digits, a site that is not
-- waiting, a second code and a late code all get the same answer: not taken.
create function public.app_signin_code(p_site text, p_code text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_code text := regexp_replace(coalesce(p_code, ''), '[\s-]', '', 'g');
  v_taken integer;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  if v_code !~ '^[0-9]{4,8}$' then
    return jsonb_build_object('taken', false);
  end if;
  update public.signin_codes s
  set code = v_code, given_at = now()
  from public.account_connections c
  where c.id = s.connection_id and c.user_id = v_user and c.site = p_site
    and c.status = 'new' and c.signin_outcome is null
    and c.signin_started_at > now() - interval '15 minutes'
    and s.wanted_at >= c.signin_started_at
    and s.wanted_at > now() - interval '3 minutes'
    and s.given_at is null and s.taken_at is null;
  get diagnostics v_taken = row_count;
  return jsonb_build_object('taken', v_taken = 1);
end;
$$;

revoke all on function public.signin_code_want(uuid) from public, anon, authenticated;
revoke all on function public.signin_code_take(uuid) from public, anon, authenticated;
revoke all on function public.signin_code_close(uuid) from public, anon, authenticated;
grant execute on function public.signin_code_want(uuid) to service_role;
grant execute on function public.signin_code_take(uuid) to service_role;
grant execute on function public.signin_code_close(uuid) to service_role;
revoke all on function public.app_signin_code(text, text) from public, anon;
grant execute on function public.app_signin_code(text, text) to authenticated;

-- app_state as it was (step BJ), with one more thing told about a site: code_wanted.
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
