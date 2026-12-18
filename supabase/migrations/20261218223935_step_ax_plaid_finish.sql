-- Step AX: a bank lands only in the account of the person who connected it.
--
-- Until now a bank was attached to the user who began the connection as soon as Plaid's
-- page was finished. Somebody could begin as themselves, send the start address to
-- another person, and have that person's bank land in their own Persona account. Now a
-- bank is connected the way Google is (step Z):
--
--  1. The app, signed in as the user, calls app_plaid_begin with its own return address.
--     It gets a state, kept in plaid_links with the user and the address.
--  2. The app opens the plaid function's start address with the state. The function has
--     Plaid make a page and tells Plaid where to send the browser when the page ends: the
--     function's own done address, with a key the function made for this try. The key is
--     kept here only as a hash (plaid_link_begin). The one who began is never told it.
--  3. Plaid's page ends and the browser comes to the done address. The key is taken, once
--     (plaid_link_back). The function asks Plaid what happened on the page, trades the
--     bank for its access token, and hands the token to plaid_link_answer. That puts it
--     in the Vault, keeps its secret's id with the try, and makes a link code: a second
--     random value, used once. The bank is not attached.
--  4. The function sends the browser back to the app's return address with the link code.
--     Never a token.
--  5. The app calls app_plaid_finish with the link code. Only then is the bank attached
--     (plaid_items), and only for the user who began: the code is looked up in that
--     user's own try. A wrong or late code ends the try, and its token goes with it.
--
-- So the link code lands in the app on the phone whose browser finished Plaid's page. In
-- another person's app it finds no try, attaches nothing, and the token is thrown away.
-- As with Google, that holds only while the return address is the app's own
-- (plaid_is_app_address).
--
-- Known and not closed. The key in the done address is made before Plaid's page and
-- rides in it. A forwarded start address is closed: the sender holds only the state,
-- never the key or the link code. But somebody can run the start themselves and forward
-- Plaid's page. If their own copy of that page shows them the done address (NOT CONFIRMED
-- whether Plaid's page reveals it), then whoever reaches the done address first after
-- the other person connects gets the link code. There is one arrival: the key is taken
-- once, and an arrival that comes more than a few seconds before the bank is connected
-- ends the try (the plaid function asks Plaid up to five times, a second apart). The
-- window is wider if the other person closes the tab on Plaid's last screen: their own
-- browser then never arrives. The Google flow has no such race: Google hands its code
-- to the browser that signed in. This needs a founder's word before any outsider or
-- production key.
--
-- What is kept. As before, an access token is in the Vault and in no table of ours. While
-- a try waits for the app, the try names the secret; after the finish the bank does. A
-- secret goes with the try that named it unless a bank took it over.
--
-- Not done here:
--  - Telling Plaid to forget a bank whose try was never finished (/item/remove). The
--    token is unusable by Persona (it is gone) and the bank stays at Plaid.
--  - Clearing unfinished tries on a schedule. They are cleared when anybody begins a
--    try, so one that was answered and never finished keeps its token in the Vault until
--    then.
--
-- A bank that is connected stays connected: plaid_items is not touched. A try that is
-- under way when this is applied ends, and the user taps again.

-- The app's own return address for a bank: the built app's, or Expo Go's on the machine
-- it runs on. The same pattern is in the plaid function and in the app.
create function public.plaid_is_app_address(p_address text)
returns boolean
language sql immutable set search_path = ''
as $$
  select coalesce(
    p_address ~ '^(persona://bank|exp://(127\.0\.0\.1|localhost):[0-9]{2,5}/--/bank)$', false)
$$;

-- Tries begun the old way have no return address and no key: they could never come back.
delete from public.plaid_links;

