-- Step AY: the bank's transactions are read rightly, and a bank is let go at Plaid.
--
-- Comes after step AX (PENDING_step_ax_plaid_finish.sql) and builds on it.
--
-- 1. The same purchase is one event. An event was named by Plaid's transaction id. Plaid
--    gives a bank that is connected again a new Item, and every transaction of it a new
--    id, so each purchase was stored a second time. Now plaid_transactions says which
--    transactions name an event. A transaction of a bank that is the same purchase as
--    one already kept from another connection of that bank (same bank name, same moment,
--    amount, currency and merchant) names the event that is there. A second purchase
--    that looks the same is never taken for the first: an event is named only once by
--    one connection, so two transactions of one connection are two events.
-- 2. What Plaid says was changed or removed is kept (plaid_events_keep). A changed
--    transaction changes its event in place. A removed one takes its event with it, once
--    no other connection names the event. A transaction is looked up for the connection
--    that sent it: what one bank says never changes or removes another bank's event.
--    Rule 13: a trait is stored with the ids of the events behind it. A trait names 200
--    events at most and counts them all, so one can count an event it does not name.
--    So when a real bank's event goes, the user's traits of every maker that can count a
--    bank purchase go with it: the buying traits (sql:buying_v1) and the labelled ones
--    (model:...). The calendar's traits go with the calendar's events the same way (step
--    AH). The next traits run makes them again. The same when an event's merchant
--    changes: that is the word its label was made from, so the label goes too. The
--    traits counted from searches (sql:behaviour_v1) and from the calendar count no
--    purchase and stay. A changed amount, category or time leaves labels and traits as
--    they are. The test bank's events are in no trait, so nothing goes with them.
-- 3. A bank that goes from Persona is removed at Plaid. Until now its token was deleted
--    from the Vault and the Item stayed at Plaid, valid and billed. Now the token stays
--    in the Vault and its secret's id is queued in plaid_item_removals. The plaid
--    function works the queue (op forget): it tells Plaid /item/remove, and then the
--    secret and the queue's row are deleted (plaid_removal_done). The queue holds the
--    secret's id and a time. Never a token, and nothing of the user.
--    Queued: a bank whose row is deleted (its account was deleted), and a try that ends
--    with a bank nobody attached (never finished, replaced, cleared, or a wrong code).
--    A try nobody finished is cleared after two hours when the queue is read, as it is
--    when anybody begins a try.
--    Not queued: the old token of a bank that got a newer one, and the token of a try
--    for a bank the user has connected already. Both are the same Item as a bank that
--    is connected: removing it at Plaid would end that bank. The token is thrown away.
--
-- Purchases that are stored twice today stay as they are: nothing is deleted here.

-- ---------------------------------------------------------------------------------------
-- 1 and 2: which transactions name an event.

create table public.plaid_transactions (
  user_id uuid not null references auth.users (id) on delete cascade,
  -- The line the event is on. The test bank's transactions never name a real bank's event.
  site text not null check (site in ('plaid', 'plaid_sandbox')),
  transaction_id text not null check (char_length(transaction_id) between 1 and 100),
  -- The connection the transaction came from, and the bank's name as Plaid gave it then.
  item_id text not null,
  institution text,
  event_id uuid not null references public.events (id) on delete cascade,
  -- An id is one connection's own: what another connection sends under it is another row.
  primary key (user_id, site, item_id, transaction_id)
);
comment on table public.plaid_transactions is
  'Which Plaid transactions name an event. Ids only: nothing of an account.';
create index plaid_transactions_event on public.plaid_transactions (event_id);

alter table public.plaid_transactions enable row level security;
revoke all on table public.plaid_transactions from public, anon, authenticated, service_role;
grant select, insert, update, delete on table public.plaid_transactions to service_role;

