-- Step AO: what was bought with a card goes into the persona.
--
-- A bank purchase has no item name: the bank knows where the money went, not what was
-- bought. persona_purchases kept only purchases with payload.name, so every bank purchase
-- was left out of the labelling and of every trait. Now a bank purchase with no item name
-- is named by its merchant.
--
-- A bank that gives only the day of a purchase has it stored at midnight UTC. That is a
-- day and not a time, so it is not counted as a time of day.
--
-- Nothing else changes: the test bank stays a practice site and stays out, and a purchase
-- from any other source still needs its item name.

create or replace function public.persona_purchases(p_user_id uuid)
returns table (id uuid, occurred_at timestamptz, name text, has_time boolean)
language sql stable security invoker set search_path = ''
as $$
  select p.id, p.occurred_at, p.name, p.has_time
  from (
    select e.id, e.occurred_at, e.site,
      case
        when jsonb_typeof(e.payload->'name') = 'string' and btrim(e.payload->>'name') <> ''
          then btrim(e.payload->>'name')
        when e.site in ('plaid', 'plaid_sandbox') then btrim(coalesce(e.merchant, ''))
        else ''
      end as name,
      case
        -- The session reader stores an order's date at midnight UTC.
        when e.collector = 'session' then false
        when e.site in ('plaid', 'plaid_sandbox')
          then (e.occurred_at at time zone 'UTC')::time <> time '00:00'
        else true
      end as has_time
    from public.events e
    where e.user_id = p_user_id and e.type = 'purchased'
  ) p
  where p.name <> ''
    and not exists (
      select 1 from public.site_registry s where s.site = p.site and s.practice
    );
$$;
