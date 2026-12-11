-- Step H: the page block. While a signed-in page is read, every request that is not a
-- read is failed in the browser. A reading job reports how many it failed.
--
-- job_finish as before, with one more count name a job may store: writes_blocked.
-- Numbers only, as with the others. Nothing else changes.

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
    'tokens_in', 'tokens_out', 'cost_usd', 'pages_read', 'items_kept', 'items_dropped',
    'writes_blocked'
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

