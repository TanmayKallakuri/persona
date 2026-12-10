-- Step D: a dreaming phase and its jobs.
--
-- A dream is one dreaming phase for one user: the sites to work through and a ceiling on
-- jobs. A job is one role on one site, one attempt. The job's id is the run_id of
-- everything that job stores (trace steps, danger rows, events).
--
-- The orchestrator is the only caller, through the `dream` Edge Function. The database
-- holds the rules, so a restarted orchestrator cannot repeat a finished job or pass a
-- ceiling: user and site come from the dream and job rows, never from the caller.

create table public.dreams (
  id uuid primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  sites text[] not null check (cardinality(sites) between 1 and 20),
  max_jobs int not null check (max_jobs between 1 and 50),
  status text not null default 'open' check (status in ('open', 'finished', 'stopped')),
  created_at timestamptz not null default now(),
  finished_at timestamptz
);

create table public.jobs (
  id uuid primary key default gen_random_uuid(),
  dream_id uuid not null references public.dreams(id) on delete cascade,
  seq int not null check (seq >= 1),
  role text not null check (role in ('site_mapper', 'account_reader', 'extractor')),
  site text not null,
  attempt int not null check (attempt between 1 and 2),
  state text not null default 'running'
    check (state in ('running', 'done', 'failed', 'blocked', 'abandoned')),
  reason_code text check (reason_code is null or reason_code ~ '^[a-z0-9_]{1,40}$'),
  chosen_by text not null check (chosen_by ~ '^[a-z0-9_.:-]{1,80}$'),
  fallback boolean not null default false,
  counts jsonb not null default '{}'::jsonb,
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  unique (dream_id, seq),
  unique (dream_id, role, site, attempt)
);

-- Runs are one after another: a dream never has two jobs running.
create unique index jobs_one_running_per_dream on public.jobs (dream_id) where state = 'running';

comment on table public.dreams is 'One dreaming phase for one user: its sites and its job ceiling.';
comment on table public.jobs is 'One role on one site, one attempt. Its id is the run_id of what it stores.';
comment on column public.jobs.chosen_by is 'What picked this job: a rule name such as rule:first_job, or a model id.';
comment on column public.jobs.fallback is 'True when the main slot gave no valid choice and the rule chose instead.';
comment on column public.jobs.counts is 'Numbers only: steps, refusals, page loads, model calls, tokens, cost.';

alter table public.dreams enable row level security;
alter table public.jobs enable row level security;

revoke all on public.dreams, public.jobs from anon, authenticated;
grant select on public.dreams, public.jobs to authenticated;
grant select, insert, update, delete on public.dreams, public.jobs to service_role;

create policy "read own dreams" on public.dreams
  for select to authenticated using (user_id = (select auth.uid()));
create policy "read own jobs" on public.jobs
  for select to authenticated using (
    exists (
      select 1 from public.dreams d
      where d.id = jobs.dream_id and d.user_id = (select auth.uid())
    )
  );

-- The read-back: what the orchestrator, and later the main model, sees of a dream.
-- Site keys, counts, states and codes only. No address, no page text, no payload.
create or replace function public.dream_state(p_dream_id uuid)
returns jsonb
language sql
stable
security invoker
set search_path = ''
as $$
  select jsonb_build_object(
    'dream_id', d.id,
    'status', d.status,
    'sites', to_jsonb(d.sites),
    'max_jobs', d.max_jobs,
    'jobs', coalesce((
      select jsonb_agg(jsonb_build_object(
        'job_id', j.id, 'seq', j.seq, 'role', j.role, 'site', j.site, 'attempt', j.attempt,
        'state', j.state, 'reason_code', j.reason_code, 'chosen_by', j.chosen_by,
        'fallback', j.fallback, 'counts', j.counts
      ) order by j.seq)
      from public.jobs j where j.dream_id = d.id
    ), '[]'::jsonb)
  )
  from public.dreams d where d.id = p_dream_id;
$$;

-- Open a dream, or pick one up again. A new dream needs its sites and its job ceiling.
-- On an existing dream they are ignored, and a job left running by a process that ended
-- is marked abandoned.
create or replace function public.dream_open(
  p_dream_id uuid,
  p_user_id uuid,
  p_sites text[] default null,
  p_max_jobs int default null
)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_dream public.dreams%rowtype;
  v_abandoned int := 0;
