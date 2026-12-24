
do $outer$
declare
  v jsonb; n int := 0; problems text := ''; d uuid := gen_random_uuid(); d2 uuid := gen_random_uuid();
  bad jsonb; names text[]; i int;
begin
  execute $mig$-- Step G: the network block. A signed-in browser may reach only the hosts a founder
-- approved for its site. The list is given to Kernel as the browser's egress allowlist.
--
-- site_approve_hosts records the list. job_start refuses an account_reader job on a site
-- with no approved hosts, and its reply carries the list. dream_state lists a site as a
-- reader site only when both approvals exist: the addresses to read and the hosts to reach.

alter table public.site_registry
  add column allowed_hosts jsonb not null default '[]'::jsonb,
  add column hosts_approved_by text,
  add column hosts_approved_at timestamptz;

alter table public.site_registry
  add constraint site_registry_allowed_hosts_is_array
  check (jsonb_typeof(allowed_hosts) = 'array');

create or replace function public.site_approve_hosts(p_site text, p_approved_by text, p_hosts jsonb)
returns jsonb
language plpgsql
set search_path to ''
as $fn$
declare
  v_host text;
  v_count int;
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

  if jsonb_typeof(p_hosts) is distinct from 'array' then
    raise exception 'hosts must be a JSON array';
  end if;
  v_count := jsonb_array_length(p_hosts);
  if v_count < 1 or v_count > 20 then
    raise exception 'hosts must hold between 1 and 20 items, got %', v_count;
  end if;

  -- A lowercase host name of two or more labels, with at most one leading "*.".
  -- No scheme, port, path or IP address: the last label must start with a letter.
  if exists (
    select 1 from jsonb_array_elements(p_hosts) as h(item)
    where jsonb_typeof(h.item) <> 'string'
       or length(h.item #>> '{}') > 253
       or (h.item #>> '{}') !~ '^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$'
  ) then
    raise exception 'each host must be a lowercase host name with no scheme, port, path or IP address, and at most one leading *.';
  end if;
  -- "*.com" would cover every site: a wildcard needs two labels after it.
  if exists (
    select 1 from jsonb_array_elements_text(p_hosts) as h(item)
    where h.item like '*.%' and h.item !~ '^\*\.[^.]+\.[^.]+'
  ) then
    raise exception 'a wildcard must sit in front of at least two labels';
  end if;
  if v_count <> (select count(distinct h.item) from jsonb_array_elements_text(p_hosts) as h(item)) then
    raise exception 'each host must be given once';
  end if;
  -- The sign-in host itself must be reachable. "*.example.com" does not cover "example.com".
  if not exists (
    select 1 from jsonb_array_elements_text(p_hosts) as h(item)
    where h.item = v_host
       or (h.item like '*.%' and right(v_host, length(h.item) - 1) = substring(h.item from 2)
           and length(v_host) > length(h.item) - 1)
  ) then
    raise exception 'the list must include the sign-in host %', v_host;
  end if;

  update public.site_registry
  set allowed_hosts = p_hosts,
      hosts_approved_by = btrim(p_approved_by),
      hosts_approved_at = now(),
      updated_at = now()
  where site = p_site;

  return jsonb_build_object(
    'site', p_site, 'approved_by', btrim(p_approved_by), 'allowed_hosts', p_hosts
  );
end;
$fn$;

revoke all on function public.site_approve_hosts(text, text, jsonb) from public, anon, authenticated;
grant execute on function public.site_approve_hosts(text, text, jsonb) to service_role;

create or replace function public.dream_state(p_dream_id uuid)
returns jsonb
language sql
stable
set search_path to ''
as $fn$
  select jsonb_build_object(
    'dream_id', d.id,
    'status', d.status,
    'sites', to_jsonb(d.sites),
    'reader_sites', coalesce((
      select jsonb_agg(u.site order by u.position)
      from unnest(d.sites) with ordinality as u(site, position)
      join public.site_registry s on s.site = u.site
      where s.approved_at is not null and jsonb_array_length(s.read_addresses) > 0
        and s.hosts_approved_at is not null and jsonb_array_length(s.allowed_hosts) > 0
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
$fn$;

create or replace function public.job_start(p_dream_id uuid, p_role text, p_site text, p_chosen_by text, p_fallback boolean default false)
returns jsonb
language plpgsql
set search_path to ''
as $fn$
declare
  v_dream public.dreams%rowtype;
  v_jobs int;
  v_attempts int;
  v_job uuid;
  v_read jsonb;
  v_hosts jsonb;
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
    select s.allowed_hosts into v_hosts from public.site_registry s
    where s.site = p_site and s.hosts_approved_at is not null
      and jsonb_array_length(s.allowed_hosts) > 0;
    if v_hosts is null then
      raise exception 'the site has no approved hosts for a signed-in browser';
    end if;
  end if;

  insert into public.jobs (dream_id, seq, role, site, attempt, chosen_by, fallback)
  values (p_dream_id, v_jobs + 1, p_role, p_site, v_attempts + 1, p_chosen_by,
          coalesce(p_fallback, false))
  returning id into v_job;

  return public.dream_state(p_dream_id)
    || jsonb_build_object('job_id', v_job)
    || case when v_read is null then '{}'::jsonb
            else jsonb_build_object('read_addresses', v_read, 'allowed_hosts', v_hosts) end;
end;
$fn$;
$mig$;

  -- before any approval: not a reader site, and a reader job is refused
  perform public.dream_open(d, '582f389f-353a-4cdc-bd07-af3a8bfe7772', array['practicesoftwaretesting'], 2);
  v := public.dream_state(d);
  if v->'reader_sites' <> '[]'::jsonb then problems := problems || ' reader_sites listed the site before hosts were approved;'; end if;
  begin
    perform public.job_start(d, 'account_reader', 'practicesoftwaretesting', 'rule:first_job');
    problems := problems || ' a reader job started with no approved hosts;';
  exception when others then
    if sqlerrm not like '%no approved hosts%' then problems := problems || ' wrong refusal: ' || sqlerrm || ';'; end if;
  end;

  -- lists that must be refused
  bad := '[
    {"k": "not an array", "v": {"a": 1}},
    {"k": "empty", "v": []},
    {"k": "uppercase", "v": ["PracticeSoftwareTesting.com"]},
    {"k": "scheme", "v": ["https://practicesoftwaretesting.com"]},
    {"k": "port", "v": ["practicesoftwaretesting.com:443"]},
    {"k": "path", "v": ["practicesoftwaretesting.com/account"]},
    {"k": "ipv4", "v": ["practicesoftwaretesting.com", "8.8.8.8"]},
    {"k": "ipv6", "v": ["practicesoftwaretesting.com", "[2001:4860:4860::8888]"]},
    {"k": "cidr", "v": ["practicesoftwaretesting.com", "8.8.4.0/24"]},
    {"k": "bare star", "v": ["practicesoftwaretesting.com", "*"]},
    {"k": "star dot com", "v": ["practicesoftwaretesting.com", "*.com"]},
    {"k": "star in the middle", "v": ["practicesoftwaretesting.com", "api.*.com"]},
    {"k": "two stars", "v": ["practicesoftwaretesting.com", "*.*.example.com"]},
    {"k": "one label", "v": ["practicesoftwaretesting.com", "localhost"]},
    {"k": "trailing dot", "v": ["practicesoftwaretesting.com."]},
    {"k": "space", "v": ["practicesoftwaretesting.com", "evil .com"]},
    {"k": "underscore", "v": ["practicesoftwaretesting.com", "a_b.example.com"]},
    {"k": "number item", "v": ["practicesoftwaretesting.com", 5]},
    {"k": "given twice", "v": ["practicesoftwaretesting.com", "practicesoftwaretesting.com"]},
    {"k": "sign-in host missing", "v": ["api.practicesoftwaretesting.com"]},
    {"k": "wildcard does not cover the bare host", "v": ["*.practicesoftwaretesting.com"]},
    {"k": "look-alike host", "v": ["evilpracticesoftwaretesting.com", "*.softwaretesting.com.evil.net"]}
  ]'::jsonb;
  for i in 0 .. jsonb_array_length(bad) - 1 loop
    begin
      perform public.site_approve_hosts('practicesoftwaretesting', 'test', bad->i->'v');
      problems := problems || ' accepted: ' || (bad->i->>'k') || ';';
    exception when others then n := n + 1;
    end;
  end loop;
  begin
    perform public.site_approve_hosts('practicesoftwaretesting', 'test', (select jsonb_agg('h' || g || '.practicesoftwaretesting.com') || '["practicesoftwaretesting.com"]'::jsonb from generate_series(1, 20) g));
    problems := problems || ' accepted 21 hosts;';
  exception when others then n := n + 1; end;
  begin perform public.site_approve_hosts('practicesoftwaretesting', '  ', '["practicesoftwaretesting.com"]'); problems := problems || ' accepted a blank approver;'; exception when others then n := n + 1; end;
  begin perform public.site_approve_hosts('no-such-site', 'test', '["practicesoftwaretesting.com"]'); problems := problems || ' accepted an unknown site;'; exception when others then n := n + 1; end;
  if (select jsonb_array_length(allowed_hosts) from public.site_registry where site = 'practicesoftwaretesting') <> 0 then problems := problems || ' a refused list was stored;'; end if;

  -- lists that must be accepted
  perform public.site_approve_hosts('practicesoftwaretesting', 'test', '["shop.xn--bcher-kva.example", "practicesoftwaretesting.com", "*.practicesoftwaretesting.com"]');
  v := public.site_approve_hosts('practicesoftwaretesting', ' phoenix ', '["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]');
  if v->>'approved_by' <> 'phoenix' or v->'allowed_hosts' <> '["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]'::jsonb then problems := problems || ' wrong approval reply;'; end if;
  if (select hosts_approved_by is distinct from 'phoenix' or hosts_approved_at is null or approved_by is distinct from 'phoenix' from public.site_registry where site = 'practicesoftwaretesting') then problems := problems || ' approval columns wrong, or the read approval was touched;'; end if;

  -- after approval: a reader site, and the start reply carries both lists
  v := public.dream_state(d);
  if v->'reader_sites' <> '["practicesoftwaretesting"]'::jsonb then problems := problems || ' reader_sites did not list the site after approval;'; end if;
  v := public.job_start(d, 'account_reader', 'practicesoftwaretesting', 'rule:first_job');
  if v->'allowed_hosts' <> '["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]'::jsonb then problems := problems || ' start reply has no allowed_hosts;'; end if;
  if jsonb_array_length(v->'read_addresses') <> 2 then problems := problems || ' start reply lost read_addresses;'; end if;

  -- a mapping job's reply carries neither list, and a site with hosts but no read approval is not a reader site
  perform public.dream_open(d2, '582f389f-353a-4cdc-bd07-af3a8bfe7772', array['lambdatest-playground'], 2);
  v := public.job_start(d2, 'site_mapper', 'lambdatest-playground', 'rule:first_job');
  if v ? 'allowed_hosts' or v ? 'read_addresses' then problems := problems || ' a mapping job got a list;'; end if;

  -- only the service role may approve
  if has_function_privilege('anon', 'public.site_approve_hosts(text, text, jsonb)', 'execute')
     or has_function_privilege('authenticated', 'public.site_approve_hosts(text, text, jsonb)', 'execute')
     or not has_function_privilege('service_role', 'public.site_approve_hosts(text, text, jsonb)', 'execute') then
    problems := problems || ' wrong grants;';
  end if;

  raise exception 'ROLLBACK_OK refused % of % bad lists; problems:%', n, jsonb_array_length(bad) + 3, case when problems = '' then ' none' else problems end;
end
$outer$;
