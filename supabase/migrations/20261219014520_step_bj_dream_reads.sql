-- Step BJ: a dream says what it read, and a skip stops it.
--
-- A founder's word of 18 December 2026 ("fix this"), on three things that looked done and
-- were not:
--   1. Home said "0 of 1 site read" while the calendar, the mail and the bank were read.
--      A dream was "finished" the moment its sites were done, and the reads that follow
--      (step AJ) ran after it with nothing in the database to show for them.
--   2. A skip that landed after the pickup had taken a dream stopped nothing: the reads
--      ran all the same.
--   3. The chat could not say how far a dream was.
--
-- dream_reads holds one row for each read of a dream: calendar, mail, bank, traits. The
-- rows are made when the pickup is handed the dream. The pickup marks each read's start
-- and end, and while one runs it asks whether it is still wanted. To the app and to the
-- chat a dream is open until its reads have ended. A skip marks the reads skipped: one
-- that waits is never started, and the one that runs is stopped by the pickup.
--
-- No words of anything read are stored here: names of reads, states and times.

alter table public.dreams add column skipped_at timestamptz;
comment on column public.dreams.skipped_at is
  'When the person ended the dream themselves (app_skip_dream). Null: they did not.';

create table public.dream_reads (
  dream_id uuid not null references public.dreams (id) on delete cascade,
  name text not null constraint dream_reads_name check (name in ('calendar', 'mail', 'bank', 'traits')),
  state text not null default 'waiting'
    constraint dream_reads_state check (state in ('waiting', 'running', 'done', 'failed', 'skipped')),
  started_at timestamptz,
  finished_at timestamptz,
  primary key (dream_id, name)
);
comment on table public.dream_reads is
  'The reads that follow a dream''s sites, one row each: its state and when it started and ended.';
alter table public.dream_reads enable row level security;
revoke all on table public.dream_reads from public, anon, authenticated;
grant select, insert, update, delete on public.dream_reads to service_role;

-- ---------------------------------------------------------------------------------------
-- What the app and the chat are told. Helpers, run only inside app_state, app_skip_dream
-- and chat_context.

-- Whether a dream is still at work: its sites are being read, or its reads have not ended
-- (also when the sites ended early on their own). A dream the person skipped is not, and
-- neither is one whose pickup is long gone.
create or replace function public.dream_is_working(p_dream_id uuid)
returns boolean
language sql stable security definer set search_path = ''
as $$
  select coalesce((
    select d.status = 'open' or (
      d.skipped_at is null
      and d.runner_claimed_at > now() - interval '4 hours'
      and exists (
        select 1 from public.dream_reads r
        where r.dream_id = d.id and r.state in ('waiting', 'running')))
    from public.dreams d where d.id = p_dream_id), false);
$$;

-- The reads of a dream in the order they run, each with its state. None: the pickup has
-- not taken the dream, or it was run before this step.
create or replace function public.dream_reads_of(p_dream_id uuid)
returns jsonb
language sql stable security definer set search_path = ''
as $$
  select coalesce(jsonb_agg(jsonb_build_object('name', r.name, 'state', r.state)
    order by array_position(array['calendar', 'mail', 'bank', 'traits'], r.name)), '[]'::jsonb)
  from public.dream_reads r where r.dream_id = p_dream_id;
$$;

-- When a dream ended for the person: the later of its sites and its last read. Null
-- while it is at work.
create or replace function public.dream_ended_at(p_dream_id uuid)
returns timestamptz
language sql stable security definer set search_path = ''
as $$
  select case when public.dream_is_working(d.id) then null
    else greatest(d.finished_at, (
      select max(r.finished_at) from public.dream_reads r where r.dream_id = d.id)) end
  from public.dreams d where d.id = p_dream_id;
$$;

-- What a dream brought in, as numbers: what was stored for its user from its start on.
-- The next dream's start ends the count, so an older dream keeps its own numbers. Null
-- for the calendar or the traits: not read, or not made, in this dream.
create or replace function public.dream_kept(p_dream_id uuid)
returns jsonb
language sql stable security definer set search_path = ''
as $$
  with d as (
    select x.id, x.user_id, x.created_at as began, coalesce((
      select min(n.created_at) from public.dreams n
      where n.user_id = x.user_id and n.created_at > x.created_at), 'infinity') as until
    from public.dreams x where x.id = p_dream_id)
  select jsonb_build_object(
    'calendar_events', (
      select r.events from public.google_calendar_reads r
      where r.user_id = d.user_id and r.read_at >= d.began and r.read_at < d.until),
    'mail_purchases', (
      select count(*) from public.events e
      where e.user_id = d.user_id and e.site = 'gmail'
        and e.captured_at >= d.began and e.captured_at < d.until),
    'bank_purchases', (
      select count(*) from public.events e
      where e.user_id = d.user_id and e.site in ('plaid', 'plaid_sandbox')
        and e.captured_at >= d.began and e.captured_at < d.until),
    'site_items', (
      select count(*) from public.events e
      where e.user_id = d.user_id and e.site not in ('gmail', 'plaid', 'plaid_sandbox', 'chat')
        and e.captured_at >= d.began and e.captured_at < d.until),
    'traits', (
      select nullif(count(*), 0) from public.traits t
      where t.user_id = d.user_id and t.computed_at >= d.began and t.computed_at < d.until))
  from d;
