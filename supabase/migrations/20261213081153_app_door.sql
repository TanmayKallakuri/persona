-- Step N: the app's door.
--
-- The phone signs the user in with Supabase Auth and calls the backend as that user. It
-- never holds the shared token the pipeline uses. A signed-in user reaches four functions
-- and nothing else:
--
--   app_state()              which sites can be connected, each connection's status, and
--                            whether a dream is running. Statuses and counts only.
--   app_connect(site)        make the user's connection to a site.
--   app_start_dream()        open a dream over the user's signed-in sites.
--   app_delete_everything()  delete the user's rows and the user's account.
--
-- Each one acts for auth.uid() and takes no user id from the caller.
--
-- 1. The read policies that let a signed-in user select their own rows are dropped, and so
--    is every table privilege of the signed-in role. Nobody is shown the persona, and the
--    trace, the danger rows and the site records are the pipeline's own.
-- 2. kept_session_deletions lists the Kernel profiles to delete. A connection's profile
--    name is queued by a trigger whenever the connection's row is deleted, whichever way
--    the row goes. The runner deletes the profiles at Kernel: the database cannot.
-- 3. An entry is not marked done in its first hour. A welcome that was already running
--    when the user deleted everything could still write its profile after the first
--    delete at Kernel, so the runner deletes once more after the hour.
-- 4. site_stops and persona_published get the foreign key to auth.users the other tables
--    have. Deleting the account is then the whole delete: every row of the user goes with
--    it, one written while the delete runs too.

drop policy "read own danger ledger" on public.danger_ledger;
drop policy "read own dreams" on public.dreams;
drop policy "read own events" on public.events;
drop policy "read own jobs" on public.jobs;
drop policy "read site registry" on public.site_registry;
drop policy "read own trace steps" on public.trace_steps;
drop policy "read own traits" on public.traits;
revoke all on table
  public.danger_ledger, public.dreams, public.events, public.jobs, public.site_registry,
  public.trace_steps, public.traits
from authenticated, anon;

create table public.kept_session_deletions (
  id bigint generated always as identity primary key,
  profile_name text not null unique
    constraint kept_session_deletions_profile_name check (profile_name ~ '^persona-[0-9a-f]{32}$'),
  requested_at timestamptz not null default now(),
  done_at timestamptz
);
comment on table public.kept_session_deletions is
  'Kernel profiles to delete because their owner deleted everything. No user id is kept.';
alter table public.kept_session_deletions enable row level security;
revoke all on table public.kept_session_deletions from public, anon, authenticated, service_role;
-- Rows are added only by the trigger below. The runner reads them and sets done_at: it
-- cannot change a name or a time, so it cannot be made to delete a profile that is in use.
grant select on table public.kept_session_deletions to service_role;
grant update (done_at) on table public.kept_session_deletions to service_role;

create or replace function public.account_connections_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  insert into public.kept_session_deletions (profile_name) values (old.profile_name)
  on conflict (profile_name) do update set requested_at = now(), done_at = null;
  return old;
end;
$$;
revoke all on function public.account_connections_forget() from public, anon, authenticated, service_role;
create trigger account_connections_forget
  before delete on public.account_connections
  for each row execute function public.account_connections_forget();

alter table public.site_stops
  add constraint site_stops_user_id_fkey
  foreign key (user_id) references auth.users (id) on delete cascade;
alter table public.persona_published
  add constraint persona_published_user_id_fkey
  foreign key (user_id) references auth.users (id) on delete cascade;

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
        'status', coalesce(c.status, 'not_connected'),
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

create or replace function public.app_connect(p_site text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_opened jsonb;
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
  -- The profile name and the host list stay with the pipeline.
  return jsonb_build_object('site', v_opened->>'site', 'status', v_opened->>'status');
end;
$$;

create or replace function public.app_start_dream()
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_sites text[];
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
    gen_random_uuid(), v_user, v_sites[1:20], least(50, 2 * least(20, cardinality(v_sites)))
  );
  return public.app_state();
end;
$$;

create or replace function public.app_delete_everything()
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;

  -- A job that is finishing holds its job row and then writes rows for the user. A
  -- welcome that is being recorded does the same with its connection row. These two
  -- deletes wait for them here, before the account's row is locked, so neither side is
  -- stopped as a deadlock.
  delete from public.dreams where user_id = v_user;  -- its jobs go with it
  delete from public.account_connections where user_id = v_user;
  -- Every table that holds a user's rows has a cascading foreign key to the account, so
  -- the rows go with it, whenever they were written. The trigger on account_connections
  -- queues each kept session's profile name as its row goes.
  delete from auth.users where id = v_user;

  return jsonb_build_object('deleted', true);
end;
$$;

-- Read 100 at a time, oldest first. p_after is the last id of the read before, so an
-- entry that stays queued does not hide the ones behind it.
create or replace function public.kept_sessions_pending(p_after bigint default 0)
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select jsonb_build_object('pending', coalesce((
    select jsonb_agg(jsonb_build_object('id', k.id, 'profile_name', k.profile_name) order by k.id)
    from (select id, profile_name from public.kept_session_deletions
          where done_at is null and id > coalesce(p_after, 0) order by id limit 100) k
  ), '[]'::jsonb));
$$;

create or replace function public.kept_session_done(p_id bigint)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
begin
  -- Not in the entry's first hour: see point 3 at the top.
  update public.kept_session_deletions set done_at = now()
  where id = p_id and done_at is null and requested_at <= now() - interval '1 hour';
  return jsonb_build_object('done', found);
end;
$$;

revoke all on function public.app_state() from public, anon;
revoke all on function public.app_connect(text) from public, anon;
revoke all on function public.app_start_dream() from public, anon;
revoke all on function public.app_delete_everything() from public, anon;
grant execute on function public.app_state() to authenticated;
grant execute on function public.app_connect(text) to authenticated;
grant execute on function public.app_start_dream() to authenticated;
grant execute on function public.app_delete_everything() to authenticated;

revoke all on function public.kept_sessions_pending(bigint) from public, anon, authenticated;
revoke all on function public.kept_session_done(bigint) from public, anon, authenticated;
grant execute on function public.kept_sessions_pending(bigint) to service_role;
grant execute on function public.kept_session_done(bigint) to service_role;
