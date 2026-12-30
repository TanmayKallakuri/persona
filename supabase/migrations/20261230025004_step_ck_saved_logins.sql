-- Step CK: the password file is stored first.
--
-- Phoenix's words of 30 December 2026: "the first THE ERY FIRST THING THAT PERSONA APP NEEDS
-- TO DO IS STORE THIS CSV INTO SUPABASE". Until now the app asked the model about the sites
-- in the file before anything of it was kept, and when that one call took too long the whole
-- import was lost.
--
-- 1. app_logins_put stores the logins of the file, in one step and with no model call. The
--    username and the password are in the Vault and in no table of ours.
-- 2. A pickup then has the model sort the stored sites by their names, 25 at a time
--    (saved_sites_sort). What it said is kept, so it goes on where it stopped, and nobody
--    has to wait for it with the app open.
-- 3. The person asks for sign-ins with a stored login (app_signin_saved). It stays for the
--    next sign-in, and is handed out once for each one that is asked for.
-- 4. app_logins gives the app the names of the sites and the usernames, never a password.
--    app_logins_forget takes one site's logins out, or all of them.
--
-- It takes the place of signin_logins and app_signin_login of step CI, which held a login on
-- its way to one sign-in. The table has to be empty.
--
-- 5. Phoenix's word of the same day: "remove the time limit form kimi, let it take the tokens
--    and time it needs". The time a sign-in and a dream's reads have here is made longer.
--
-- ORDER: the pipeline, the dream function, this, then the app.

do $$
begin
  if exists (select 1 from public.signin_logins) then
    raise exception 'a login is on its way to a sign-in: run this once it was taken';
  end if;
end;
$$;

-- ---------------------------------------------------------------------------------------
-- The two tables. Nobody reads them but the functions below: no role is given a right to
-- them, and row security is on with no policy, so a right given by mistake shows no row.

-- Whether the name is a domain a person's own login may be for: a registered domain, and
-- not one that only ends other domains (co.uk). Google's accounts and GitHub's are connected
-- on their own pages and never with a password (rules 18 and 22).
create function public.is_own_login_site(p_site text)
returns boolean
language sql immutable set search_path = ''
as $$
  select p_site is not null and length(p_site) <= 60
    and p_site ~ '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$'
    and p_site !~ '^(com?|org?|net?|gov?|gob|edu|ac|ltd|plc|me|nom|sch)\.[a-z]{2}$'
    and p_site !~ '(^|\.)(google\.[a-z.]+|youtube\.com|gmail\.com|googlemail\.com|github\.com)$'
$$;

create table public.saved_sites (
  user_id uuid not null references auth.users (id) on delete cascade,
  site text not null,
  pick text,
  place smallint,
  picked_at timestamptz,
  tries smallint not null default 0,
  asked_at timestamptz,
  saved_at timestamptz not null default now(),
  primary key (user_id, site),
  constraint saved_sites_site check (public.is_own_login_site(site)),
  constraint saved_sites_pick check (pick in ('read', 'other', 'never')),
  -- Sorted or not: never half.
  constraint saved_sites_sorted check (num_nonnulls(pick, place, picked_at) in (0, 3))
);
comment on table public.saved_sites is
  'The sites in a person''s password file, by their domain, and what the model made of each name. One row for a person and a site.';
comment on column public.saved_sites.pick is
  'read: worth reading. other: the person may pick it. never: a bank, a mail account and the like, no login for it is ever handed out. Null: not looked at yet.';
comment on column public.saved_sites.tries is 'How often the model was shown the site. After three with no answer it waits for the person to ask again.';
comment on column public.saved_sites.place is 'Among those sorted with it, the most telling first.';

create index saved_sites_waiting on public.saved_sites (user_id, tries, saved_at) where pick is null;

-- What a login is tied to has to be the same person's connection to the same site.
alter table public.account_connections
  add constraint account_connections_whose unique (id, user_id, site);

create table public.saved_logins (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null,
  site text not null,
  digest bytea not null,
  login_secret uuid not null,
  connection_id uuid,
  handed_to timestamptz,
  saved_at timestamptz not null default now(),
  constraint saved_logins_once unique (user_id, site, digest),
  constraint saved_logins_secret unique (login_secret),
  -- One login for a connection. The person and the site follow from it, and stand here so
  -- that the key below has its index.
  constraint saved_logins_one_for_a_connection unique (connection_id, user_id, site),
  constraint saved_logins_digest check (octet_length(digest) = 32),
  constraint saved_logins_site foreign key (user_id, site)
    references public.saved_sites (user_id, site) on delete cascade,
  constraint saved_logins_connection foreign key (connection_id, user_id, site)
    references public.account_connections (id, user_id, site) on delete set null (connection_id)
);
comment on table public.saved_logins is
  'A login out of a person''s password file: where it is in the Vault. The username and the password are in no table. One row for a person, a site, a username and the host it was saved on.';
