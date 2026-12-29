-- Step CI: every site in a person's password file works from the import alone.
--
-- Phoenix's words of 29 December 2026: no app is added by hand. The person's password file
-- is what brings the sites, and the sign-in follows from it. So nobody writes a row, a list
-- or an approval for a site here any more.
--
-- 1. A site is its own domain (hulu.com). Its row in site_registry is made by the first
--    person who hands over a login for it (app_signin_login). own_login marks such a row.
--    Its hosts are the domain and what is under it. Google's and GitHub's are refused:
--    those accounts are connected on their own pages (rules 18 and 22).
-- 2. What a dream reads there is not in that row. The welcome finds the pages of the
--    person's own history after a sign-in the site confirmed, and they are kept with that
--    person's connection (connection_pages_put). job_start hands out those and no others.
-- 3. Accounts in the app are anonymous, so own logins are only for a person who connected
--    Google (own_logins_are_for). A dream needs that anyway.
-- 4. The app hands over one login for one site (app_signin_login, its thirteenth function,
--    or its fifteenth with GitHub's two). It is kept in the Vault until the welcome takes it
--    for that person's own sign-in (signin_login_take), once: it is wiped as it is handed
--    out. One that was not taken goes when the sign-in ends or after six hours: sign-ins run
--    one after another, and a file can hold twenty. signin_logins holds only where it is. No
--    error here holds a value of a login.
-- 5. A dream reads twenty sites at most: those not read for the longest time come first. It
--    takes the sites that are signed in when it is picked up, not when it was asked for, so
--    a person can import their file and start dreaming at once: sign-ins go first.
-- 6. The rows of Best Buy, Target and Prime Video, approved by hand for one person each,
--    are closed. Nothing was ever kept from them. They come back as bestbuy.com and so on.
--
-- Functions that are already there are amended in place and not written out again, because
-- other steps of these days change some of them too: this one keeps whatever it finds. It
-- stops, and changes nothing, when a line is not there exactly once.
--
-- ORDER: this first, then the edge functions, then the pipeline, then the app. Until the app
-- hands over a login there is no such site, and everything is as it was.

alter table public.site_registry
  add column own_login boolean not null default false,
  -- A practice site's login is a test account that a machine holds, for every user.
  add constraint site_registry_own_login check (
    not own_login or (not practice and length(site) <= 60
      and site ~ '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$'));
comment on column public.site_registry.own_login is
  'True: people sign in to this site with a login of their own, and no machine holds one. The key is the site''s domain. Written by app_signin_login.';

alter table public.account_connections
  add column read_pages jsonb not null default '[]'::jsonb
    constraint account_connections_read_pages check (jsonb_typeof(read_pages) = 'array'),
  add column read_hosts jsonb not null default '[]'::jsonb
    constraint account_connections_read_hosts check (jsonb_typeof(read_hosts) = 'array');
comment on column public.account_connections.read_pages is
  'On a site with own_login: the pages of this person''s history the welcome found, each {address, kind}. A dream reads these and no others.';
comment on column public.account_connections.read_hosts is
  'On a site with own_login: the hosts a dream''s browser may reach for those pages.';

-- A site key can be a domain now.
alter table public.site_stops
  drop constraint site_stops_site,
  add constraint site_stops_site check (site ~ '^[a-z0-9.-]{1,60}$');

create function public.own_logins_are_for(p_user_id uuid)
returns boolean
language sql stable security invoker set search_path = ''
as $$
  select exists (select 1 from public.google_connections g where g.user_id = p_user_id)
$$;

create or replace function public.site_login_is_for(p_site text, p_user_id uuid)
returns boolean
language sql stable security invoker set search_path = ''
as $$
  select exists (
    select 1 from public.site_registry s
    where s.site = p_site
      and (s.practice
        or (s.own_login and public.own_logins_are_for(p_user_id))
        or exists (
          select 1 from public.site_login_owners o
          where o.site = s.site and o.user_id = p_user_id))
  )
$$;

update public.site_registry
set approved_at = null, hosts_approved_at = null, updated_at = now()
where site in ('bestbuy', 'target', 'primevideo') and not practice;

-- ---------------------------------------------------------------------------------------
-- A login on its way from the app to one sign-in.

create table public.signin_logins (
  connection_id uuid primary key references public.account_connections (id) on delete cascade,
  -- The id of the login in the Vault. The login itself is in no table of ours.
  login_secret uuid not null unique,
  put_at timestamptz not null default now()
);
comment on table public.signin_logins is
  'For a sign-in a person asked for with their own login: where that login is in the Vault, until the welcome takes it. At most one for a connection.';
alter table public.signin_logins enable row level security;
revoke all on table public.signin_logins from public, anon, authenticated, service_role;
-- pickup_claim takes out those nobody took. It runs with the pipeline's role.
grant select, delete on table public.signin_logins to service_role;

-- The login goes with its row, whatever takes the row away.
create function public.signin_login_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  delete from vault.secrets where id = old.login_secret;
  return null;
end;
$$;
create trigger signin_logins_forget
  after delete on public.signin_logins
  for each row execute function public.signin_login_forget();

-- The app's: ask for a sign-in, as app_connect does, and hand over the login for it. The
-- site is there from then on, whoever is the first to bring it. With a sign-in that is
-- already running, or a site that is signed in, no login is kept.
create function public.app_signin_login(p_site text, p_username text, p_password text, p_address text default null)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_host text := substring(p_address from '^https://([a-z0-9.-]+)(/[^?#[:space:]]*)?$');
  v_reply jsonb;
  v_connection uuid;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  if coalesce(length(p_username), 0) not between 1 and 300
     or coalesce(length(p_password), 0) not between 1 and 300 then
    raise exception 'a username and a password are needed, 300 characters each at most';
  end if;
  if not public.own_logins_are_for(v_user) then
    raise exception 'google is not connected';
  end if;
  -- A domain, and not one that only ends other domains (co.uk). Google's accounts and
  -- GitHub's are connected on their own pages and never with a password.
  if p_site is null or length(p_site) > 60
     or p_site !~ '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$'
     or p_site ~ '^(com?|org?|net?|gov?|gob|edu|ac|ltd|plc|me|nom|sch)\.[a-z]{2}$'
     or p_site ~ '(^|\.)(google\.[a-z.]+|youtube\.com|gmail\.com|googlemail\.com|github\.com)$' then
    raise exception 'the site is not one for a login of your own';
  end if;
  insert into public.site_registry
    (site, summary, signin_url, own_login, read_addresses, approved_by, approved_at,
     allowed_hosts, hosts_approved_by, hosts_approved_at)
  values
    (p_site, 'A site people sign in to with a login of their own.', 'https://' || p_site || '/', true,
     -- Where a sign-in begins when the login says no better. What a dream reads is kept
     -- with each person's connection.
     jsonb_build_array('https://' || p_site || '/'), 'app_signin_login', now(),
     jsonb_build_array(p_site, '*.' || p_site), 'app_signin_login', now())
  on conflict (site) do nothing;
  if not exists (select 1 from public.site_registry s where s.site = p_site and s.own_login) then
    raise exception 'the site is not one for a login of your own';
  end if;
  v_reply := public.app_connect(p_site);
  select c.id into v_connection from public.account_connections c
  where c.user_id = v_user and c.site = p_site and c.status = 'new'
    and c.signin_asked_at is not null and c.signin_started_at is null and c.signin_outcome is null
  for update;
  if found then
    delete from public.signin_logins l where l.connection_id = v_connection;
    insert into public.signin_logins (connection_id, login_secret)
    values (v_connection, vault.create_secret(
      jsonb_build_object('username', p_username, 'password', p_password,
        -- The page the login was saved on, when it is one of the site's.
        'address', case when length(p_address) <= 300 and (v_host = p_site or v_host like '%.' || p_site)
                        then p_address end)::text,
      'persona-login-' || gen_random_uuid()));
  end if;
  return v_reply || jsonb_build_object('given', v_connection is not null);
end;
$$;

-- Sent by the welcome only, once its sign-in has started: the login the person handed over
-- for it, or null. It is wiped as it is handed out.
create function public.signin_login_take(p_connection_id uuid)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_login jsonb;
begin
  select d.decrypted_secret::jsonb into v_login
  from public.signin_logins l
  join public.account_connections c on c.id = l.connection_id
  join vault.decrypted_secrets d on d.id = l.login_secret
  where l.connection_id = p_connection_id
    and c.status = 'new' and c.signin_outcome is null
    and c.signin_started_at > now() - interval '15 minutes'
  for update of l;
  if found then
    delete from public.signin_logins l where l.connection_id = p_connection_id;
  end if;
  return jsonb_build_object('login', v_login);
end;
$$;

-- Sent by the welcome only, after a sign-in the site confirmed and before it is recorded:
-- the pages of the person's history on the site, and the hosts they need. Every page is on
-- one host of the site's own domain.
create function public.connection_pages_put(p_connection_id uuid, p_pages jsonb, p_hosts jsonb)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_site text;
begin
  select c.site into v_site
  from public.account_connections c join public.site_registry s on s.site = c.site
  where c.id = p_connection_id and s.own_login
    and c.status = 'new' and c.signin_outcome is null
    and c.signin_started_at > now() - interval '15 minutes'
  for update of c;
  if not found then
    raise exception 'no sign-in is running for this connection';
  end if;
  if jsonb_typeof(p_pages) is distinct from 'array' or jsonb_typeof(p_hosts) is distinct from 'array'
     or jsonb_array_length(p_pages) not between 1 and 20 or jsonb_array_length(p_hosts) not between 1 and 20 then
    raise exception 'pages and hosts must be JSON arrays of 1 to 20 items';
  end if;
  if exists (
    select 1 from jsonb_array_elements(p_pages) p(item)
    where coalesce(length(p.item->>'address'), 0) not between 1 and 300
       or (p.item->>'address') !~ ('^https://([a-z0-9-]+\.)*' || replace(v_site, '.', '\.') || '(/[A-Za-z0-9._~%-]+)+/?(\*)?$')
       or (p.item->>'address') ~ '/\.{1,2}(/|$)' or (p.item->>'address') ~ '[^/]\*$'
       or coalesce(p.item->>'kind', '') !~ '^[a-z_]{1,20}$')
     or (select count(distinct substring(p.item->>'address' from '^https://([^/]+)/')) from jsonb_array_elements(p_pages) p(item)) <> 1
     or (select count(distinct p.item->>'address') from jsonb_array_elements(p_pages) p(item)) <> jsonb_array_length(p_pages)
     or (p_pages->0->>'address') like '%*' then
    raise exception 'each page must be an address on one host of the site, given once, with its kind, and the first one exact';
  end if;
  if exists (
    select 1 from jsonb_array_elements(p_hosts) h(item)
    where jsonb_typeof(h.item) <> 'string' or length(h.item #>> '{}') > 253
       or (h.item #>> '{}') !~ '^(\*\.[a-z0-9-]+\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z]([a-z0-9-]{0,61}[a-z0-9])?$'
       or (h.item #>> '{}') !~ '\.') then
    raise exception 'each host must be a lowercase host name, with at most one leading *. in front of two labels';
  end if;
  update public.account_connections
  set read_pages = p_pages, read_hosts = p_hosts
  where id = p_connection_id;
  return jsonb_build_object('pages', jsonb_array_length(p_pages));
end;
$$;

-- The sites a dream of this person reads: twenty at most, those not read for the longest
-- time first.
create function public.dream_sites(p_user_id uuid)
returns text[]
language sql stable security invoker set search_path = ''
as $$
  select coalesce(array_agg(r.site order by r.site), '{}')
  from (
    select c.site
    from public.account_connections c
    join public.site_registry s on s.site = c.site
    where c.user_id = p_user_id and c.status = 'signed_in'
      and s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
      and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
      and not exists (
        select 1 from public.site_stops st
        where st.user_id = p_user_id and st.site = c.site and st.cleared_at is null)
    order by (select max(j.started_at) from public.jobs j where j.connection_id = c.id) nulls first, c.site
    limit 20) r
$$;

revoke all on function public.own_logins_are_for(uuid) from public, anon, authenticated;
revoke all on function public.dream_sites(uuid) from public, anon, authenticated;
revoke all on function public.signin_login_take(uuid) from public, anon, authenticated;
revoke all on function public.connection_pages_put(uuid, jsonb, jsonb) from public, anon, authenticated;
revoke all on function public.signin_login_forget() from public, anon, authenticated, service_role;
revoke all on function public.app_signin_login(text, text, text, text) from public, anon, service_role;
grant execute on function public.own_logins_are_for(uuid) to service_role;
grant execute on function public.dream_sites(uuid) to service_role;
grant execute on function public.signin_login_take(uuid) to service_role;
grant execute on function public.connection_pages_put(uuid, jsonb, jsonb) to service_role;
grant execute on function public.app_signin_login(text, text, text, text) to authenticated;

-- ---------------------------------------------------------------------------------------
-- Functions that are already there, a few lines each.

create function pg_temp.amend(p_function regprocedure, p_line text, p_becomes text)
returns void
language plpgsql
as $$
declare
  v_text text := pg_get_functiondef(p_function);
begin
  if length(v_text) - length(replace(v_text, p_line, '')) <> length(p_line) then
    raise exception '% does not hold the line this step changes exactly once', p_function;
  end if;
  execute replace(v_text, p_line, p_becomes);
end;
$$;

-- The app is shown a site people bring along only when it was the user who did. After a
-- sign-in to it that did not end signed in the user may ask again, and is told when the
-- sign-in was good and no history was found.
select pg_temp.amend('public.app_state()',
  $a$        and public.site_login_is_for(s.site, v_user)$a$,
  $b$        and public.site_login_is_for(s.site, v_user)
        and (not s.own_login or c.id is not null)$b$);
select pg_temp.amend('public.app_state()',
  $a$'status', public.app_site_status(
          c.status, c.signin_asked_at, c.signin_started_at, c.signin_outcome),$a$,
  $b$'status', case
          when s.own_login and c.status = 'new' and c.signin_outcome = 'no_history_found' then 'nothing_found'
          when s.own_login and c.status = 'new' and c.signin_outcome is not null then 'signin_retry'
          else public.app_site_status(
            c.status, c.signin_asked_at, c.signin_started_at, c.signin_outcome)
        end,$b$);

select pg_temp.amend('public.app_connect(text)',
  $a$'user_signin_error', 'signin_view_failed'));$a$,
  $b$'user_signin_error', 'signin_view_failed')
      -- On a site the person brought along every sign-in is theirs, and so is every new one.
      or (signin_outcome is not null and exists (
        select 1 from public.site_registry s where s.site = p_site and s.own_login)));$b$);

select pg_temp.amend('public.dream_open(uuid, uuid, text[], integer)',
  $a$'^[a-z0-9-]{1,60}$'$a$, $b$'^[a-z0-9.-]{1,60}$'$b$);

select pg_temp.amend('public.app_start_dream()',
  $a$  select array_agg(c.site order by c.site) into v_sites
  from public.account_connections c
  join public.site_registry s on s.site = c.site
  where c.user_id = v_user and c.status = 'signed_in'
    and s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
    and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
    and not exists (
      select 1 from public.site_stops st
      where st.user_id = v_user and st.site = c.site and st.cleared_at is null);
  -- With no site to read the dream starts no job, and the pickup reads the accounts.
  if v_sites is null then
    v_sites := '{}';
  end if;
$a$,
  $b$  -- With no site to read the dream starts no job, and the pickup reads the accounts.
  v_sites := public.dream_sites(v_user);
$b$);

-- A reading job on a site people bring along gets the pages and the hosts of the person's
-- own connection, and what each page holds.
select pg_temp.amend('public.job_start(uuid, text, text, text, boolean)',
  $a$  v_profile text;
$a$, $b$  v_profile text;
  v_kinds jsonb;
$b$);
select pg_temp.amend('public.job_start(uuid, text, text, text, boolean)',
  $a$      raise exception 'the user has no signed-in connection to this site';
    end if;
$a$, $b$      raise exception 'the user has no signed-in connection to this site';
    end if;
    if exists (select 1 from public.site_registry s where s.site = p_site and s.own_login) then
      select jsonb_agg(p.item->'address' order by p.place), jsonb_object_agg(p.item->>'address', p.item->'kind')
      into v_read, v_kinds
      from public.account_connections c, jsonb_array_elements(c.read_pages) with ordinality p(item, place)
      where c.id = v_connection;
      select c.read_hosts into v_hosts from public.account_connections c where c.id = v_connection;
      if v_read is null or jsonb_array_length(v_hosts) = 0 then
        raise exception 'the site is not approved for a signed-in read';
      end if;
    end if;
$b$);
select pg_temp.amend('public.job_start(uuid, text, text, text, boolean)',
  $a$'connection_id', v_connection, 'profile_name', v_profile) end;$a$,
  $b$'connection_id', v_connection, 'profile_name', v_profile) end
    || case when v_kinds is null then '{}'::jsonb else jsonb_build_object('read_kinds', v_kinds) end;$b$);