$$;

revoke all on function public.dream_is_working(uuid) from public, anon, authenticated;
revoke all on function public.dream_reads_of(uuid) from public, anon, authenticated;
revoke all on function public.dream_ended_at(uuid) from public, anon, authenticated;
revoke all on function public.dream_kept(uuid) from public, anon, authenticated;
grant execute on function public.dream_is_working(uuid) to service_role;
grant execute on function public.dream_reads_of(uuid) to service_role;
grant execute on function public.dream_ended_at(uuid) to service_role;
grant execute on function public.dream_kept(uuid) to service_role;

-- ---------------------------------------------------------------------------------------
-- The pickup's side, through the `dream` endpoint.

-- Mark that a read is about to run. start is false when it must not: the person skipped
-- the dream, or the read already ended. Asking twice for a read that runs says yes twice,
-- so a reply that was lost can be asked for again.
create or replace function public.dream_read_start(p_dream_id uuid, p_name text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_read public.dream_reads%rowtype;
  v_skipped boolean;
begin
  select r.* into v_read from public.dream_reads r
  where r.dream_id = p_dream_id and r.name = p_name
  for update of r;
  if not found then
    raise exception 'no such read of this dream';
  end if;
  select d.skipped_at is not null into v_skipped from public.dreams d where d.id = p_dream_id;
  if v_read.state = 'waiting' and v_skipped then
    update public.dream_reads set state = 'skipped', finished_at = now()
    where dream_id = p_dream_id and name = p_name;
    return jsonb_build_object('start', false);
  end if;
  if v_read.state = 'waiting' then
    update public.dream_reads set state = 'running', started_at = now()
    where dream_id = p_dream_id and name = p_name;
    return jsonb_build_object('start', true);
  end if;
  return jsonb_build_object('start', v_read.state = 'running');
end;
$$;

-- Whether a read that runs is still wanted. False once the person skipped the dream.
create or replace function public.dream_read_wanted(p_dream_id uuid, p_name text)
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select jsonb_build_object('wanted', exists (
    select 1 from public.dream_reads r
    where r.dream_id = p_dream_id and r.name = p_name and r.state = 'running'));
$$;

-- Mark how a read ended. A read the person skipped stays skipped. Marking twice changes
-- nothing.
create or replace function public.dream_read_end(p_dream_id uuid, p_name text, p_ok boolean)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_state text;
begin
  if p_ok is null then
    raise exception 'ok must be true or false';
  end if;
  update public.dream_reads
  set state = case when p_ok then 'done' else 'failed' end, finished_at = now()
  where dream_id = p_dream_id and name = p_name and state = 'running';
  select r.state into v_state from public.dream_reads r
  where r.dream_id = p_dream_id and r.name = p_name;
  if v_state is null then
    raise exception 'no such read of this dream';
  end if;
  return jsonb_build_object('state', v_state);
end;
$$;

revoke all on function public.dream_read_start(uuid, text) from public, anon, authenticated;
revoke all on function public.dream_read_wanted(uuid, text) from public, anon, authenticated;
revoke all on function public.dream_read_end(uuid, text, boolean) from public, anon, authenticated;
grant execute on function public.dream_read_start(uuid, text) to service_role;
grant execute on function public.dream_read_wanted(uuid, text) to service_role;
grant execute on function public.dream_read_end(uuid, text, boolean) to service_role;

-- pickup_claim as in step Y, with two additions: a dream that is handed out gets its
-- reads, and a read whose pickup is gone is closed.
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

  -- Lost reads: the host gives one start four hours, so a read that waits or runs four
  -- hours after its dream was handed out has no pickup left to run it.
  update public.dream_reads r
  set state = 'failed', finished_at = now()
  from public.dreams d
  where d.id = r.dream_id and r.state in ('waiting', 'running')
    and d.runner_claimed_at < now() - interval '4 hours';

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
    -- The reads that follow a dream wait from here, so the app can show them.
    insert into public.dream_reads (dream_id, name)
    select v_dream.id, n from unnest(array['calendar', 'mail', 'bank', 'traits']) as n
    on conflict do nothing;
    return jsonb_build_object('work', jsonb_build_object(
      'kind', 'dream', 'dream_id', v_dream.id, 'user_id', v_dream.user_id));
  end if;

  return jsonb_build_object('work', null);
end;
$$;

-- app_skip_dream as in step AU. It now ends a dream whose reads still run, and its reads.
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
    where d.user_id = v_user and public.dream_is_working(d.id)
    for update of d
  loop
    update public.jobs
    set state = 'abandoned', reason_code = 'dream_skipped', finished_at = now()
    where dream_id = v_dream.id and state = 'running';
    -- A read that waits is never started, and the pickup stops the one that runs when it
    -- next looks (dream_read_wanted).
    update public.dream_reads
    set state = 'skipped', finished_at = now()
    where dream_id = v_dream.id and state in ('waiting', 'running');
    update public.dreams
    set status = case when status = 'open' then 'stopped' else status end,
        finished_at = case when status = 'open' then now() else finished_at end,
        skipped_at = now()
    where id = v_dream.id;
  end loop;
  -- With no open dream there is nothing to skip, and the state is the answer.
  return public.app_state();
end;
$$;

-- app_state as in step AU, with what a dream read.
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

-- chat_context as in step BI, with the same.
create or replace function public.chat_context(p_user_id uuid)
returns jsonb
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_dream public.dreams%rowtype;
  c_traits constant integer := 60;
begin
  select * into v_dream from public.dreams d
  where d.user_id = p_user_id order by d.created_at desc limit 1;

  return jsonb_build_object(
    'now', now(),
    'dream', case when v_dream.id is null then null else jsonb_build_object(
      -- open: still running. finished: done. stopped: ended early.
      'status', case when public.dream_is_working(v_dream.id) then 'open' else v_dream.status end,
      'started_at', v_dream.created_at,
      'finished_at', public.dream_ended_at(v_dream.id),
      -- True: the person ended it themselves.
      'skipped', v_dream.skipped_at is not null,
      -- The reads that follow the sites, in the order they run: waiting, running, done,
      -- failed or skipped.
      'reads', public.dream_reads_of(v_dream.id),
      -- False: the dream waits for the pipeline to pick it up.
      'picked_up', v_dream.runner_claimed_at is not null,
      'sites', cardinality(v_dream.sites),
      'sites_read', (
        select count(distinct j.site) from public.jobs j
        where j.dream_id = v_dream.id and j.role = 'account_reader' and j.state = 'done'),
      -- What this dream brought in, as numbers. Null: that read did not happen.
      'kept', public.dream_kept(v_dream.id)
    ) end,
    'connected', jsonb_build_object(
      'google', exists (
        select 1 from public.google_connections g
        where g.user_id = p_user_id and g.status = 'connected'),
      'bank', exists (select 1 from public.plaid_items i where i.user_id = p_user_id),
      'sites', (
        select count(*) from public.account_connections c
        where c.user_id = p_user_id and c.status = 'signed_in')
    ),
    -- Everything held on the person, as numbers.
    'held', jsonb_build_object(
      'calendar_events', (
        select count(*) from public.google_calendar_events g where g.user_id = p_user_id),
      'mail_purchases', (
        select count(*) from public.events e where e.user_id = p_user_id and e.site = 'gmail'),
      'bank_purchases', (
        select count(*) from public.events e
        where e.user_id = p_user_id and e.site in ('plaid', 'plaid_sandbox')),
      'site_items', (
        select count(*) from public.events e
        where e.user_id = p_user_id and e.site not in ('gmail', 'plaid', 'plaid_sandbox', 'chat')),
      'things_said_in_chat', (
        select count(*) from public.events e where e.user_id = p_user_id and e.site = 'chat'),
      'traits', (select count(*) from public.traits t where t.user_id = p_user_id)
    ),
    -- The traits, the surest first. A name is kind:label. A value holds counts and months.
    'traits', coalesce((
      select jsonb_agg(jsonb_build_object(
        'kind', s.kind, 'name', s.name, 'confidence', s.confidence, 'value', s.value)
        order by s.confidence desc, s.name)
      from (
        select t.kind, t.name, t.confidence, t.value from public.traits t
        where t.user_id = p_user_id
        order by t.confidence desc, t.name
        limit c_traits
      ) s), '[]'::jsonb)
  );
end;
$$;
