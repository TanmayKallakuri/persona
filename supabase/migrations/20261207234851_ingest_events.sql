-- The one way events get written. Called only by the ingest Edge Function with the service role.
-- Duplicate events (same user, site, type, item and time) are skipped, so a rerun adds nothing.

create or replace function public.ingest_events(
  p_user_id uuid,
  p_site text,
  p_run_id uuid,
  p_events jsonb
)
returns table (received int, inserted int)
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_received int;
  v_inserted int;
begin
  if jsonb_typeof(p_events) is distinct from 'array' then
    raise exception 'events must be a JSON array';
  end if;

  v_received := jsonb_array_length(p_events);
  if v_received < 1 or v_received > 500 then
    raise exception 'events must hold between 1 and 500 items, got %', v_received;
  end if;

  with new_rows as (
    insert into public.events (
      user_id, site, run_id, collector, type, occurred_at, item_ref,
      merchant, category, amount, currency, payload, raw_ref
    )
    select
      p_user_id, p_site, p_run_id, e.collector, e.type, e.occurred_at, e.item_ref,
      e.merchant, e.category, e.amount, e.currency, coalesce(e.payload, '{}'::jsonb), e.raw_ref
    from jsonb_to_recordset(p_events) as e(
      collector text, type text, occurred_at timestamptz, item_ref text,
      merchant text, category text, amount numeric, currency text, payload jsonb, raw_ref text
    )
    on conflict on constraint events_no_duplicates do nothing
    returning 1
  )
  select count(*)::int into v_inserted from new_rows;

  return query select v_received, v_inserted;
end;
$$;

revoke all on function public.ingest_events(uuid, text, uuid, jsonb) from public, anon, authenticated;
grant execute on function public.ingest_events(uuid, text, uuid, jsonb) to service_role;