select pg_temp.amend('public.pickup_claim(text[])',
  $a$  -- Lost sign-ins: claimed or started, and no outcome came. Closed, never run again.$a$,
  $b$  -- A login a person handed over and nobody took: its sign-in has ended, or six hours
  -- went by.
  delete from public.signin_logins l using public.account_connections c
  where c.id = l.connection_id
    and (c.status <> 'new' or c.signin_outcome is not null or l.put_at < now() - interval '6 hours');

  -- Lost sign-ins: claimed or started, and no outcome came. Closed, never run again.$b$);
-- No machine holds a login for a site people bring along, so no caller has to name it.
select pg_temp.amend('public.pickup_claim(text[])',
  $a$    and c.site = any (p_signin_sites)$a$,
  $b$    and (s.own_login or c.site = any (p_signin_sites))$b$);
-- The sign-ins asked for before the dream have run by now: it reads those sites too.
select pg_temp.amend('public.pickup_claim(text[])',
  $a$    update public.dreams set runner_claimed_at = now() where id = v_dream.id;$a$,
  $b$    v_dream.sites := public.dream_sites(v_dream.user_id);
    update public.dreams
    set runner_claimed_at = now(), sites = v_dream.sites,
        max_jobs = greatest(1, 2 * cardinality(v_dream.sites))
    where id = v_dream.id;$b$);

drop function pg_temp.amend(regprocedure, text, text);