alter table public.plaid_links
  -- Where the browser is sent at the end: the app's own address, never a web page.
  add column return_to text not null
    constraint plaid_links_return_to check (public.plaid_is_app_address(return_to)),
  -- The hash of the key in the address Plaid sends the browser to when its page ends.
  add column back_key_hash text unique
    constraint plaid_links_back_key_hash check (back_key_hash ~ '^[0-9a-f]{64}$'),
  -- When the browser came back with the key. It is taken once.
  add column back_at timestamptz,
  -- Set by plaid_link_answer, all at once.
  add column answered_at timestamptz,
  add column link_code_hash text,
  add column item_id text
    constraint plaid_links_item_id check (char_length(item_id) between 5 and 100 and item_id !~ '[[:space:][:cntrl:]]'),
  add column institution text
    constraint plaid_links_institution check (char_length(institution) between 1 and 100),
  add column token_secret uuid unique,
  add constraint plaid_links_answer check (
    (answered_at is null and link_code_hash is null and item_id is null and institution is null
       and token_secret is null)
    or (answered_at is not null and link_code_hash is not null and item_id is not null
       and token_secret is not null));
comment on table public.plaid_links is
  'One bank connection a user began in the app and has not finished: at most one for a user.';

-- A secret goes with the try that names it.
create function public.plaid_link_secret_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  -- A try that was finished handed its secret to the bank: that one stays.
  if old.token_secret is not null
     and not exists (select 1 from public.plaid_items i where i.token_secret = old.token_secret) then
    delete from vault.secrets where id = old.token_secret;
  end if;
  return null;
end;
$$;

create trigger plaid_links_forget
  after delete or update of token_secret on public.plaid_links
  for each row execute function public.plaid_link_secret_forget();

-- ---------------------------------------------------------------------------------------
-- The app's side.

drop function public.app_plaid_begin();
create function public.app_plaid_begin(p_return_to text)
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
  if not public.plaid_is_app_address(p_return_to) then
    raise exception 'the return address is not the app''s';
  end if;
  -- Tries nobody finished are cleared away as new ones begin.
  delete from public.plaid_links where created_at < now() - interval '2 hours';
  -- One try at a time for a user: a new one replaces the one before, with its token.
  delete from public.plaid_links where user_id = v_user;
  insert into public.plaid_links (user_id, state, return_to) values (v_user, v_state, p_return_to);
  return jsonb_build_object('state', v_state);
end;
$$;

create function public.app_plaid_finish(p_code text)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_user uuid := (select auth.uid());
  v_link public.plaid_links%rowtype;
begin
  if v_user is null then
    raise exception 'sign in first';
  end if;
  -- The caller's own try and no other: a link code that belongs to somebody else's try
  -- finds nothing here.
  select * into v_link from public.plaid_links l where l.user_id = v_user for update;
  if not found or v_link.answered_at is null
     or v_link.answered_at < now() - interval '10 minutes'
     or p_code is null or p_code !~ '^[0-9a-f]{64}$'
     or v_link.link_code_hash <> public.google_code_hash(p_code) then
    -- One try. A wrong or late code ends it, and its token goes with it.
    delete from public.plaid_links where user_id = v_user;
    return jsonb_build_object('connected', false);
  end if;

  -- Connecting the same bank again puts the new token in place of the old one.
  insert into public.plaid_items (user_id, item_id, token_secret, institution)
  values (v_user, v_link.item_id, v_link.token_secret, v_link.institution)
  on conflict (user_id, item_id) do update
    set token_secret = excluded.token_secret, institution = excluded.institution, connected_at = now();
  delete from public.plaid_links where user_id = v_user;
  return jsonb_build_object('connected', true);
end;
$$;

-- ---------------------------------------------------------------------------------------
-- The plaid function's side. Service role only. plaid_link_peek is as it was.

-- The page Plaid made for the try, and the key of the address the browser comes back to.
-- Kept once: a second page for the same try is not kept, and the function says so.
drop function public.plaid_link_begin(uuid, text);
create function public.plaid_link_begin(p_user_id uuid, p_link_token text, p_key text)
returns boolean
language sql security invoker set search_path = ''
as $$
  with kept as (
    update public.plaid_links
    set link_token = p_link_token, back_key_hash = public.google_code_hash(p_key)
    where user_id = p_user_id and link_token is null and p_key ~ '^[0-9a-f]{64}$'
    returning 1
  )
  select exists (select 1 from kept);
$$;

