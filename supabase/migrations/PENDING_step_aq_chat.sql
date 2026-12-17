-- Step AQ: the chat, and what it keeps.
--
-- A person may chat with Persona once a dream of theirs has started. The conversation is
-- not stored: it lives on the phone and comes with each message. What is stored is a note,
-- one short line the model chose as worth keeping about the person, with a mark when it is
-- sensitive (health, money, family, beliefs). Most messages leave no note.
--
-- The notes are a table of their own, beside the events. Nothing reads them into a trait
-- yet. When a dream does, chat_notes_for_dream gives the sensitive ones first: a founder's
-- word of 16 December 2026.
--
-- Only the backend reaches any of it. A signed-in user reads no table (rule 16), and
-- deleting the account takes the notes with it.

create table public.chat_notes (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  text text not null,
  sensitive boolean not null default false,
  model text not null,
  created_at timestamptz not null default now(),
  constraint chat_notes_text check (char_length(text) between 1 and 200 and text !~ '[[:cntrl:]]'),
  constraint chat_notes_model check (char_length(model) between 1 and 80)
);

create index chat_notes_by_user on public.chat_notes (user_id, sensitive desc, created_at desc);

alter table public.chat_notes enable row level security;
revoke all on table public.chat_notes from public, anon, authenticated;

-- Whether a user may chat: a dream of theirs has started, whatever became of it.
create or replace function public.chat_begin(p_user_id uuid)
returns boolean
language sql stable security invoker set search_path = ''
as $$
  select exists (select 1 from public.dreams d where d.user_id = p_user_id);
$$;

-- Store the notes of one message: at most three, each one line of 1 to 200 characters with
-- true or false beside it. All of them or none. A user holds 2,000 notes at most: beyond
-- that nothing more is stored and nothing is refused. Returns how many were stored.
create or replace function public.chat_notes_put(p_user_id uuid, p_model text, p_notes jsonb)
returns integer
language plpgsql security invoker set search_path = ''
as $$
declare
  v_held integer;
  v_stored integer;
begin
  if jsonb_typeof(p_notes) is distinct from 'array' or jsonb_array_length(p_notes) > 3 then
    raise exception 'notes must be a JSON array of three at most';
  end if;
  if exists (
    select 1 from jsonb_array_elements(p_notes) n
    where jsonb_typeof(n) is distinct from 'object'
       or jsonb_typeof(n->'text') is distinct from 'string'
       or jsonb_typeof(n->'sensitive') is distinct from 'boolean'
  ) then
    raise exception 'a note needs a text and a true or false for sensitive';
  end if;
  if not exists (select 1 from public.dreams d where d.user_id = p_user_id) then
    raise exception 'this user has no dream yet';
  end if;
  -- One call at a time for a user, so the count below holds.
  perform pg_advisory_xact_lock(hashtextextended('chat_notes_put:' || p_user_id::text, 0));
  select count(*) into v_held from public.chat_notes c where c.user_id = p_user_id;
  if v_held + jsonb_array_length(p_notes) > 2000 then
    return 0;
  end if;
  insert into public.chat_notes (user_id, text, sensitive, model)
  select p_user_id, n->>'text', (n->>'sensitive')::boolean, p_model
  from jsonb_array_elements(p_notes) n;
  get diagnostics v_stored = row_count;
  return v_stored;
end;
$$;

-- A user's notes for a dream: the sensitive ones first, then the newest first.
create or replace function public.chat_notes_for_dream(p_user_id uuid, p_limit integer default 200)
returns table (id uuid, text text, sensitive boolean, created_at timestamptz)
language sql stable security invoker set search_path = ''
as $$
  select c.id, c.text, c.sensitive, c.created_at
  from public.chat_notes c
  where c.user_id = p_user_id
  order by c.sensitive desc, c.created_at desc, c.id
  limit greatest(0, least(coalesce(p_limit, 200), 2000));
$$;

revoke all on function public.chat_begin(uuid) from public, anon, authenticated;
revoke all on function public.chat_notes_put(uuid, text, jsonb) from public, anon, authenticated;
revoke all on function public.chat_notes_for_dream(uuid, integer) from public, anon, authenticated;
grant select, insert, delete on table public.chat_notes to service_role;
grant execute on function public.chat_begin(uuid) to service_role;
grant execute on function public.chat_notes_put(uuid, text, jsonb) to service_role;
grant execute on function public.chat_notes_for_dream(uuid, integer) to service_role;
