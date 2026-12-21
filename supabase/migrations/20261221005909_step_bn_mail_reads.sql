-- Step BN: a mail is shown to the extractor once.
--
-- Every dream opened the same purchase mails again, 150 at most, and made a model call
-- for each: about 250 of a dream's 270 seconds, and the same spend every time, for one or
-- two new mails. mail_reads keeps the id of each mail the extractor has dealt with, and
-- the model that read it. The mail read asks for those ids first and opens only the rest.
--
-- An id and nothing else of a mail. A mail is written here only after its model call
-- answered and what it held was stored, so a mail whose call failed is opened again. The
-- ids are kept for the model that read them: another extractor reads every mail anew.
-- To have a user's mail read again from the start, delete their rows here.

create table public.mail_reads (
  user_id uuid not null references auth.users (id) on delete cascade,
  mail_id text not null constraint mail_reads_mail_id check (mail_id ~ '^[0-9A-Za-z_-]{1,64}$'),
  maker text not null constraint mail_reads_maker check (maker ~ '^[0-9A-Za-z._:-]{1,80}$'),
  read_at timestamptz not null default now(),
  primary key (user_id, mail_id)
);
comment on table public.mail_reads is
  'The ids of the mails the extractor has dealt with, for each user, and the model that read them.';
alter table public.mail_reads enable row level security;
revoke all on table public.mail_reads from public, anon, authenticated;
grant select, insert, update, delete on public.mail_reads to service_role;

-- The ids already read for this user by this model.
create or replace function public.mail_reads_known(p_user_id uuid, p_maker text)
returns jsonb
language sql stable security invoker set search_path = ''
as $$
  select jsonb_build_object('ids', coalesce(
    (select jsonb_agg(r.mail_id order by r.mail_id) from public.mail_reads r
     where r.user_id = p_user_id and r.maker = p_maker),
    '[]'::jsonb));
$$;

-- Mark mails as read. Marking twice changes nothing but the model named.
create or replace function public.mail_reads_add(p_user_id uuid, p_maker text, p_ids jsonb)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_added int;
begin
  if p_user_id is null or p_maker is null then
    raise exception 'a user and a maker are needed';
  end if;
  if p_ids is null or jsonb_typeof(p_ids) <> 'array' or jsonb_array_length(p_ids) > 2000 then
    raise exception 'ids must be a list of at most 2000';
  end if;
  if exists (select 1 from jsonb_array_elements(p_ids) e where jsonb_typeof(e) <> 'string') then
    raise exception 'every id must be text';
  end if;
  insert into public.mail_reads (user_id, mail_id, maker)
  select p_user_id, i.id, p_maker from (select distinct jsonb_array_elements_text(p_ids) as id) i
  on conflict (user_id, mail_id) do update set maker = excluded.maker, read_at = now();
  get diagnostics v_added = row_count;
  return jsonb_build_object('marked', v_added);
end;
$$;

revoke all on function public.mail_reads_known(uuid, text) from public, anon, authenticated;
revoke all on function public.mail_reads_add(uuid, text, jsonb) from public, anon, authenticated;
grant execute on function public.mail_reads_known(uuid, text) to service_role;
grant execute on function public.mail_reads_add(uuid, text, jsonb) to service_role;