-- What was kept before this step, for a user with one bank: the bank it came from is
-- known. With more than one it is not, and those events are taken up as their
-- transactions come again (plaid_event_of).
insert into public.plaid_transactions (user_id, site, transaction_id, item_id, institution, event_id)
select e.user_id, e.site, e.item_ref, i.item_id, i.institution, e.id
from public.events e
join public.plaid_items i on i.user_id = e.user_id
where e.site in ('plaid', 'plaid_sandbox') and e.collector = 'api' and e.type = 'purchased'
  and (select count(*) from public.plaid_items x where x.user_id = e.user_id) = 1
on conflict do nothing;

-- The event a transaction of one connection names. Another connection's transaction
-- with the same id is not this one. An event kept before this step that no connection
-- names yet is found by the id it was stored under: whose it is, is not known.
create function public.plaid_event_of(p_user_id uuid, p_site text, p_item_id text, p_transaction_id text)
returns uuid
language sql stable security invoker set search_path = ''
as $$
  select coalesce(
    (select t.event_id from public.plaid_transactions t
     where t.user_id = p_user_id and t.site = p_site and t.item_id = p_item_id
       and t.transaction_id = p_transaction_id),
    (select e.id from public.events e
     where e.user_id = p_user_id and e.site = p_site and e.type = 'purchased'
       and e.collector = 'api' and e.item_ref = p_transaction_id
       and not exists (select 1 from public.plaid_transactions t where t.event_id = e.id)
     order by e.captured_at, e.id limit 1));
$$;

