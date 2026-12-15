-- Step Z: connect Google.
--
-- A user connects their Google account from the app, once, on Google's own sign-in page
-- in the system browser. Persona never sees the Google password. Google gives the backend
-- a refresh token, and with it the pipeline reads what the user agreed to (their calendar
-- and their mail, read only) through Google's own interfaces: no browser, no sign-in by
-- code.
--
-- How a sign-in runs:
--  1. The app, signed in as the user, calls app_google_begin. It gets a state: a random
--     name for this sign-in, kept in google_signins with the user and the app's own return
--     address.
--  2. The app opens the google function's start address with that state in the system
--     browser. The function checks the state (google_signin_peek) and sends the browser on
--     to Google, with the challenge of this sign-in's proof key (PKCE).
--  3. Google sends the browser back to the function's callback with a code. The function
--     trades the code for tokens, server to server, with the verifier of the proof key,
--     and hands the refresh token to google_signin_answer. That puts it in the Vault, keeps what Google said about the
--     account with the sign-in, and makes a link code: a second random value, used once.
--  4. The function sends the browser back to the app's return address with the link code.
--     Never a token.
--  5. The app calls app_google_finish with the link code. Only then is the account
--     connected, and only for the user who began: the code is looked up in that user's own
--     sign-in.
--
-- Why step 5. Without it, somebody could begin a sign-in as themselves, send the start
-- address to another person, and have that person's Google account connected to their own
-- Persona user. With it, the link code lands in the other person's app, which is not
-- signed in as the one who began, so the connection is never made and the token is thrown
-- away. That holds only while the return address can be nobody's but the app's on the
-- phone that holds the browser. So it is the built app's own address, or Expo Go's on
-- the same machine or the same network, and never a host the one who began could choose
-- (google_is_app_address). Expo Go's addresses come out before the app ships.
--
-- Why the proof key. The verifier is made here and never leaves the backend. Google
-- trades a code only for the verifier whose challenge the code was asked with, so a code
-- that was taken from one sign-in cannot be handed to the callback of another.
--
-- What is kept. The refresh token is in the Vault (supabase_vault), encrypted at rest,
-- and google_connections holds only the id of that secret. A user and a visitor hold no
-- right on either table or on the Vault. The pipeline's role reads the token through
-- google_refresh_token, and no other function here returns it. (That role can also read
-- the Vault itself. Holding the service key means that.) A secret goes when its sign-in
-- or its connection goes, and with the account.
--
-- Not done here:
--  - Telling Google to revoke a token the database throws away: when a connection or an
--    account is deleted, a link code is wrong or late, or a sign-in is replaced or cleared
--    away. The token is unusable by Persona (it is gone) and stays valid at Google until
--    the user removes Persona there or it expires.
--  - Clearing unfinished sign-ins on a schedule. They are cleared when anybody begins a
--    sign-in, so one that was answered and never finished keeps its token in the Vault
--    until then.
--  - Checking a connection when nobody uses it. The status is what the last use of the
--    token showed.
--
-- Apply after the step Y migration (own_login). This one re-declares app_state from step
-- Y's version, and it refuses to run when step Y's question is not there.

do $$
begin
  if to_regprocedure('public.site_login_is_for(text, uuid)') is null then
    raise exception 'apply the step Y migration (own_login) first';
  end if;
end;
$$;

-- The app's own return address: the built app's, or Expo Go's on this machine or on this
-- network (the private address ranges). The same pattern is in the google function and
-- in the app.
create function public.google_is_app_address(p_address text)
returns boolean
language sql immutable set search_path = ''
as $$
  select coalesce(p_address ~ ('^(persona://google'
    || '|exp://(127\.0\.0\.1|localhost|10(\.[0-9]{1,3}){3}|192\.168(\.[0-9]{1,3}){2}'
    || '|172\.(1[6-9]|2[0-9]|3[01])(\.[0-9]{1,3}){2}):[0-9]{2,5}/--/google)$'), false)
$$;