-- The browser came back from Plaid's page with the key. The key is taken once: whoever
-- comes with it a second time finds nothing. Plaid's page lives half an hour.
create function public.plaid_link_back(p_key text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_link public.plaid_links%rowtype;
begin
  update public.plaid_links l set back_at = now()
  where l.back_key_hash = public.google_code_hash(p_key) and l.back_at is null
    and l.link_token is not null and l.created_at > now() - interval '1 hour'
  returning * into v_link;
  if not found then
    raise exception 'this try is not waiting';
  end if;
  return jsonb_build_object('link_token', v_link.link_token, 'return_to', v_link.return_to);
end;
$$;

-- The bank that was connected on the page: its token goes into the Vault and waits there
-- for the app. Nothing is attached.
create function public.plaid_link_answer(p_key text, p_item_id text, p_access_token text, p_institution text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_link public.plaid_links%rowtype;
  v_code text := public.google_random_hex();
  v_secret uuid;
  v_name text := nullif(btrim(left(regexp_replace(coalesce(p_institution, ''), '[[:cntrl:]]', '', 'g'), 100)), '');
begin
  select * into v_link from public.plaid_links l
  where l.back_key_hash = public.google_code_hash(p_key) for update;
  if not found or v_link.back_at is null or v_link.answered_at is not null then
    raise exception 'this try is not waiting';
  end if;
  if p_item_id is null or char_length(p_item_id) not between 5 and 100
     or p_item_id ~ '[[:space:][:cntrl:]]' then
    raise exception 'Plaid named no bank';
  end if;
  if p_access_token is null or char_length(p_access_token) not between 20 and 500
     or p_access_token ~ '[[:space:][:cntrl:]]' then
    raise exception 'Plaid gave no access token';
  end if;
  v_secret := vault.create_secret(
    p_access_token, 'persona-plaid-' || gen_random_uuid()::text, 'Persona: a Plaid access token');
  update public.plaid_links
  set answered_at = now(),
      link_code_hash = public.google_code_hash(v_code),
      item_id = p_item_id,
      institution = v_name,
      token_secret = v_secret
  where user_id = v_link.user_id;
  -- The link code leaves in this reply and is kept nowhere: only its hash is.
  return jsonb_build_object('return_to', v_link.return_to, 'link_code', v_code);
end;
$$;

-- The page ended with no bank, or the bank could not be kept: the try is over. One that
-- was answered is not ended this way: its token waits for the app.
create function public.plaid_link_refused(p_key text)
returns void
language sql security invoker set search_path = ''
as $$
  delete from public.plaid_links l
  where l.back_key_hash = public.google_code_hash(p_key) and l.answered_at is null;
$$;

-- What attached a bank with no word from the app is gone.
drop function public.plaid_link_user(text);
drop function public.plaid_link_held(uuid);
drop function public.plaid_item_keep(uuid, text, text, text);

revoke all on function public.app_plaid_begin(text) from public, anon;
revoke all on function public.app_plaid_finish(text) from public, anon;
grant execute on function public.app_plaid_begin(text) to authenticated;
grant execute on function public.app_plaid_finish(text) to authenticated;

revoke all on function public.plaid_link_begin(uuid, text, text) from public, anon, authenticated;
revoke all on function public.plaid_link_back(text) from public, anon, authenticated;
revoke all on function public.plaid_link_answer(text, text, text, text) from public, anon, authenticated;
revoke all on function public.plaid_link_refused(text) from public, anon, authenticated;
grant execute on function public.plaid_link_begin(uuid, text, text) to service_role;
grant execute on function public.plaid_link_back(text) to service_role;
grant execute on function public.plaid_link_answer(text, text, text, text) to service_role;
grant execute on function public.plaid_link_refused(text) to service_role;

revoke all on function public.plaid_link_secret_forget() from public, anon, authenticated, service_role;
-- The return-address check is part of a column's constraint, so whoever writes a try's
-- row runs it.
revoke all on function public.plaid_is_app_address(text) from public, anon, authenticated;
grant execute on function public.plaid_is_app_address(text) to service_role;