-- One read of a bank: what was bought, as the plaid function wrote it (an event's
-- item_ref is the transaction's id), and the ids of the transactions that are gone.
-- Counts come back. 500 of each at most, as ingest_events takes.
create function public.plaid_events_keep(
  p_user_id uuid, p_site text, p_item_id text, p_events jsonb, p_removed jsonb)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_institution text;
  e record;
  v_ref text;
  v_event uuid;
  v_merchant text;
  -- Whether the user's traits that count bank purchases no longer hold.
  v_stale boolean := false;
  v_new integer := 0;
  v_changed integer := 0;
  v_removed integer := 0;
begin
  -- Plaid's two lines and no other. Which of the two is the plaid function's to say.
  if p_site is null or p_site not in ('plaid', 'plaid_sandbox') then
    raise exception 'not one of Plaid''s lines';
  end if;
  if jsonb_typeof(p_events) is distinct from 'array' or jsonb_typeof(p_removed) is distinct from 'array'
     or jsonb_array_length(p_events) > 500 or jsonb_array_length(p_removed) > 500 then
    raise exception 'events and removed must be lists of at most 500';
  end if;
  -- One read at a time for a user: two at once would each keep the other's purchase.
  perform pg_advisory_xact_lock(hashtextextended('plaid_events_keep:' || p_user_id::text, 0));
  select i.institution into v_institution
  from public.plaid_items i where i.user_id = p_user_id and i.item_id = p_item_id;
  if not found then
    raise exception 'this bank is not connected';
  end if;

  for e in
    select x.occurred_at, x.item_ref, x.merchant, x.category, round(x.amount, 2) as amount,
           x.currency, coalesce(x.payload, '{}'::jsonb) as payload, x.raw_ref
    from jsonb_to_recordset(p_events) as x(
      occurred_at timestamptz, item_ref text, merchant text, category text,
      amount numeric, currency text, payload jsonb, raw_ref text)
  loop
    if e.item_ref is null or e.occurred_at is null then
      raise exception 'a transaction has no id or no time';
    end if;
    v_event := public.plaid_event_of(p_user_id, p_site, p_item_id, e.item_ref);

    if v_event is not null then
      -- Known. One from before this step is taken up, and the event is brought up to date.
      insert into public.plaid_transactions (user_id, site, transaction_id, item_id, institution, event_id)
      values (p_user_id, p_site, e.item_ref, p_item_id, v_institution, v_event)
      on conflict (user_id, site, item_id, transaction_id) do nothing;
      select ev.merchant into v_merchant from public.events ev where ev.id = v_event;
      update public.events ev
      set occurred_at = e.occurred_at, merchant = e.merchant, category = e.category,
          amount = e.amount, currency = e.currency, payload = e.payload
      where ev.id = v_event
        and (ev.occurred_at is distinct from e.occurred_at or ev.merchant is distinct from e.merchant
          or ev.category is distinct from e.category or ev.amount is distinct from e.amount
          or ev.currency::text is distinct from e.currency or ev.payload is distinct from e.payload);
      if found then
        v_changed := v_changed + 1;
        if v_merchant is distinct from e.merchant then
          -- The word the label was made from is another now. The label goes, and the
          -- traits that count the purchase with it (below).
          delete from public.event_labels l where l.event_id = v_event;
          v_stale := true;
        end if;
      end if;
      continue;
    end if;

    -- New to this connection. The same purchase may be kept already, from another
    -- connection of the same bank. An event this connection names already is never
    -- taken: that one is another purchase.
    select ev.id into v_event
    from public.events ev
    where ev.user_id = p_user_id and ev.site = p_site and ev.collector = 'api' and ev.type = 'purchased'
      and ev.occurred_at = e.occurred_at and ev.amount = e.amount
      and ev.currency::text is not distinct from e.currency
      and ev.merchant is not distinct from e.merchant
      and exists (
        select 1 from public.plaid_transactions t
        where t.event_id = ev.id and t.item_id <> p_item_id and t.institution = v_institution)
      and not exists (
        select 1 from public.plaid_transactions t
        where t.event_id = ev.id and t.item_id = p_item_id)
    order by ev.captured_at, ev.id
    limit 1;
    if v_event is null then
      insert into public.events (
        user_id, site, run_id, collector, type, occurred_at, item_ref,
        merchant, category, amount, currency, payload, raw_ref)
      values (
        p_user_id, p_site, null, 'api', 'purchased', e.occurred_at, e.item_ref,
        e.merchant, e.category, e.amount, e.currency, e.payload, e.raw_ref)
      on conflict on constraint events_no_duplicates do nothing
      returning id into v_event;
      -- Another connection's event is stored under this id at this moment. It is left
      -- as it is, and this transaction is not kept.
      continue when v_event is null;
      v_new := v_new + 1;
    end if;
    insert into public.plaid_transactions (user_id, site, transaction_id, item_id, institution, event_id)
    values (p_user_id, p_site, e.item_ref, p_item_id, v_institution, v_event);
  end loop;

  for v_ref in select r from jsonb_array_elements_text(p_removed) r loop
    v_event := public.plaid_event_of(p_user_id, p_site, p_item_id, v_ref);
    continue when v_event is null;
    delete from public.plaid_transactions t
    where t.user_id = p_user_id and t.site = p_site and t.item_id = p_item_id and t.transaction_id = v_ref;
    -- The purchase stays while another connection of the bank still names it.
    if not exists (select 1 from public.plaid_transactions t where t.event_id = v_event) then
      -- Its labels go with the event, and the traits that count it (below).
      delete from public.events ev where ev.id = v_event;
      v_stale := true;
      v_removed := v_removed + 1;
    end if;
  end loop;

  -- Rule 13. A trait names 200 events at most and counts them all, so a trait can count
  -- an event it does not name. Every trait of the user that can count a bank purchase
  -- goes: the buying traits and the labelled ones. The next traits run makes them again.
  -- A practice line's events are in no trait.
  if v_stale and not exists (select 1 from public.site_registry s where s.site = p_site and s.practice) then
    delete from public.traits t
    where t.user_id = p_user_id and (t.maker = 'sql:buying_v1' or t.maker like 'model:%');
  end if;

  return jsonb_build_object('inserted', v_new, 'changed', v_changed, 'removed', v_removed);
end;
$$;

-- ---------------------------------------------------------------------------------------
-- 3: Items that Plaid has to be told to remove.

create table public.plaid_item_removals (
  id bigint generated always as identity primary key,
  -- The id of the access token's secret in the Vault. The token is nowhere else.
  token_secret uuid not null unique,
  requested_at timestamptz not null default now()
);
comment on table public.plaid_item_removals is
  'Plaid Items to remove at Plaid because their bank is gone from Persona. The Vault secret''s id only: no token and no user id.';
alter table public.plaid_item_removals enable row level security;
revoke all on table public.plaid_item_removals from public, anon, authenticated, service_role;
-- Rows are added only by the two triggers below and taken out only by
-- plaid_removal_done. The plaid function reads them.
grant select on table public.plaid_item_removals to service_role;

-- A bank's row goes (step AE). As before, except that a deleted bank's token is not
-- thrown away: it waits in the Vault until Plaid was told.
create or replace function public.plaid_secret_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  if tg_op = 'DELETE' then
    insert into public.plaid_item_removals (token_secret) values (old.token_secret)
    on conflict (token_secret) do nothing;
  elsif old.token_secret is distinct from new.token_secret then
    -- The same bank with a newer token. The Item stays at Plaid: only the old token goes.
    delete from vault.secrets where id = old.token_secret;
  end if;
  return null;
end;
$$;

-- A try's row goes (step AX). As before, except that the token of a bank nobody
-- attached is not thrown away: its Item is still valid at Plaid, and it waits in the
-- Vault until Plaid was told.
create or replace function public.plaid_link_secret_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  -- A try that was finished handed its secret to the bank: that one stays.
  if old.token_secret is null
     or (tg_op = 'UPDATE' and new.token_secret is not distinct from old.token_secret)
     or exists (select 1 from public.plaid_items i where i.token_secret = old.token_secret) then
    return null;
  end if;
  if exists (select 1 from public.plaid_items i where i.user_id = old.user_id and i.item_id = old.item_id) then
    -- The try's bank is one the user has connected: the same Item. Telling Plaid to
    -- remove it would end the bank that is connected. Only this token goes.
    delete from vault.secrets where id = old.token_secret;
  else
    insert into public.plaid_item_removals (token_secret) values (old.token_secret)
    on conflict (token_secret) do nothing;
  end if;
  return null;
end;
$$;

-- What the plaid function needs to tell Plaid: the oldest 50 that are queued, each with
-- its token. Only the tokens of the environment the function runs in: a test bank's
-- token means nothing to the real Plaid, and the other way round.
create function public.plaid_removals_held(p_env text)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
begin
  -- Tries nobody finished are cleared away here too, by the line app_plaid_begin has,
  -- so that one with a bank is queued even when nobody begins a try again.
  delete from public.plaid_links where created_at < now() - interval '2 hours';
  return (
    select coalesce(jsonb_agg(jsonb_build_object('id', q.id, 'access_token', q.token) order by q.id), '[]'::jsonb)
    from (
      select r.id, d.decrypted_secret as token
      from public.plaid_item_removals r
      join vault.decrypted_secrets d on d.id = r.token_secret
      where p_env in ('sandbox', 'production')
        and starts_with(d.decrypted_secret, 'access-' || p_env || '-')
      order by r.id
      limit 50
    ) q);
end;
$$;

-- Plaid was told, or no longer knows the Item: the token and the queue's row go.
create function public.plaid_removal_done(p_id bigint)
returns boolean
language plpgsql security definer set search_path = ''
as $$
declare
  v_secret uuid;
begin
  delete from public.plaid_item_removals r where r.id = p_id returning r.token_secret into v_secret;
  if not found then
    return false;
  end if;
  delete from vault.secrets where id = v_secret;
  return true;
end;
$$;

revoke all on function public.plaid_event_of(uuid, text, text, text) from public, anon, authenticated;
revoke all on function public.plaid_events_keep(uuid, text, text, jsonb, jsonb) from public, anon, authenticated;
revoke all on function public.plaid_removals_held(text) from public, anon, authenticated;
revoke all on function public.plaid_removal_done(bigint) from public, anon, authenticated;
grant execute on function public.plaid_event_of(uuid, text, text, text) to service_role;
grant execute on function public.plaid_events_keep(uuid, text, text, jsonb, jsonb) to service_role;
grant execute on function public.plaid_removals_held(text) to service_role;
grant execute on function public.plaid_removal_done(bigint) to service_role;