-- The S256 challenge of a proof key (RFC 7636): SHA-256 of the verifier, as base64url
-- without padding.
create function public.google_challenge(p_verifier text)
returns text
language sql immutable set search_path = ''
as $$
  select translate(rtrim(encode(sha256(convert_to(p_verifier, 'UTF8')), 'base64'), '='), '+/', '-_')
$$;

create table public.google_signins (
  user_id uuid primary key references auth.users (id) on delete cascade,
  state text not null unique
    constraint google_signins_state check (state ~ '^[0-9a-f]{64}$'),
  -- Where the browser is sent at the end: the app's own address, never a web page.
  return_to text not null
    constraint google_signins_return_to check (public.google_is_app_address(return_to)),
  -- The proof key's secret half. It goes to the google function and to Google's token
  -- address, and nowhere else.
  verifier text not null
    constraint google_signins_verifier check (verifier ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now(),
  -- Set by the callback, all at once.
  answered_at timestamptz,
  link_code_hash text,
  google_sub text,
  email text,
  name text,
  scopes text[],
  token_secret uuid,
  constraint google_signins_answer check (
    (answered_at is null and link_code_hash is null and google_sub is null and scopes is null
       and token_secret is null)
    or (answered_at is not null and link_code_hash is not null and google_sub is not null
       and scopes is not null and token_secret is not null))
);
comment on table public.google_signins is
  'One Google sign-in a user began in the app and has not finished: at most one for a user.';

create table public.google_connections (
  user_id uuid primary key references auth.users (id) on delete cascade,
  status text not null default 'connected'
    constraint google_connections_status check (status in ('connected', 'needs_sign_in')),
  google_sub text not null
    constraint google_connections_sub check (google_sub ~ '^[0-9]{1,40}$'),
  email text
    constraint google_connections_email check (email is null or char_length(email) between 3 and 320),
  name text
    constraint google_connections_name check (name is null or char_length(name) between 1 and 60),
  scopes text[] not null,
  -- The id of the refresh token in the Vault. The token itself is in no table of ours.
  token_secret uuid not null unique,
  connected_at timestamptz not null default now(),
  checked_at timestamptz
);
comment on table public.google_connections is
  'A user''s connected Google account: what Google said about it, what was agreed to, and where its refresh token is in the Vault.';

alter table public.google_signins enable row level security;
alter table public.google_connections enable row level security;
revoke all on table public.google_signins, public.google_connections
  from public, anon, authenticated, service_role;
-- The pipeline's role works through the functions below, which run with its rights. Of
-- a connection it changes only what a use of the token showed.
grant select, update, delete on table public.google_signins to service_role;
grant select on table public.google_connections to service_role;
grant update (status, checked_at) on table public.google_connections to service_role;

-- ---------------------------------------------------------------------------------------
-- A secret goes with the row that names it.

create function public.google_secret_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  -- A sign-in that was finished handed its secret to the connection: that one stays.
  if old.token_secret is not null
     and not exists (select 1 from public.google_connections c where c.token_secret = old.token_secret)
     and not exists (select 1 from public.google_signins s where s.token_secret = old.token_secret) then
    delete from vault.secrets where id = old.token_secret;
  end if;
  return null;
end;
$$;

create trigger google_signins_forget
  after delete or update of token_secret on public.google_signins
  for each row execute function public.google_secret_forget();
create trigger google_connections_forget
  after delete or update of token_secret on public.google_connections
  for each row execute function public.google_secret_forget();

create function public.google_random_hex()
returns text
language sql volatile set search_path = ''
as $$
  -- Two random UUIDs: 244 random bits as 64 hex characters.
  select replace(gen_random_uuid()::text, '-', '') || replace(gen_random_uuid()::text, '-', '')
$$;

create function public.google_code_hash(p_code text)
returns text
language sql immutable set search_path = ''
as $$
  select encode(sha256(convert_to(coalesce(p_code, ''), 'UTF8')), 'hex')
$$;

-- ---------------------------------------------------------------------------------------
-- The app's side.

create function public.app_google_begin(p_return_to text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_state text := public.google_random_hex();
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  -- A token outlives its account for a while.
  if not exists (select 1 from auth.users u where u.id = v_user) then
    raise exception 'sign in first';
  end if;
  if not public.google_is_app_address(p_return_to) then
    raise exception 'the return address is not the app''s';
  end if;
  -- Sign-ins nobody finished are cleared away as new ones begin.
  delete from public.google_signins where created_at < now() - interval '1 hour';
  -- One sign-in at a time for a user: a new one replaces the one before, with its token.
  delete from public.google_signins where user_id = v_user;
  insert into public.google_signins (user_id, state, return_to, verifier)
  values (v_user, v_state, p_return_to, public.google_random_hex());
  return jsonb_build_object('state', v_state);
end;
$$;

create function public.app_google_finish(p_code text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_signin public.google_signins%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  -- The caller's own sign-in and no other: a link code that belongs to somebody else's
  -- sign-in finds nothing here.
  select * into v_signin from public.google_signins s where s.user_id = v_user for update;
  if not found or v_signin.answered_at is null
     or v_signin.answered_at < now() - interval '10 minutes'
     or p_code is null or p_code !~ '^[0-9a-f]{64}$'
     or v_signin.link_code_hash <> public.google_code_hash(p_code) then
    -- One try. A wrong or late code ends the sign-in, and its token goes with it.
    delete from public.google_signins where user_id = v_user;
    return jsonb_build_object('connected', false);
  end if;

  insert into public.google_connections
    (user_id, status, google_sub, email, name, scopes, token_secret, connected_at, checked_at)
  values
    (v_user, 'connected', v_signin.google_sub, v_signin.email, v_signin.name, v_signin.scopes,
     v_signin.token_secret, now(), null)
  on conflict (user_id) do update
    set status = 'connected', google_sub = excluded.google_sub, email = excluded.email,
        name = excluded.name, scopes = excluded.scopes, token_secret = excluded.token_secret,
        connected_at = excluded.connected_at, checked_at = null;
  delete from public.google_signins where user_id = v_user;
  return jsonb_build_object('connected', true);
end;
$$;

-- ---------------------------------------------------------------------------------------
-- The google function's side. Service role only.

create function public.google_signin_peek(p_state text)
returns jsonb
language plpgsql stable security invoker set search_path = ''
as $$
declare
  v_signin public.google_signins%rowtype;
begin
  select * into v_signin from public.google_signins s
  where s.state = p_state and s.answered_at is null
    and s.created_at > now() - interval '10 minutes';
  if not found then
    raise exception 'this sign-in is not waiting';
  end if;
  -- For the google function only: where the browser goes back to, the challenge it
  -- sends Google at the start, and the verifier it sends with the code.
  return jsonb_build_object(
    'waiting', true, 'return_to', v_signin.return_to,
    'challenge', public.google_challenge(v_signin.verifier), 'verifier', v_signin.verifier
  );
end;
$$;

create function public.google_signin_answer(
  p_state text, p_sub text, p_email text, p_name text, p_scopes text[], p_refresh_token text
)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_signin public.google_signins%rowtype;
  v_code text := public.google_random_hex();
  v_secret uuid;
  -- Runs of blanks become one, the ends are cut, and a name that is too long is left out.
  v_name text := btrim(regexp_replace(coalesce(p_name, ''), '\s+', ' ', 'g'));
begin
  select * into v_signin from public.google_signins s where s.state = p_state for update;
  if not found or v_signin.answered_at is not null
     or v_signin.created_at < now() - interval '10 minutes' then
    raise exception 'this sign-in is not waiting';
  end if;
  if p_sub is null or p_sub !~ '^[0-9]{1,40}$' then
    raise exception 'Google named no account';
  end if;
  if p_refresh_token is null or char_length(p_refresh_token) not between 20 and 2000
     or p_refresh_token ~ '[[:space:][:cntrl:]]' then
    raise exception 'Google gave no refresh token';
  end if;
  if p_scopes is null or cardinality(p_scopes) = 0 or cardinality(p_scopes) > 30 then
    raise exception 'Google named no scope';
  end if;
  v_secret := vault.create_secret(
    p_refresh_token, 'persona-google-' || gen_random_uuid()::text, 'Persona: a Google refresh token');
  update public.google_signins
  set answered_at = now(),
      link_code_hash = public.google_code_hash(v_code),
      google_sub = p_sub,
      email = case when char_length(coalesce(p_email, '')) between 3 and 320 then p_email end,
      name = case when char_length(v_name) between 1 and 60 and v_name !~ '[[:cntrl:]]' then v_name end,
      scopes = p_scopes,
      token_secret = v_secret
  where user_id = v_signin.user_id;
  -- The link code leaves in this reply and is kept nowhere: only its hash is.
  return jsonb_build_object('return_to', v_signin.return_to, 'link_code', v_code);
end;
$$;

-- The user said no at Google, or Google answered with an error: the sign-in is over.
create function public.google_signin_refused(p_state text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_return text;
begin
  delete from public.google_signins s
  where s.state = p_state and s.answered_at is null
  returning s.return_to into v_return;
  if v_return is null then
    raise exception 'this sign-in is not waiting';
  end if;
  return jsonb_build_object('return_to', v_return);
end;
$$;

-- The one place a refresh token is read back. For a connected account only.
create function public.google_refresh_token(p_user_id uuid)
returns jsonb
language plpgsql stable security invoker set search_path = ''
as $$
declare
  v_connection public.google_connections%rowtype;
  v_token text;
begin
  select * into v_connection from public.google_connections c
  where c.user_id = p_user_id and c.status = 'connected';
  if not found then
    raise exception 'Google is not connected for this user';
  end if;
  select d.decrypted_secret into v_token from vault.decrypted_secrets d
  where d.id = v_connection.token_secret;
  if v_token is null then
    raise exception 'Google is not connected for this user';
  end if;
  return jsonb_build_object('refresh_token', v_token, 'scopes', to_jsonb(v_connection.scopes));
end;
$$;

-- What a use of the token showed: it works, or Google no longer takes it.
create function public.google_token_checked(p_user_id uuid, p_valid boolean)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_status text;
begin
  update public.google_connections
  set status = case when p_valid then status else 'needs_sign_in' end, checked_at = now()
  where user_id = p_user_id
  returning status into v_status;
  if v_status is null then
    raise exception 'Google is not connected for this user';
  end if;
  return jsonb_build_object('status', v_status);
end;
$$;

-- ---------------------------------------------------------------------------------------
-- What the app is told. As in step Y, with the Google account added, and its name used
-- for the greeting when no site gave one.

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

-- app_state keeps the grants it had: create or replace does not change them.
revoke all on function public.app_google_begin(text) from public, anon;
revoke all on function public.app_google_finish(text) from public, anon;
grant execute on function public.app_google_begin(text) to authenticated;
grant execute on function public.app_google_finish(text) to authenticated;

revoke all on function public.google_signin_peek(text) from public, anon, authenticated;
revoke all on function public.google_signin_answer(text, text, text, text, text[], text) from public, anon, authenticated;
revoke all on function public.google_signin_refused(text) from public, anon, authenticated;
revoke all on function public.google_refresh_token(uuid) from public, anon, authenticated;
revoke all on function public.google_token_checked(uuid, boolean) from public, anon, authenticated;
grant execute on function public.google_signin_peek(text) to service_role;
grant execute on function public.google_signin_answer(text, text, text, text, text[], text) to service_role;
grant execute on function public.google_signin_refused(text) to service_role;
grant execute on function public.google_refresh_token(uuid) to service_role;
grant execute on function public.google_token_checked(uuid, boolean) to service_role;

revoke all on function public.google_secret_forget() from public, anon, authenticated, service_role;
revoke all on function public.google_random_hex() from public, anon, authenticated;
revoke all on function public.google_code_hash(text) from public, anon, authenticated;
revoke all on function public.google_challenge(text) from public, anon, authenticated;
-- The return-address check is part of a column's constraint, so whoever writes a sign-in
-- row runs it.
revoke all on function public.google_is_app_address(text) from public, anon, authenticated;
grant execute on function public.google_random_hex() to service_role;
grant execute on function public.google_code_hash(text) to service_role;
grant execute on function public.google_challenge(text) to service_role;
grant execute on function public.google_is_app_address(text) to service_role;
