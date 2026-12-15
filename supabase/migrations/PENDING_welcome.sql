-- Step X: what the app's welcome needs after a dream.
--
-- When a dream has finished the app greets the user and says what was read. Two things
-- were missing for that.
--
-- 1. A name. The app has no sign-up, so it knows none. The welcome (the one sign-in pass)
--    reads the name the site shows for the signed-in account, by code, after the site
--    confirmed the sign-in, and sends it through the dream endpoint's op
--    connection_account_name. It is kept with the connection and goes when the connection
--    goes. The welcome checks that it looks like a name, and so does the function here.
--    It is never a login value: the welcome reads it from the page, not from the login.
-- 2. A count. app_state says how many items the dream's reading jobs kept.
--
-- app_state also gives the name: the one of the user's newest signed-in connection.

alter table public.account_connections
  add column account_name text
  constraint account_connections_account_name_length
    check (account_name is null or char_length(account_name) between 1 and 60);

create or replace function public.connection_account_name(p_connection_id uuid, p_name text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  -- Runs of blanks become one, and the ends are cut.
  v_name text := btrim(regexp_replace(coalesce(p_name, ''), '\s+', ' ', 'g'));
begin
  -- A name has no digit, no at sign and no control character, and is short. The welcome
  -- holds it to letters and a few marks before it sends it.
  if v_name = '' or char_length(v_name) > 60 or v_name ~ '[0-9@[:cntrl:]]' then
    raise exception 'not a name';
  end if;
  -- Only for a connection whose session is kept: a name is read after a confirmed sign-in.
  update public.account_connections
  set account_name = v_name
  where id = p_connection_id and status = 'signed_in';
  if not found then
    raise exception 'connection not found or not signed in';
  end if;
  return jsonb_build_object('connection_id', p_connection_id, 'stored', true);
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

-- app_state keeps the grants it had: create or replace does not change them.
revoke all on function public.connection_account_name(uuid, text) from public, anon, authenticated;
grant execute on function public.connection_account_name(uuid, text) to service_role;
