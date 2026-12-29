-- Step GH: a person's public GitHub activity is evidence too.
--
-- Phoenix's word of 29 December 2026: add GitHub to the accounts Persona learns from.
--
-- 1. Connecting works as it does for Google (step Z), and for the same reasons: a state
--    only the signed-in user holds, a proof key that never leaves the backend, and a link
--    code that only the app of the user who began can hand back. Read step Z for the why.
--    The random values, the challenge and the code's hash are step Z's own functions.
-- 2. Persona asks GitHub for no scope at all. A token with none can read what is public and
--    can change nothing. It is kept in the Vault, and github_connections holds only the
--    id of that secret. GitHub's token has no end of its own and no refresh token.
-- 3. github_items_keep makes one event of each project the person starred and of each one
--    they made: the line github, the type saved, the collector api. It is called by the
--    github function with what one read saw. What is stored is one line of text and a day.
--    A star that was taken back goes, and so does a project that is gone. What is older than
--    a read that was cut off stays.
-- 4. persona_words hands these events out as the kind github, to be labelled like every
--    other item. They are of the type saved, so persona_events, labels_store and
--    persona_publish treat them as they treat a saved item: one with no label, or marked
--    sensitive, is in no trait.
-- 5. They go with the GitHub connection, and so does every labelled trait that has one of
--    them behind it. The next dream makes the traits again from what is left.
-- 6. A dream has one read more, github, between the bank and the traits.
--
-- Six functions that are already there change by a line or two each. They are amended in
-- place and not written out again, because other steps of these days change some of them too:
-- this one keeps whatever it finds. It stops, and changes nothing, when a line is not there
-- exactly once.
--
-- ORDER: the pipeline that knows the read and the kind github has to be live before this is
-- applied. With an older one the read would wait for four hours in every dream.
--
-- Not done here, as for Google: telling GitHub to end a token the database throws away. The
-- token is gone from Persona. The person can also end it at github.com/settings/applications.

insert into public.site_registry (site, summary) values
  ('github', 'Public code projects the person made or starred on GitHub.')
on conflict (site) do nothing;

-- The app's own return address, as google_is_app_address: never a web page and never a host
-- somebody else could be.
create function public.github_is_app_address(p_address text)
returns boolean
language sql immutable set search_path = ''
as $$
  select coalesce(
    p_address ~ '^(persona://github|exp://(127\.0\.0\.1|localhost):[0-9]{2,5}/--/github)$', false)
$$;

