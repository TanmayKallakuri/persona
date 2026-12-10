-- Step F2: events read from a signed-in account.
--
-- A purchase read from an order page is one order line. Its item_ref is built by code from
-- the order page's own address and the item's name, so it names that line whatever date
-- the extractor read. Such a line is stored once: a later read of the same line adds
-- nothing, even when it comes with another date.

create unique index events_session_purchase_once
  on public.events (user_id, site, item_ref)
  where collector = 'session' and type = 'purchased';

-- As before, except that any uniqueness rule skips the row, not only events_no_duplicates.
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
    on conflict do nothing
    returning 1
  )
  select count(*)::int into v_inserted from new_rows;

  return query select v_received, v_inserted;
end;
$$;

-- As before, with three more count names a reading job may store: pages_read, items_kept
-- and items_dropped. Numbers only, as with the others.
create or replace function public.job_finish(
  p_job_id uuid,
  p_state text,
  p_reason_code text default null,
  p_counts jsonb default null,
  p_trace_steps jsonb default null,
  p_danger jsonb default null,
  p_site_record jsonb default null,
  p_events jsonb default null
)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_job public.jobs%rowtype;
  v_user uuid;
  v_record jsonb := p_site_record;
  v_stored jsonb := '{}'::jsonb;
  v_counts jsonb;
begin
  select * into v_job from public.jobs where id = p_job_id for update;
  if not found then
    raise exception 'job not found';
  end if;
  if v_job.state <> 'running' then
    return public.dream_state(v_job.dream_id)
      || jsonb_build_object('job_id', p_job_id, 'repeat', true);
  end if;
  if p_state is null or p_state not in ('done', 'failed', 'blocked') then
    raise exception 'state must be done, failed or blocked';
  end if;
  if p_state <> 'done' and nullif(btrim(p_reason_code), '') is null then
    raise exception 'a reason_code is required unless the job is done';
  end if;

  select d.user_id into v_user from public.dreams d where d.id = v_job.dream_id;

  if v_record is not null and exists (
    select 1 from public.site_registry s where s.site = v_job.site and s.approved_at is not null
  ) then
    v_record := null;
    v_stored := jsonb_build_object('site_record', 'kept_approved');
  end if;

  if p_events is not null or p_trace_steps is not null or p_danger is not null
     or v_record is not null then
    v_stored := v_stored || public.ingest_batch(
      v_user, v_job.site, v_job.id, p_events, p_trace_steps, p_danger, v_record
    );
  end if;

  -- Numbers only, under known names.
  select coalesce(jsonb_object_agg(c.key, c.value), '{}'::jsonb) into v_counts
  from jsonb_each(coalesce(p_counts, '{}'::jsonb)) as c
  where c.key in (
    'steps', 'refused_steps', 'page_loads', 'model_calls', 'model_timeouts',
    'tokens_in', 'tokens_out', 'cost_usd', 'pages_read', 'items_kept', 'items_dropped'
  ) and jsonb_typeof(c.value) = 'number';

  update public.jobs
  set state = p_state,
      reason_code = case when p_state = 'done' then null else btrim(p_reason_code) end,
      counts = v_counts,
      finished_at = now()
  where id = p_job_id;

  return public.dream_state(v_job.dream_id)
    || jsonb_build_object('job_id', p_job_id, 'stored', v_stored);
end;
$$;