comment on column public.saved_logins.digest is
  'SHA-256 of the person''s id, the host and the username, to find the same login again when the file is given once more.';
comment on column public.saved_logins.login_secret is 'The id of the login in the Vault.';
comment on column public.saved_logins.connection_id is
  'The connection whose sign-ins use this login. At most one login for a connection.';
comment on column public.saved_logins.handed_to is
  'The start mark (signin_started_at) of the sign-in that was handed this login last.';

alter table public.saved_sites enable row level security;
alter table public.saved_logins enable row level security;
revoke all on table public.saved_sites, public.saved_logins from public, anon, authenticated, service_role;

-- The login leaves the Vault with its row, whatever takes the row away: the person, the end
-- of the account, or a founder's delete.
create function public.saved_logins_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  delete from vault.secrets where id = old.login_secret;
  return null;
end;
$$;
create trigger saved_logins_forget
  after delete on public.saved_logins
  for each row execute function public.saved_logins_forget();

-- ---------------------------------------------------------------------------------------
-- What the app calls. Each knows its caller from the signed-in session and asks for no id.

-- Store logins of the password file: [{site, username, password, address}], 200 at most in
-- one call. One that was stored before gets the new password. One that is no login for a
-- site is counted and left out. No reply, no error and no log line holds a login.
create function public.app_logins_put(p_logins jsonb)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_given jsonb;
  v_site text;
  v_username text;
  v_password text;
  v_address text;
  v_host text;
  v_login jsonb;
  v_digest bytea;
  v_secret uuid;
  v_stored integer := 0;
begin
  if v_user is null or not exists (select 1 from auth.users u where u.id = v_user) then
    raise exception 'sign in first';
  end if;
  if not public.own_logins_are_for(v_user) then
    raise exception 'google is not connected';
  end if;
  if p_logins is null or jsonb_typeof(p_logins) <> 'array' or jsonb_array_length(p_logins) not between 1 and 200 then
    raise exception 'the logins have to be a list of 1 to 200';
  end if;
  -- One import of a person at a time.
  perform pg_advisory_xact_lock(hashtextextended('saved_logins:' || v_user, 0));
  if (select count(*) from public.saved_logins l where l.user_id = v_user) + jsonb_array_length(p_logins) > 5000 then
    raise exception 'too many logins are saved';
  end if;
  for v_given in select value from jsonb_array_elements(p_logins) loop
    v_site := v_given->>'site';
    v_username := v_given->>'username';
    v_password := v_given->>'password';
    continue when jsonb_typeof(v_given) <> 'object' or not public.is_own_login_site(v_site)
      or coalesce(length(v_username), 0) not between 1 and 300
      or coalesce(length(v_password), 0) not between 1 and 300;
    -- The page the login was saved on, when it is one of the site's.
    v_address := v_given->>'address';
    v_host := substring(v_address from '^https://([a-z0-9.-]+)(/[^?#[:space:]]*)?$');
    if v_host is null or length(v_address) > 300 or not (v_host = v_site or v_host like '%.' || v_site) then
      v_address := null;
    end if;
    v_login := jsonb_build_object('username', v_username, 'password', v_password, 'address', v_address);
    -- A file can hold two passwords for one username, saved on two hosts of a site. Both stay.
    v_digest := sha256(convert_to(concat_ws(' ', v_user, case when v_address is null then '' else v_host end, v_username), 'UTF8'));
    -- The clock and not the call's one time: the file's own order is kept by it.
    insert into public.saved_sites (user_id, site, saved_at) values (v_user, v_site, clock_timestamp()) on conflict do nothing;
    select l.login_secret into v_secret from public.saved_logins l
    where l.user_id = v_user and l.site = v_site and l.digest = v_digest;
    if found then
      perform vault.update_secret(v_secret, v_login::text);
      update public.saved_logins set saved_at = clock_timestamp() where login_secret = v_secret;
    else
      insert into public.saved_logins (user_id, site, digest, login_secret, saved_at)
      values (v_user, v_site, v_digest,
              vault.create_secret(v_login::text, 'persona-login-' || gen_random_uuid()), clock_timestamp());
    end if;
    v_stored := v_stored + 1;
  end loop;
  return jsonb_build_object('stored', v_stored, 'left_out', jsonb_array_length(p_logins) - v_stored);
