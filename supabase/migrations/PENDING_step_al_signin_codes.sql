-- Step AL: a sign-in code the user's phone forwards.
--
-- Some sites answer a sign-in with a code sent to the user's phone. The welcome is the one
-- time a login is typed, and nobody sits in front of it. So the user sets up, once, an
-- automation on the phone that sends the text of a message holding a code to the `code`
-- function, with a token of their own. The welcome, in its one pass, asks for the code
-- that came in and types it by code. No model sees it.
--
-- What is kept, and for how long:
--  - signin_code_tokens: for a user, the SHA-256 of their forwarding token. Never the
--    token. A founder writes the row by hand for now: how a user is given an address and
--    a token in the app is not built.
--  - signin_codes: the code taken out of a forwarded message, and when it came. Never the
--    message. A code is gone when the welcome takes it. One older than five minutes is
--    never handed out, and is cleared the next time a message with a good token comes in.
--
-- signin_code_put answers the same way whatever it was given: a wrong token, a text with
-- no code and a stored code all return nothing.
--
-- A user and a visitor hold no right on either table or function. Both functions run for
-- the pipeline's role only: the `code` function calls the first, the `dream` function the
-- second (op signin_code_take).

create table public.signin_code_tokens (
  user_id uuid primary key references auth.users (id) on delete cascade,
  token_hash text not null unique
    constraint signin_code_tokens_hash check (token_hash ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now()
);
comment on table public.signin_code_tokens is
  'For a user, the SHA-256 of the token their phone forwards sign-in codes with. Never the token. Written by a founder by hand.';
alter table public.signin_code_tokens enable row level security;
revoke all on table public.signin_code_tokens from public, anon, authenticated, service_role;
grant select on table public.signin_code_tokens to service_role;

create table public.signin_codes (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  code text not null constraint signin_codes_code check (code ~ '^[0-9]{4,8}$'),
  received_at timestamptz not null default now()
);
comment on table public.signin_codes is
  'A sign-in code a user''s phone forwarded, until the welcome takes it. Never the message it came in.';
create index signin_codes_user on public.signin_codes (user_id, received_at);
alter table public.signin_codes enable row level security;
revoke all on table public.signin_codes from public, anon, authenticated, service_role;
grant select, insert, delete on table public.signin_codes to service_role;

-- Called by the `code` function with what the phone sent. Only the code is stored.
--
-- Which number is the code:
--  1. When the text ends with the line a site writes for the phone's own code filling,
--     "@example.com #123456", the code is the number after the #.
--  2. Otherwise the text has to hold exactly one run of four to eight digits standing by
--     itself, and that run is the code. A text with two such numbers (a date, a card's
--     last digits, a phone number) stores nothing: no code is better than a wrong one,
--     because a wrong code typed at a site is a rejected sign-in and a stop.
--
-- A token shorter than 32 characters is no token. A stranger's call reads one row of
-- signin_code_tokens and writes nothing.
create function public.signin_code_put(p_token text, p_text text)
returns void
language plpgsql security invoker set search_path = ''
as $$
declare
  v_user uuid;
  v_text text := left(coalesce(p_text, ''), 2000);
  v_run constant text := '(?<![0-9])[0-9]{4,8}(?![0-9])';
  v_code text;
begin
  if length(coalesce(p_token, '')) < 32 then
    return;
  end if;
  select t.user_id into v_user from public.signin_code_tokens t
  where t.token_hash = encode(sha256(convert_to(p_token, 'UTF8')), 'hex');
  if v_user is null then
    return;
  end if;
  delete from public.signin_codes where received_at < now() - interval '5 minutes';
  v_code := (regexp_match(v_text, '@\S+ #([0-9]{4,8})(?: %\S+)?\s*$'))[1];
  if v_code is null and (select count(*) from regexp_matches(v_text, v_run, 'g')) = 1 then
    v_code := (regexp_match(v_text, v_run))[1];
  end if;
  if v_code is null then
    return;
  end if;
  insert into public.signin_codes (user_id, code) values (v_user, v_code);
end;
$$;

-- Called by the welcome while a site waits for a code. The newest code of the last five
-- minutes, or null. Every code of the user is deleted, taken or not: a code is used once.
create function public.signin_code_take(p_user_id uuid)
returns jsonb
language plpgsql security invoker set search_path = ''
as $$
declare
  v_code text;
begin
  if p_user_id is null then
    raise exception 'user_id is required';
  end if;
  with gone as (
    delete from public.signin_codes c where c.user_id = p_user_id
    returning c.code, c.received_at
  )
  select g.code into v_code from gone g
  where g.received_at > now() - interval '5 minutes'
  order by g.received_at desc limit 1;
  return jsonb_build_object('code', v_code);
end;
$$;

revoke all on function public.signin_code_put(text, text) from public, anon, authenticated;
revoke all on function public.signin_code_take(uuid) from public, anon, authenticated;
grant execute on function public.signin_code_put(text, text) to service_role;
grant execute on function public.signin_code_take(uuid) to service_role;
