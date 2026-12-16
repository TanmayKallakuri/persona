-- Step AE: a bank connected through Plaid.
--
-- The user connects a bank on Plaid's own page (Hosted Link). Persona never sees a bank
-- password. The app begins it as the signed-in user (app_plaid_begin) and opens the plaid
-- function's start address in the system browser, as it does for Google. Plaid's access
-- token for the connection is kept only in the Vault, and it is read only by the plaid
-- function, which asks Plaid for the transactions and writes what was bought as events.
-- Nothing of an account (a number, a balance, a holder's name) is kept.
--
-- Deleting an account deletes these rows and the secrets with them. Telling Plaid to
-- forget the connection (/item/remove) is not done from the database.

create table public.plaid_links (
  user_id uuid primary key references auth.users (id) on delete cascade,
  -- Names this try in the start address. Used once: for the page Plaid makes.
  state text not null unique check (state ~ '^[0-9a-f]{64}$'),
  link_token text unique
    check (char_length(link_token) between 10 and 200 and link_token !~ '[[:space:][:cntrl:]]'),
  created_at timestamptz not null default now()
);
comment on table public.plaid_links is
  'A bank connection a user began, until its bank is kept: the state of the start address, then the Plaid page. One a user.';

create table public.plaid_items (
  user_id uuid not null references auth.users (id) on delete cascade,
  item_id text not null
    check (char_length(item_id) between 5 and 100 and item_id !~ '[[:space:][:cntrl:]]'),
  token_secret uuid not null unique,
  institution text check (char_length(institution) between 1 and 100),
  sync_cursor text check (char_length(sync_cursor) between 1 and 400),
  connected_at timestamptz not null default now(),
  synced_at timestamptz,
  primary key (user_id, item_id)
);
comment on table public.plaid_items is
  'A bank a user connected through Plaid. The access token is in the Vault, named by token_secret.';

alter table public.plaid_links enable row level security;
alter table public.plaid_items enable row level security;
revoke all on table public.plaid_links, public.plaid_items
  from public, anon, authenticated, service_role;
grant select, insert, update, delete on table public.plaid_links, public.plaid_items to service_role;

-- A secret goes with the row that names it.
create function public.plaid_secret_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'DELETE' or old.token_secret is distinct from new.token_secret then
    delete from vault.secrets where id = old.token_secret;
  end if;
  return null;
end;
$$;

create trigger plaid_items_forget
  after delete or update of token_secret on public.plaid_items
  for each row execute function public.plaid_secret_forget();

-- The app begins a bank connection, as the signed-in user. A new try takes the place of
-- the last. The state names it in the start address the app opens.
create function public.app_plaid_begin()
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
  insert into public.plaid_links (user_id, state) values (v_user, v_state)
  on conflict (user_id) do update set state = excluded.state, link_token = null, created_at = now();
  return jsonb_build_object('state', v_state);
end;
$$;

-- Whose try a state names: for half an hour, and until Plaid's page was made for it.
create function public.plaid_link_peek(p_state text)
returns uuid
language sql stable security invoker set search_path = ''
as $$
  select l.user_id from public.plaid_links l
  where l.state = p_state and l.link_token is null and l.created_at > now() - interval '30 minutes';
$$;

-- The page Plaid made for the try.
create function public.plaid_link_begin(p_user_id uuid, p_link_token text)
returns void
language sql security invoker set search_path = ''
as $$
  update public.plaid_links set link_token = p_link_token where user_id = p_user_id and link_token is null;
$$;

-- Whose page a link token is. Plaid keeps what happened on a page for six hours.
create function public.plaid_link_user(p_link_token text)
returns uuid
language sql stable security invoker set search_path = ''
as $$
  select l.user_id from public.plaid_links l
  where l.link_token = p_link_token and l.created_at > now() - interval '6 hours';
$$;

-- The page a user's try is on, if it has one.
create function public.plaid_link_held(p_user_id uuid)
returns text
language sql stable security invoker set search_path = ''
as $$
  select l.link_token from public.plaid_links l
  where l.user_id = p_user_id and l.link_token is not null and l.created_at > now() - interval '6 hours';
$$;

-- A bank the user connected: its token goes into the Vault. Connecting the same bank
-- again puts the new token in place of the old one.
create function public.plaid_item_keep(p_user_id uuid, p_item_id text, p_access_token text, p_institution text)
returns void
language plpgsql security invoker set search_path = ''
as $$
declare
  v_secret uuid;
  v_name text := nullif(btrim(left(regexp_replace(coalesce(p_institution, ''), '[[:cntrl:]]', '', 'g'), 100)), '');
begin
  if p_access_token is null or char_length(p_access_token) not between 20 and 500
     or p_access_token ~ '[[:space:][:cntrl:]]' then
    raise exception 'Plaid gave no access token';
  end if;
  v_secret := vault.create_secret(
    p_access_token, 'persona-plaid-' || gen_random_uuid()::text, 'Persona: a Plaid access token');
  insert into public.plaid_items (user_id, item_id, token_secret, institution)
  values (p_user_id, p_item_id, v_secret, v_name)
  on conflict (user_id, item_id) do update
    set token_secret = excluded.token_secret, institution = excluded.institution, connected_at = now();
  delete from public.plaid_links where user_id = p_user_id;
end;
$$;

-- What the plaid function needs for a read: each bank's token and where the last read ended.
create function public.plaid_items_held(p_user_id uuid)
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select coalesce(jsonb_agg(jsonb_build_object(
    'item_id', i.item_id, 'access_token', d.decrypted_secret, 'cursor', i.sync_cursor)
    order by i.connected_at), '[]'::jsonb)
  from public.plaid_items i
  join vault.decrypted_secrets d on d.id = i.token_secret
  where i.user_id = p_user_id;
$$;

-- Where a read ended. Plaid gives an empty cursor while it has nothing yet: the old one stays.
create function public.plaid_synced(p_user_id uuid, p_item_id text, p_cursor text)
returns void
language sql security invoker set search_path = ''
as $$
  update public.plaid_items
  set sync_cursor = coalesce(nullif(p_cursor, ''), sync_cursor), synced_at = now()
  where user_id = p_user_id and item_id = p_item_id;
$$;

-- The app's state, as before, with the bank.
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

-- Where the events go. Plaid's test bank has a line of its own, so that made-up spending
-- never stands next to a real account's.
insert into public.site_registry (site, summary) values
  ('plaid', 'Card and bank spending, read through Plaid.'),
  ('plaid_sandbox', 'Plaid''s test bank. Made-up spending, never a real account.')
on conflict (site) do nothing;

revoke all on function public.app_plaid_begin() from public, anon;
grant execute on function public.app_plaid_begin() to authenticated;
revoke all on function public.plaid_link_peek(text) from public, anon, authenticated;
revoke all on function public.plaid_link_user(text) from public, anon, authenticated;
grant execute on function public.plaid_link_peek(text) to service_role;
grant execute on function public.plaid_link_user(text) to service_role;
revoke all on function public.plaid_link_begin(uuid, text) from public, anon, authenticated;
revoke all on function public.plaid_link_held(uuid) from public, anon, authenticated;
revoke all on function public.plaid_item_keep(uuid, text, text, text) from public, anon, authenticated;
revoke all on function public.plaid_items_held(uuid) from public, anon, authenticated;
revoke all on function public.plaid_synced(uuid, text, text) from public, anon, authenticated;
grant execute on function public.plaid_link_begin(uuid, text) to service_role;
grant execute on function public.plaid_link_held(uuid) to service_role;
grant execute on function public.plaid_item_keep(uuid, text, text, text) to service_role;
grant execute on function public.plaid_items_held(uuid) to service_role;
grant execute on function public.plaid_synced(uuid, text, text) to service_role;
revoke all on function public.plaid_secret_forget() from public, anon, authenticated, service_role;
