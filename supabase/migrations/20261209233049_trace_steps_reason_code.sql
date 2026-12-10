-- Step C: every refused step stores a short code for why it was refused, so refusals
-- can be counted and compared without reading free text. The codes are fixed in the
-- worker's code (persona/guards.py). A model never writes one.

alter table public.trace_steps add column if not exists reason_code text;

comment on column public.trace_steps.reason_code is
  'Why a refused step was refused: a short code from the fixed list in persona/guards.py. Null for an allowed step. Optional for now.';

-- A code is lower-case letters, digits and underscores, at most 40 characters, so
-- nothing read from a page can be stored here.
alter table public.trace_steps drop constraint if exists trace_steps_reason_code_format;
alter table public.trace_steps add constraint trace_steps_reason_code_format
  check (reason_code is null or reason_code ~ '^[a-z0-9_]{1,40}$');

-- Same function as 20261209090221, with one change: trace steps accept "reason_code".
create or replace function public.ingest_batch(
  p_user_id uuid,
  p_site text,
  p_run_id uuid,
  p_events jsonb default null,
  p_trace_steps jsonb default null,
  p_danger jsonb default null,
  p_site_record jsonb default null
)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_result jsonb := '{}'::jsonb;
  v_received int;
  v_inserted int;
  v_unknown text;
  v_approved_at timestamptz;
begin
  if p_site is null or p_site = '' then
    raise exception 'site is required';
  end if;
  if p_events is null and p_trace_steps is null and p_danger is null and p_site_record is null then
    raise exception 'send at least one of events, trace_steps, danger or site_record';
  end if;
  if (p_trace_steps is not null or p_danger is not null) and p_run_id is null then
    raise exception 'run_id is required with trace_steps or danger';
  end if;

  -- Site record first, so events for a new site find their registry row.
  -- A record written here is a proposal: approved_by, approved_at and the POST
  -- allowlist are set by a person, never through ingest.
  if p_site_record is not null then
    if jsonb_typeof(p_site_record) is distinct from 'object' then
      raise exception 'site_record must be a JSON object';
    end if;

    select string_agg(k, ', ' order by k) into v_unknown
    from jsonb_object_keys(p_site_record) as k
    where k not in (
      'summary', 'signin_url', 'signed_in_marker', 'account_map', 'forbidden_patterns',
      'export_method', 'agent_policy_quote', 'agent_policy_checked_at', 'collector_order'
    );
    if v_unknown is not null then
      raise exception 'site_record fields not accepted through ingest: %', v_unknown;
    end if;

    select s.approved_at into v_approved_at from public.site_registry as s where s.site = p_site;
    if v_approved_at is not null then
      raise exception 'site % is approved, so its record is changed by a person and not through ingest', p_site;
    end if;

    insert into public.site_registry (
      site, summary, signin_url, signed_in_marker, account_map, forbidden_patterns,
      export_method, agent_policy_quote, agent_policy_checked_at, collector_order
    )
    select
      p_site, r.summary, r.signin_url, r.signed_in_marker,
      coalesce(r.account_map, '{}'::jsonb), coalesce(r.forbidden_patterns, '[]'::jsonb),
      r.export_method, r.agent_policy_quote, r.agent_policy_checked_at,
      coalesce(r.collector_order, '{}'::text[])
    from jsonb_to_record(p_site_record) as r(
      summary text, signin_url text, signed_in_marker text, account_map jsonb,
      forbidden_patterns jsonb, export_method jsonb, agent_policy_quote text,
      agent_policy_checked_at date, collector_order text[]
    )
    on conflict (site) do update set
      summary = excluded.summary,
      signin_url = excluded.signin_url,
      signed_in_marker = excluded.signed_in_marker,
      account_map = excluded.account_map,
      forbidden_patterns = excluded.forbidden_patterns,
      export_method = excluded.export_method,
      agent_policy_quote = excluded.agent_policy_quote,
      agent_policy_checked_at = excluded.agent_policy_checked_at,
      collector_order = excluded.collector_order,
      updated_at = now();

    v_result := v_result || jsonb_build_object('site_record', 'proposed');
  end if;

  if p_events is not null then
    if p_user_id is null then
      raise exception 'user_id is required with events';
    end if;
    select e.received, e.inserted into v_received, v_inserted
    from public.ingest_events(p_user_id, p_site, p_run_id, p_events) as e;
    v_result := v_result || jsonb_build_object(
      'received', v_received, 'inserted', v_inserted, 'duplicates', v_received - v_inserted
    );
  end if;

  if p_trace_steps is not null then
    if jsonb_typeof(p_trace_steps) is distinct from 'array' then
      raise exception 'trace_steps must be a JSON array';
    end if;
    v_received := jsonb_array_length(p_trace_steps);
    if v_received < 1 or v_received > 500 then
      raise exception 'trace_steps must hold between 1 and 500 items, got %', v_received;
    end if;

    with new_rows as (
      insert into public.trace_steps (
        user_id, run_id, site, step, tool, args_redacted, url, allowed,
        latency_ms, tokens_in, tokens_out, model, reason_code
      )
      select
        p_user_id, p_run_id, p_site, t.step, t.tool, t.args_redacted, t.url, t.allowed,
        t.latency_ms, t.tokens_in, t.tokens_out, nullif(btrim(t.model), ''),
        nullif(btrim(t.reason_code), '')
      from jsonb_to_recordset(p_trace_steps) as t(
        step int, tool text, args_redacted jsonb, url text, allowed boolean,
        latency_ms int, tokens_in int, tokens_out int, model text, reason_code text
      )
      on conflict on constraint trace_steps_one_per_step do nothing
      returning 1
    )
    select count(*)::int into v_inserted from new_rows;

    v_result := v_result || jsonb_build_object('trace_steps', jsonb_build_object(
      'received', v_received, 'inserted', v_inserted, 'duplicates', v_received - v_inserted
    ));
  end if;

  if p_danger is not null then
    if jsonb_typeof(p_danger) is distinct from 'array' then
      raise exception 'danger must be a JSON array';
    end if;
    v_received := jsonb_array_length(p_danger);
    if v_received < 1 or v_received > 50 then
      raise exception 'danger must hold between 1 and 50 items, got %', v_received;
    end if;

    with new_rows as (
      insert into public.danger_ledger (user_id, site, run_id, kind, detail, fallback_collector)
      select p_user_id, p_site, p_run_id, d.kind, d.detail, d.fallback_collector
      from jsonb_to_recordset(p_danger) as d(kind text, detail jsonb, fallback_collector text)
      on conflict (run_id, site, kind) where run_id is not null do nothing
      returning 1
    )
    select count(*)::int into v_inserted from new_rows;

    v_result := v_result || jsonb_build_object('danger', jsonb_build_object(
      'received', v_received, 'inserted', v_inserted, 'duplicates', v_received - v_inserted
    ));
  end if;

  return v_result;
end;
$$;

revoke all on function public.ingest_batch(uuid, text, uuid, jsonb, jsonb, jsonb, jsonb) from public, anon, authenticated;
grant execute on function public.ingest_batch(uuid, text, uuid, jsonb, jsonb, jsonb, jsonb) to service_role;