begin
  if p_dream_id is null or p_user_id is null then
    raise exception 'dream_id and user_id are required';
  end if;

  select * into v_dream from public.dreams where id = p_dream_id for update;
  if not found then
    if p_sites is null or p_max_jobs is null then
      raise exception 'a new dream needs sites and max_jobs';
    end if;
    if exists (select 1 from unnest(p_sites) as s where s is null or s !~ '^[a-z0-9-]{1,60}$')
       or cardinality(p_sites) <> (select count(distinct s) from unnest(p_sites) as s) then
      raise exception 'sites must be site keys, each given once';
    end if;
    insert into public.dreams (id, user_id, sites, max_jobs)
    values (p_dream_id, p_user_id, p_sites, p_max_jobs);
  else
    if v_dream.user_id <> p_user_id then
      raise exception 'this dream belongs to another user';
    end if;
    update public.jobs
    set state = 'abandoned', reason_code = 'process_ended', finished_at = now()
    where dream_id = p_dream_id and state = 'running';
    get diagnostics v_abandoned = row_count;
  end if;

  return public.dream_state(p_dream_id) || jsonb_build_object('abandoned_now', v_abandoned);
end;
$$;

-- Start the next job. Refused when the dream is closed, the site is not in the dream, a
-- job is still running, the ceiling is reached, the site is already done or blocked for
-- this role, or the site has had its two attempts.
create or replace function public.job_start(
  p_dream_id uuid,
  p_role text,
  p_site text,
  p_chosen_by text,
  p_fallback boolean default false
)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_dream public.dreams%rowtype;
  v_jobs int;
  v_attempts int;
  v_job uuid;
begin
  select * into v_dream from public.dreams where id = p_dream_id for update;
  if not found then
    raise exception 'dream not found';
  end if;
  if v_dream.status <> 'open' then
    raise exception 'the dream is %', v_dream.status;
  end if;
  if p_site is null or not (p_site = any (v_dream.sites)) then
    raise exception 'the site is not in this dream';
  end if;
  if exists (select 1 from public.jobs where dream_id = p_dream_id and state = 'running') then
    raise exception 'a job is still running in this dream';
  end if;
  select count(*) into v_jobs from public.jobs where dream_id = p_dream_id;
  if v_jobs >= v_dream.max_jobs then
    raise exception 'the job limit of this dream is reached';
  end if;
  if exists (
    select 1 from public.jobs
    where dream_id = p_dream_id and role = p_role and site = p_site
      and state in ('done', 'blocked')
  ) then
    raise exception 'this site is already done or blocked in this dream';
  end if;
  select count(*) into v_attempts from public.jobs
  where dream_id = p_dream_id and role = p_role and site = p_site;
  if v_attempts >= 2 then
    raise exception 'this site has had its two attempts';
  end if;

  insert into public.jobs (dream_id, seq, role, site, attempt, chosen_by, fallback)
  values (p_dream_id, v_jobs + 1, p_role, p_site, v_attempts + 1, p_chosen_by,
          coalesce(p_fallback, false))
  returning id into v_job;

  return public.dream_state(p_dream_id) || jsonb_build_object('job_id', v_job);
end;
$$;

-- End a job and store what it produced, in one transaction. A repeat changes nothing.
-- The record of an approved site is changed by a person, never by a job: the proposal is
-- left out and the trace is still stored.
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
    'tokens_in', 'tokens_out', 'cost_usd'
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

-- Close a dream. Refused while a job is running. Closing a closed dream changes nothing.
create or replace function public.dream_finish(p_dream_id uuid, p_status text)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
begin
  if p_status is null or p_status not in ('finished', 'stopped') then
    raise exception 'status must be finished or stopped';
  end if;
  if not exists (select 1 from public.dreams where id = p_dream_id) then
    raise exception 'dream not found';
  end if;
  if exists (select 1 from public.jobs where dream_id = p_dream_id and state = 'running') then
    raise exception 'a job is still running in this dream';
  end if;
  update public.dreams set status = p_status, finished_at = now()
  where id = p_dream_id and status = 'open';
  return public.dream_state(p_dream_id);
end;
$$;

revoke all on function public.dream_state(uuid) from public, anon, authenticated;
revoke all on function public.dream_open(uuid, uuid, text[], int) from public, anon, authenticated;
revoke all on function public.job_start(uuid, text, text, text, boolean) from public, anon, authenticated;
revoke all on function public.job_finish(uuid, text, text, jsonb, jsonb, jsonb, jsonb, jsonb) from public, anon, authenticated;
revoke all on function public.dream_finish(uuid, text) from public, anon, authenticated;

grant execute on function public.dream_state(uuid) to service_role;
grant execute on function public.dream_open(uuid, uuid, text[], int) to service_role;
grant execute on function public.job_start(uuid, text, text, text, boolean) to service_role;
grant execute on function public.job_finish(uuid, text, text, jsonb, jsonb, jsonb, jsonb, jsonb) to service_role;
grant execute on function public.dream_finish(uuid, text) to service_role;