end;
$$;

-- What of the file can be picked: the sites the model did not put aside, those worth reading
-- first, each with its logins by id, username and host. Never a password. Of the sites that were
-- put aside and of those that wait to be sorted only the number is told.
create function public.app_logins()
returns jsonb
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  return jsonb_build_object(
    'sites', coalesce((
      select jsonb_agg(jsonb_build_object('site', s.site, 'pick', s.pick, 'logins', (
          select jsonb_agg(jsonb_build_object('id', l.id, 'username', d.decrypted_secret::jsonb->>'username',
                             'host', substring(d.decrypted_secret::jsonb->>'address' from '^https://([^/]+)'))
                           order by l.saved_at, l.id)
          from public.saved_logins l join vault.decrypted_secrets d on d.id = l.login_secret
          where l.user_id = s.user_id and l.site = s.site))
        order by s.pick = 'read' desc, s.place, s.picked_at, s.site)
      from public.saved_sites s
      where s.user_id = v_user and s.pick in ('read', 'other')), '[]'::jsonb),
    'waiting', (select count(*) from public.saved_sites s where s.user_id = v_user and s.pick is null),
    'put_aside', (select count(*) from public.saved_sites s where s.user_id = v_user and s.pick = 'never'));
end;
$$;

-- Take the logins of one site out, or with no site all of them. A session that is kept stays:
-- this is about the logins alone.
create function public.app_logins_forget(p_site text default null)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_count integer;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  select count(*) into v_count from public.saved_logins l
  where l.user_id = v_user and (p_site is null or l.site = p_site);
  delete from public.saved_sites s where s.user_id = v_user and (p_site is null or s.site = p_site);
  return jsonb_build_object('forgotten', v_count);
end;
$$;

-- Have the model look again at the sites it gave no answer for.
create function public.app_logins_sort()
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  update public.saved_sites s set tries = 0, asked_at = null
  where s.user_id = v_user and s.pick is null and s.tries >= 3;
  return jsonb_build_object('asked', true);
end;
$$;

-- Ask for a sign-in with one of the user's stored logins, as app_connect does for a site. The
-- site is there from then on, whoever is the first to bring it. The login is used for every
-- later sign-in too, until another is picked. While a sign-in runs its login stays the same.
create function public.app_signin_saved(p_login uuid)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_site text;
  v_reply jsonb;
  v_connection uuid;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  if not public.own_logins_are_for(v_user) then
    raise exception 'google is not connected';
  end if;
  select l.site into v_site
  from public.saved_logins l join public.saved_sites s on s.user_id = l.user_id and s.site = l.site
  where l.id = p_login and l.user_id = v_user and s.pick in ('read', 'other');
  if not found then
    raise exception 'the login is not one to sign in with';
  end if;
  insert into public.site_registry
    (site, summary, signin_url, own_login, read_addresses, approved_by, approved_at,
     allowed_hosts, hosts_approved_by, hosts_approved_at)
  values
    (v_site, 'A site people sign in to with a login of their own.', 'https://' || v_site || '/', true,
     -- Where a sign-in begins when the login says no better. What a dream reads is kept
     -- with each person's connection.
     jsonb_build_array('https://' || v_site || '/'), 'app_signin_saved', now(),
     jsonb_build_array(v_site, '*.' || v_site), 'app_signin_saved', now())
  on conflict (site) do nothing;
  if not exists (select 1 from public.site_registry s where s.site = v_site and s.own_login) then
    raise exception 'the login is not one to sign in with';
  end if;
  v_reply := public.app_connect(v_site);
  select c.id into v_connection from public.account_connections c
  where c.user_id = v_user and c.site = v_site
    and not (c.status = 'new' and c.signin_started_at is not null and c.signin_outcome is null)
  for update;
  if found then
    update public.saved_logins set connection_id = null where connection_id = v_connection and id <> p_login;
    update public.saved_logins set connection_id = v_connection where id = p_login;
  end if;
  return v_reply;
end;
$$;

revoke all on function
  public.is_own_login_site(text), public.saved_logins_forget(), public.app_logins_put(jsonb), public.app_logins(),
  public.app_logins_forget(text), public.app_logins_sort(), public.app_signin_saved(uuid)
  from public, anon, authenticated, service_role;
