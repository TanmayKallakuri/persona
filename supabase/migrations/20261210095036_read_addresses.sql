-- Step F1: the addresses the signed-in reader may open.
--
-- A site is approved for a signed-in read by a person, as one list of addresses. The
-- reader may open those addresses and nothing else. An address is exact, or ends in /*
-- for one more path segment (each order has its own page). No job can write the list.

alter table public.site_registry
  add column read_addresses jsonb not null default '[]'::jsonb;

comment on column public.site_registry.read_addresses is
  'Addresses the signed-in reader may open: exact, or ending in /* for one more path segment. Set by a person through site_approve_read, never by a job.';

-- Approve a site for a signed-in read. Called by a person with the service role, never
-- through an endpoint. Every address must be https on the host of the site's sign-in
-- address, with no port, query or fragment.
create or replace function public.site_approve_read(
  p_site text,
  p_approved_by text,
  p_addresses jsonb
)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_host text;
  v_count int;
  v_pattern text;
begin
  if nullif(btrim(p_approved_by), '') is null then
    raise exception 'approved_by is required';
  end if;

  select lower(substring(s.signin_url from '^https://([^/:?#@]+)/')) into v_host
  from public.site_registry s where s.site = p_site for update;
  if not found then
    raise exception 'site not found';
  end if;
  if v_host is null or v_host !~ '^[a-z0-9.-]+$' then
    raise exception 'the site has no https sign-in address to take its host from';
  end if;

  if jsonb_typeof(p_addresses) is distinct from 'array' then
    raise exception 'addresses must be a JSON array';
  end if;
  v_count := jsonb_array_length(p_addresses);
  if v_count < 1 or v_count > 20 then
    raise exception 'addresses must hold between 1 and 20 items, got %', v_count;
  end if;

  v_pattern := '^https://' || replace(v_host, '.', '\.') || '(/[A-Za-z0-9._~-]+)+(/\*)?$';
  if exists (
    select 1 from jsonb_array_elements(p_addresses) as a(item)
    where jsonb_typeof(a.item) <> 'string'
       or length(a.item #>> '{}') > 300
       or (a.item #>> '{}') !~ v_pattern
       or (a.item #>> '{}') ~ '/\.{1,2}(/|$)'
  ) then
    raise exception 'each address must be https on %, a path with no query, and may end in /*', v_host;
  end if;
  if v_count <> (select count(distinct a.item #>> '{}') from jsonb_array_elements(p_addresses) as a(item)) then
    raise exception 'each address must be given once';
  end if;
  if (p_addresses -> 0 #>> '{}') like '%/*' then
    raise exception 'the first address must be exact: the reader starts there';
  end if;

  update public.site_registry
  set read_addresses = p_addresses,
      approved_by = btrim(p_approved_by),
      approved_at = now(),
      updated_at = now()
  where site = p_site;

  return jsonb_build_object(
    'site', p_site, 'approved_by', btrim(p_approved_by), 'read_addresses', p_addresses
  );
end;
$$;

-- The read-back gains reader_sites: the dream's sites that are approved for a signed-in
-- read. Site keys only. The addresses are not part of the read-back.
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
    'reader_sites', coalesce((
      select jsonb_agg(u.site order by u.position)
      from unnest(d.sites) with ordinality as u(site, position)
      join public.site_registry s on s.site = u.site
      where s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
    ), '[]'::jsonb),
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

-- Start the next job. As before, and: an account_reader job is refused unless the site
-- is approved for a signed-in read, and its reply carries that site's read_addresses.
-- They go to the orchestrator for this one job. They are not in dream_state.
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
  v_read jsonb;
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

  if p_role = 'account_reader' then
    select s.read_addresses into v_read from public.site_registry s
    where s.site = p_site and s.approved_at is not null
      and jsonb_array_length(s.read_addresses) > 0;
    if v_read is null then
      raise exception 'the site is not approved for a signed-in read';
    end if;
  end if;

  insert into public.jobs (dream_id, seq, role, site, attempt, chosen_by, fallback)
  values (p_dream_id, v_jobs + 1, p_role, p_site, v_attempts + 1, p_chosen_by,
          coalesce(p_fallback, false))
  returning id into v_job;

  return public.dream_state(p_dream_id)
    || jsonb_build_object('job_id', v_job)
    || case when v_read is null then '{}'::jsonb
            else jsonb_build_object('read_addresses', v_read) end;
end;
$$;

revoke all on function public.site_approve_read(text, text, jsonb) from public, anon, authenticated;
grant execute on function public.site_approve_read(text, text, jsonb) to service_role;
