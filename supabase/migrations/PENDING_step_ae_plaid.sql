-- Step AE: a bank connected through Plaid.
--
-- The user connects a bank on Plaid's own page (Hosted Link). Persona never sees a bank
-- password. Plaid's access token for the connection is kept only in the Vault, and it is
-- read only by the plaid function, which asks Plaid for the transactions and writes what
-- was bought as events. Nothing of an account (a number, a balance, a name) is kept.
--
-- Deleting an account deletes these rows and the secrets with them. Telling Plaid to
-- forget the connection (/item/remove) is not done from the database.

create table public.plaid_links (
  user_id uuid primary key references auth.users (id) on delete cascade,
  link_token text not null
    check (char_length(link_token) between 10 and 200 and link_token !~ '[[:space:][:cntrl:]]'),
  created_at timestamptz not null default now()
);
comment on table public.plaid_links is
  'The Plaid page a user was last sent to, until its bank is kept. One a user.';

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

-- The page the user is sent to. A new one takes the place of the last.
create function public.plaid_link_begin(p_user_id uuid, p_link_token text)
returns void
language sql security invoker set search_path = ''
as $$
  insert into public.plaid_links (user_id, link_token) values (p_user_id, p_link_token)
  on conflict (user_id) do update set link_token = excluded.link_token, created_at = now();
$$;

-- Plaid keeps what happened on a page for six hours.
create function public.plaid_link_held(p_user_id uuid)
returns text
language sql stable security invoker set search_path = ''
as $$
  select l.link_token from public.plaid_links l
  where l.user_id = p_user_id and l.created_at > now() - interval '6 hours';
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

-- Where the events go. Plaid's test bank has a line of its own, so that made-up spending
-- never stands next to a real account's.
insert into public.site_registry (site, summary) values
  ('plaid', 'Card and bank spending, read through Plaid.'),
  ('plaid_sandbox', 'Plaid''s test bank. Made-up spending, never a real account.')
on conflict (site) do nothing;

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