create table public.github_signins (
  user_id uuid primary key references auth.users (id) on delete cascade,
  state text not null unique
    constraint github_signins_state check (state ~ '^[0-9a-f]{64}$'),
  return_to text not null
    constraint github_signins_return_to check (public.github_is_app_address(return_to)),
  verifier text not null
    constraint github_signins_verifier check (verifier ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now(),
  -- Set by the callback, all at once.
  answered_at timestamptz,
  link_code_hash text,
  github_id bigint,
  login text,
  token_secret uuid,
  constraint github_signins_answer check (
    num_nonnulls(answered_at, link_code_hash, github_id, login, token_secret) in (0, 5))
);
comment on table public.github_signins is
  'One GitHub sign-in a user began in the app and has not finished: at most one for a user.';

create table public.github_connections (
  user_id uuid primary key references auth.users (id) on delete cascade,
  status text not null default 'connected'
    constraint github_connections_status check (status in ('connected', 'needs_sign_in')),
  github_id bigint not null,
  login text not null
    constraint github_connections_login check (login ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$'),
  -- The id of the token in the Vault. The token itself is in no table of ours.
  token_secret uuid not null unique,
  connected_at timestamptz not null default now()
);
comment on table public.github_connections is
  'A user''s connected GitHub account: its name there, and where its token is in the Vault.';

alter table public.github_signins enable row level security;
alter table public.github_connections enable row level security;
revoke all on table public.github_signins, public.github_connections
  from public, anon, authenticated, service_role;
-- The github function works through the functions below, which run with its rights.
grant select, update, delete on table public.github_signins to service_role;
grant select on table public.github_connections to service_role;
grant update (status) on table public.github_connections to service_role;

-- ---------------------------------------------------------------------------------------
-- What goes with a row.

-- A secret goes with the last row that names it: a sign-in that was finished handed its
-- secret to the connection, and that one stays.
create function public.github_secret_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if old.token_secret is not null
     and not exists (select 1 from public.github_connections c where c.token_secret = old.token_secret)
     and not exists (select 1 from public.github_signins s where s.token_secret = old.token_secret) then
    delete from vault.secrets where id = old.token_secret;
  end if;
  return null;
end;
$$;

create trigger github_signins_forget
  after delete or update of token_secret on public.github_signins
  for each row execute function public.github_secret_forget();
create trigger github_connections_forget
  after delete or update of token_secret on public.github_connections
  for each row execute function public.github_secret_forget();

-- The connection is removed or names another account now: what was read from the old one
-- goes, with every labelled trait that stands on it.
create function public.github_items_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'DELETE' or new.github_id is distinct from old.github_id then
    delete from public.traits t
    where t.user_id = old.user_id and t.maker like 'model:%'
      and exists (
        select 1 from public.events e
        where e.user_id = old.user_id and e.site = 'github' and e.id = any (t.evidence));
    delete from public.events e where e.user_id = old.user_id and e.site = 'github';
  end if;
  return null;
end;
$$;

create trigger github_connections_items_forget
  after delete or update of github_id on public.github_connections
  for each row execute function public.github_items_forget();

-- ---------------------------------------------------------------------------------------
-- The app's side.

create function public.app_github_begin(p_return_to text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_state text := public.google_random_hex();
begin
  -- A token outlives its account for a while.
  if v_user is null or not exists (select 1 from auth.users u where u.id = v_user) then
    raise exception 'sign in first';
  end if;
  if not public.github_is_app_address(p_return_to) then
    raise exception 'the return address is not the app''s';
  end if;
  -- Sign-ins nobody finished are cleared away as new ones begin, and one at a time is
  -- open for a user.
  delete from public.github_signins where created_at < now() - interval '1 hour' or user_id = v_user;
  insert into public.github_signins (user_id, state, return_to, verifier)
  values (v_user, v_state, p_return_to, public.google_random_hex());
  return jsonb_build_object('state', v_state);
end;
$$;

create function public.app_github_finish(p_code text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_signin public.github_signins%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  -- The caller's own sign-in and no other. One try: whatever comes of it, the sign-in ends,
  -- and with a wrong or late code its token goes too.
  select * into v_signin from public.github_signins s where s.user_id = v_user for update;
  if not found or v_signin.answered_at is null
     or v_signin.answered_at < now() - interval '10 minutes'
     or p_code is null or p_code !~ '^[0-9a-f]{64}$'
     or v_signin.link_code_hash <> public.google_code_hash(p_code) then
    delete from public.github_signins where user_id = v_user;
    return jsonb_build_object('connected', false);
  end if;
  insert into public.github_connections (user_id, github_id, login, token_secret)
  values (v_user, v_signin.github_id, v_signin.login, v_signin.token_secret)
  on conflict (user_id) do update
    set status = 'connected', github_id = excluded.github_id, login = excluded.login,
        token_secret = excluded.token_secret, connected_at = now();
  delete from public.github_signins where user_id = v_user;
  return jsonb_build_object('connected', true);
end;
$$;

-- ---------------------------------------------------------------------------------------
-- The github function's side. Service role only.

create function public.github_signin_peek(p_state text)
returns jsonb
language plpgsql stable security invoker set search_path = ''
as $$
declare
  v_signin public.github_signins%rowtype;
begin
  select * into v_signin from public.github_signins s
  where s.state = p_state and s.answered_at is null
    and s.created_at > now() - interval '10 minutes';
  if not found then
    raise exception 'this sign-in is not waiting';
  end if;
  return jsonb_build_object(
    'return_to', v_signin.return_to,
    'challenge', public.google_challenge(v_signin.verifier), 'verifier', v_signin.verifier);
end;
$$;

create function public.github_signin_answer(p_state text, p_id bigint, p_login text, p_token text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_user uuid;
  v_code text := public.google_random_hex();
begin
  select s.user_id into v_user from public.github_signins s
  where s.state = p_state and s.answered_at is null
    and s.created_at > now() - interval '10 minutes'
  for update;
  if v_user is null then
    raise exception 'this sign-in is not waiting';
  end if;
  if p_id is null or p_id < 1 or p_login is null or p_login !~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$' then
    raise exception 'GitHub named no account';
  end if;
  if p_token is null or char_length(p_token) not between 20 and 2000 or p_token !~ '^[!-~]+$' then
    raise exception 'GitHub gave no token';
  end if;
  update public.github_signins
  set answered_at = now(), link_code_hash = public.google_code_hash(v_code),
      github_id = p_id, login = p_login,
      token_secret = vault.create_secret(
        p_token, 'persona-github-' || gen_random_uuid()::text, 'Persona: a GitHub token that can read what is public')
  where user_id = v_user;
  -- The link code leaves in this reply and is kept nowhere: only its hash is.
  return jsonb_build_object('link_code', v_code);
end;
$$;

-- The user said no at GitHub, or GitHub answered with an error: the sign-in is over.
create function public.github_signin_refused(p_state text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
begin
  delete from public.github_signins s where s.state = p_state and s.answered_at is null;
  return jsonb_build_object('ended', true);
end;
$$;

-- The one place a token is read back, for a connected account only. token_secret names the
-- connection it is of: a read is kept only for that one.
create function public.github_token(p_user_id uuid)
returns jsonb
language plpgsql stable security invoker set search_path = ''
as $$
declare
  v_reply jsonb;
begin
  select jsonb_build_object('token', d.decrypted_secret, 'token_secret', c.token_secret) into v_reply
  from public.github_connections c
  join vault.decrypted_secrets d on d.id = c.token_secret
  where c.user_id = p_user_id and c.status = 'connected';
  if v_reply is null then
    raise exception 'GitHub is not connected for this user';
  end if;
  return v_reply;
end;
$$;

-- GitHub no longer takes this token: the user took Persona's access away.
create function public.github_token_refused(p_user_id uuid, p_token_secret uuid)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
begin
  update public.github_connections set status = 'needs_sign_in'
  where user_id = p_user_id and token_secret = p_token_secret;
  return jsonb_build_object('marked', found);
end;
$$;

-- One event for a project starred, and one for a project made.
create unique index events_github_once
  on public.events (user_id, item_ref)
  where site = 'github';

-- Bring the line github up to what one read saw. p_items is a list of {ref, name, at}: ref is
-- star:<id> or repo:<id>. p_stars_from and p_repos_from are the oldest moment the read
-- reached in each of the two lists, and null when it saw the whole list.
create function public.github_items_keep(
  p_user_id uuid, p_token_secret uuid, p_items jsonb,
  p_stars_from timestamptz default null, p_repos_from timestamptz default null
)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_new integer;
begin
  if p_items is null or jsonb_typeof(p_items) <> 'array' or jsonb_array_length(p_items) > 1000 then
    raise exception 'items must be a list of 1000 at most';
  end if;
  if exists (
    select 1 from jsonb_array_elements(p_items) i
    where jsonb_typeof(i) <> 'object' or coalesce(i->>'ref', '') !~ '^(star|repo):[0-9]{1,20}$'
       or char_length(btrim(coalesce(i->>'name', ''))) not between 1 and 500 or i->>'at' is null
  ) then
    raise exception 'an item is not valid';
  end if;
  -- The connection has to be the one the read was made with. The row is locked, so the
  -- account cannot change under a read that is being kept.
  perform 1 from public.github_connections c
  where c.user_id = p_user_id and c.status = 'connected' and c.token_secret = p_token_secret
  for no key update;
  if not found then
    raise exception 'this is not the connection GitHub was read with';
  end if;

  delete from public.events e
  where e.user_id = p_user_id and e.site = 'github'
    and e.occurred_at >= coalesce(
      case when e.item_ref like 'star:%' then p_stars_from else p_repos_from end, '-infinity')
    and not exists (select 1 from jsonb_array_elements(p_items) i where i->>'ref' = e.item_ref);
  insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)
  select p_user_id, 'github', 'api', 'saved', (i->>'at')::timestamptz, i->>'ref',
         jsonb_build_object('name', btrim(i->>'name'))
  from jsonb_array_elements(p_items) i
  on conflict do nothing;
  get diagnostics v_new = row_count;
  return jsonb_build_object('new', v_new);
end;
$$;

-- ---------------------------------------------------------------------------------------
-- Who may run what.

revoke all on function public.app_github_begin(text) from public, anon;
revoke all on function public.app_github_finish(text) from public, anon;
grant execute on function public.app_github_begin(text) to authenticated;
grant execute on function public.app_github_finish(text) to authenticated;

revoke all on function public.github_signin_peek(text) from public, anon, authenticated;
revoke all on function public.github_signin_answer(text, bigint, text, text) from public, anon, authenticated;
revoke all on function public.github_signin_refused(text) from public, anon, authenticated;
revoke all on function public.github_token(uuid) from public, anon, authenticated;
revoke all on function public.github_token_refused(uuid, uuid) from public, anon, authenticated;
revoke all on function public.github_items_keep(uuid, uuid, jsonb, timestamptz, timestamptz) from public, anon, authenticated;
revoke all on function public.github_is_app_address(text) from public, anon, authenticated;
grant execute on function public.github_signin_peek(text) to service_role;
grant execute on function public.github_signin_answer(text, bigint, text, text) to service_role;
grant execute on function public.github_signin_refused(text) to service_role;
grant execute on function public.github_token(uuid) to service_role;
grant execute on function public.github_token_refused(uuid, uuid) to service_role;
grant execute on function public.github_items_keep(uuid, uuid, jsonb, timestamptz, timestamptz) to service_role;
-- The return-address check is part of a column's constraint, so whoever writes a row runs it.
grant execute on function public.github_is_app_address(text) to service_role;
revoke all on function public.github_secret_forget() from public, anon, authenticated, service_role;
revoke all on function public.github_items_forget() from public, anon, authenticated, service_role;

-- ---------------------------------------------------------------------------------------
-- What is already there, amended in place. create or replace keeps owner and grants.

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

-- The trait maker is told that such an item is from GitHub.
select pg_temp.amend('public.persona_words(uuid)',
  $a$select e.id, e.occurred_at, 'saved', $a$,
  $b$select e.id, e.occurred_at, case when e.site = 'github' then 'github' else 'saved' end, $b$);

-- The app is told whether GitHub is connected, and the account's name there. Never a token.
select pg_temp.amend('public.app_state()',
  $a$'bank', coalesce(($a$,
  $b$'github', coalesce((
      select jsonb_build_object('status', h.status, 'login', h.login)
      from public.github_connections h where h.user_id = v_user), jsonb_build_object('status', 'not_connected')),
    'bank', coalesce(($b$);

-- One read more in a dream, before the traits.
alter table public.dream_reads drop constraint dream_reads_name;
alter table public.dream_reads add constraint dream_reads_name
  check (name in ('calendar', 'mail', 'bank', 'github', 'traits'));
select pg_temp.amend(f, $a$array['calendar', 'mail', 'bank', 'traits']$a$, $b$array['calendar', 'mail', 'bank', 'github', 'traits']$b$)
from unnest(array['public.pickup_claim(text[])', 'public.dream_reads_of(uuid)']::regprocedure[]) f;

-- Counted apart from what sites gave, in a dream and in all.
select pg_temp.amend(f, $a$('gmail', 'plaid', 'plaid_sandbox', 'chat'$a$, $b$('github', 'gmail', 'plaid', 'plaid_sandbox', 'chat'$b$)
from unnest(array['public.dream_kept(uuid)', 'public.chat_context(uuid)']::regprocedure[]) f;
select pg_temp.amend('public.dream_kept(uuid)',
  $a$'site_items', ($a$,
  $b$'github_items', (
      select count(*) from public.events e
      where e.user_id = d.user_id and e.site = 'github'
        and e.captured_at >= d.began and e.captured_at < d.until),
    'site_items', ($b$);
select pg_temp.amend('public.chat_context(uuid)',
  $a$'items_from_sites', ($a$,
  $b$'github_items', (
        select count(*) from public.events e where e.user_id = p_user_id and e.site = 'github'),
      'items_from_sites', ($b$);
select pg_temp.amend('public.chat_context(uuid)',
  $a$'bank', exists ($a$,
  $b$'github', exists (
        select 1 from public.github_connections h
        where h.user_id = p_user_id and h.status = 'connected'),
      'bank', exists ($b$);

drop function pg_temp.amend(regprocedure, text, text);