grant execute on function
  public.app_logins_put(jsonb), public.app_logins(), public.app_logins_forget(text), public.app_logins_sort(),
  public.app_signin_saved(uuid)
  to authenticated;

-- ---------------------------------------------------------------------------------------
-- What the backend calls.

-- Asked by pickup_claim: a user whose sites the model has not all looked at. Null: none. A
-- user is handed out once in ten minutes, so a sorting that ends at once (the day's spend cap)
-- does not keep the sign-ins and the dreams from their turn.
create function public.saved_sites_claim()
returns uuid
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid;
begin
  select s.user_id into v_user from public.saved_sites s
  where s.pick is null and s.tries < 3 and public.own_logins_are_for(s.user_id)
  group by s.user_id
  having coalesce(max(s.asked_at), '-infinity') < now() - interval '10 minutes'
  order by min(s.saved_at) limit 1;
  update public.saved_sites s set asked_at = now() where s.user_id = v_user and s.pick is null;
  return v_user;
end;
$$;

-- Sent by the pipeline: keep what the model made of the sites it was shown, and hand out the
-- next ones, by their names and nothing else of a login. One it was shown and did not place
-- counts as never. With nothing shown it only hands out. Those it gave no answer for come
-- again at the end, three times in all.
create function public.saved_sites_sort(p_user_id uuid, p_shown jsonb, p_read jsonb, p_other jsonb)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_next jsonb;
begin
  if jsonb_typeof(p_shown) is distinct from 'array' or jsonb_typeof(p_read) is distinct from 'array'
     or jsonb_typeof(p_other) is distinct from 'array' then
    raise exception 'the sites have to be lists';
  end if;
  update public.saved_sites s
  set pick = case when r.place is not null then 'read' when o.place is not null then 'other' else 'never' end,
      place = coalesce(r.place, o.place, g.place), picked_at = clock_timestamp()
  from (select value as site, min(ordinality)::smallint as place
        from jsonb_array_elements_text(p_shown) with ordinality group by value) g
  left join (select value as site, min(ordinality)::smallint as place
             from jsonb_array_elements_text(p_read) with ordinality group by value) r on r.site = g.site
  left join (select value as site, min(ordinality)::smallint as place
             from jsonb_array_elements_text(p_other) with ordinality group by value) o on o.site = g.site
  where s.user_id = p_user_id and s.site = g.site and s.pick is null;

  with next as (
    select s.site from public.saved_sites s
    where s.user_id = p_user_id and s.pick is null and s.tries < 3 and public.own_logins_are_for(p_user_id)
    order by s.tries, s.saved_at, s.site limit 25
    for update skip locked  -- two that ask at once get different sites
  ), marked as (
    update public.saved_sites s set tries = s.tries + 1, asked_at = clock_timestamp()
    from next where s.user_id = p_user_id and s.site = next.site
    returning s.site
  )
  select coalesce(jsonb_agg(m.site order by m.site), '[]'::jsonb) into v_next from marked m;
  return jsonb_build_object('next', v_next);
end;
$$;

-- Sent by the welcome only, once its sign-in has started: the login tied to it, or null. It
-- is handed out once for each sign-in the person asks for, and stays for the next.
create or replace function public.signin_login_take(p_connection_id uuid)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_id uuid;
  v_started timestamptz;
  v_login jsonb;
begin
  select l.id, c.signin_started_at, d.decrypted_secret::jsonb into v_id, v_started, v_login
  from public.saved_logins l
  join public.saved_sites s on s.user_id = l.user_id and s.site = l.site
  join public.account_connections c on c.id = l.connection_id
  join vault.decrypted_secrets d on d.id = l.login_secret
  where l.connection_id = p_connection_id and s.pick in ('read', 'other')
    and c.status = 'new' and c.signin_outcome is null
    and c.signin_started_at > now() - interval '60 minutes'
    and l.handed_to is distinct from c.signin_started_at
  for update of l;
  if found then
    update public.saved_logins set handed_to = v_started where id = v_id;
  end if;
  return jsonb_build_object('login', v_login);
end;
$$;

revoke all on function
  public.saved_sites_claim(), public.saved_sites_sort(uuid, jsonb, jsonb, jsonb)
  from public, anon, authenticated, service_role;
grant execute on function
  public.saved_sites_claim(), public.saved_sites_sort(uuid, jsonb, jsonb, jsonb)
  to service_role;

-- ---------------------------------------------------------------------------------------
-- What this takes the place of.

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

select pg_temp.amend('public.pickup_claim(text[])', $a$  v_dream public.dreams%rowtype;
$a$, $b$  v_dream public.dreams%rowtype;
  v_sorting uuid;
$b$);
select pg_temp.amend('public.pickup_claim(text[])',
  $a$  -- A login a person handed over and nobody took: its sign-in has ended, or six hours
  -- went by.
  delete from public.signin_logins l using public.account_connections c
  where c.id = l.connection_id
    and (c.status <> 'new' or c.signin_outcome is not null or l.put_at < now() - interval '6 hours');

$a$, $b$  -- A password file whose sites the model has not all looked at, before the sign-ins that
  -- wait for it.
  v_sorting := public.saved_sites_claim();
  if v_sorting is not null then
    return jsonb_build_object('work', jsonb_build_object('kind', 'sort', 'user_id', v_sorting));
  end if;

$b$);
-- One that has started has the hour, and one that was handed out and never started has the
-- quarter of an hour it had: nothing was typed in it.
select pg_temp.amend('public.pickup_claim(text[])',
  $a$    and greatest(signin_claimed_at, signin_started_at) < now() - interval '15 minutes';$a$,
  $b$    and coalesce(signin_started_at + interval '60 minutes', signin_claimed_at + interval '15 minutes') < now();$b$);
select pg_temp.amend('public.pickup_claim(text[])', $a$  -- greatest() passes over a mark that is not set.
$a$, '');
select pg_temp.amend('public.app_state()',
  $a$    'sites', coalesce(($a$,
  $b$    -- The password file: how many of its logins are stored, and how many sites the model
    -- has not looked at yet. Never a login.
    'logins', jsonb_build_object(
      'saved', (select count(*) from public.saved_logins l where l.user_id = v_user),
      'sites', (select count(*) from public.saved_sites w where w.user_id = v_user),
      'waiting', (select count(*) from public.saved_sites w where w.user_id = v_user and w.pick is null),
      -- The model gave no answer for those that wait: the person may have it look again.
      'given_up', exists (select 1 from public.saved_sites w where w.user_id = v_user and w.pick is null)
        and not exists (select 1 from public.saved_sites w where w.user_id = v_user and w.pick is null and w.tries < 3)),
    'sites', coalesce(($b$);
select pg_temp.amend('public.app_state()',
  $a$        -- The site's own sign-in page is open in the welcome's browser and waits for the$a$,
  $b$        -- Whether a login of the file is tied to the site, for "Sign in again".
        'login_saved', exists (select 1 from public.saved_logins l where l.connection_id = c.id),
        -- The site's own sign-in page is open in the welcome's browser and waits for the$b$);
drop function pg_temp.amend(regprocedure, text, text);

-- A sign-in has an hour from its start, and had fifteen minutes. The reads of a dream have
-- ten hours from its start, as the host gives them, and had four. What is changed is those two
-- numbers and nothing else, in the functions that hold them.
do $$
declare
  v_function regprocedure;
  v_changed integer := 0;
begin
  for v_function in
    select p.oid::regprocedure from pg_proc p
    where p.pronamespace = 'public'::regnamespace and p.prosrc like '%interval ''4 hours''%'
  loop
    execute replace(pg_get_functiondef(v_function), $q$interval '4 hours'$q$, $q$interval '10 hours'$q$);
    v_changed := v_changed + 1;
  end loop;
  if v_changed <> 2 then
    raise exception 'the ten hours of the reads were set in % functions and not in 2', v_changed;
  end if;
  v_changed := 0;
  for v_function in
    select p.oid::regprocedure from pg_proc p
    where p.pronamespace = 'public'::regnamespace and p.prosrc like '%interval ''15 minutes''%'
      and p.proname in ('connection_signin_started', 'app_state', 'signin_code_want', 'app_signin_code',
        'app_signin_view', 'app_signin_done', 'signin_view_put', 'connection_pages_put')
  loop
    execute replace(pg_get_functiondef(v_function), $q$interval '15 minutes'$q$, $q$interval '60 minutes'$q$);
    v_changed := v_changed + 1;
  end loop;
  if v_changed <> 8 then
    raise exception 'the hour of a sign-in was set in % functions and not in 8', v_changed;
  end if;
end;
$$;

drop function public.app_signin_login(text, text, text, text);
drop table public.signin_logins;
drop function public.signin_login_forget();
