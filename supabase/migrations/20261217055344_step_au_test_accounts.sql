-- Step AU: test accounts.
--
-- A founder's word of 16 December 2026: the one-dream-a-day rule stays, and a testing
-- setup lets a dream be started and skipped when needed.
--
-- 1. test_users names the accounts a founder marked for testing. The backend's only: no
--    signed-in user reads or writes it. A row is added on a founder's word.
-- 2. app_start_dream: a test account is not held to one start a day. Everything else is
--    as before: one open dream at a time, and a signed-in site is needed.
-- 3. app_state says `testing` for a test account, so the app can offer the skip.
-- 4. app_skip_dream ends the caller's open dream, for a test account only. The running
--    job is closed as abandoned (dream_skipped) and the dream as stopped, as a lost dream
--    is closed by a pickup. What a job stored before the skip stays. A job that is closed
--    stores nothing more: job_finish and the event writes refuse a job that is not running.

create table public.test_users (
  user_id uuid primary key references auth.users (id) on delete cascade,
  added_at timestamptz not null default now()
);
alter table public.test_users enable row level security;
revoke all on public.test_users from public, anon, authenticated;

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
  -- A dream costs model calls and browser time. One start a day for a user. A test
  -- account, one a founder named in test_users, may start one whenever none is open.
  if not exists (select 1 from public.test_users t where t.user_id = v_user) and exists (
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

create or replace function public.app_skip_dream()
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_dream public.dreams%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  if not exists (select 1 from public.test_users t where t.user_id = v_user) then
    raise exception 'not a test account';
  end if;
  for v_dream in
    select d.* from public.dreams d
    where d.user_id = v_user and d.status = 'open'
    for update of d
  loop
    update public.jobs
    set state = 'abandoned', reason_code = 'dream_skipped', finished_at = now()
    where dream_id = v_dream.id and state = 'running';
    update public.dreams set status = 'stopped', finished_at = now() where id = v_dream.id;
  end loop;
  -- With no open dream there is nothing to skip, and the state is the answer.
  return public.app_state();
end;
$$;

revoke all on function public.app_skip_dream() from public, anon;
grant execute on function public.app_skip_dream() to authenticated;
