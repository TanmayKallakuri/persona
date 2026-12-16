-- Step AB: the index of a connected Google account's mail, and one place that says what
-- was read from every source.
--
-- A user who connected Google (step Z) agreed that Persona reads their mail. This step
-- keeps an index of it, in a table of its own. No body, no attachment, no address and no
-- person's name is kept: the google function does not ask Google for a body at all.
--
-- 1. gmail_messages holds one row for a mail of the last year: when it came, the
--    sender's domain, Gmail's own labels for it, whether the user sent it, and whether
--    it was sent to many. A subject line is kept, as plain words, only for a mail Gmail
--    itself sorts under promotions or marks as a purchase or a reservation: what a shop
--    or a venue wrote, not what a person wrote. Never the subject of the user's own
--    mail, of social mail, or of a mail about signing in (it can carry a code). The
--    table refuses each of those, and it is the database that decides: a subject the
--    google function sends for any other mail is dropped here.
-- 2. gmail_reads holds the last read that ended and, beside it, the one in progress.
--    The record of the last finished read stays as it is until a new read ends.
-- 3. A read takes many calls, a page each. gmail_read_open begins one or says a page
--    belongs to it, gmail_read_mark takes the ids Gmail itself marks as a purchase or a
--    reservation (they come first, into gmail_read_marks), gmail_read_keep takes a page
--    of rows and looks each one up among those ids, and gmail_read_finish ends the
--    read: rows it did not see go. Until then the rows of the read before stay, so the
--    table is never empty in the middle of a read.
-- 4. Every one of the four keeps to the connection the mail was read with: the same
--    token, still connected, still allowed to read the mail. They are the only way in,
--    for the pipeline's role too: that role reads the two tables and nothing else.
-- 5. The rows go with the account (on delete cascade), and with the Google connection:
--    when it is removed, names another Google account, or no longer holds the mail
--    scope, the index that was read goes.
-- 6. source_reads is one view over every source's own reads table: what was read for a
--    user, from which source, through which provider, how much, of when.
--
-- Nothing here is shown in the app yet, and no dream starts a read yet: a founder starts
-- one by hand (scripts/read_source.py).

do $$
begin
  if to_regclass('public.google_calendar_reads') is null then
    raise exception 'apply the step AA migration (step_aa_google_calendar) first';
  end if;
end;
$$;

create table public.gmail_messages (
  user_id uuid not null references auth.users (id) on delete cascade,
  -- The Google account the mail was read from.
  google_sub text not null
    constraint gmail_messages_sub check (google_sub ~ '^[0-9]{1,40}$'),
  -- Gmail's id of the mail, and of the conversation it belongs to.
  message_id text not null
    constraint gmail_messages_id check (message_id ~ '^[0-9A-Za-z_-]{1,64}$'),
  thread_id text not null
    constraint gmail_messages_thread check (thread_id ~ '^[0-9A-Za-z_-]{1,64}$'),
  -- When Google took the mail in. A moment: not one of the words Postgres also takes.
  sent_at timestamptz not null
    constraint gmail_messages_time check (isfinite(sent_at)),
  -- The domain behind the @ of the sender. Never the address, never a name.
  from_domain text
    constraint gmail_messages_domain check (
      from_domain is null or (char_length(from_domain) <= 253 and from_domain ~ '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$'
        and from_domain !~ '@' and position('.' in from_domain) > 0)),
  -- Whether the user sent it.
  mine boolean not null,
  -- Whether it is mail sent to many: it names a list, or says it is bulk or automatic.
  bulk boolean not null,
  -- Gmail's own sorting of the mail.
  category text
    constraint gmail_messages_category check (
      category is null or category in ('personal', 'social', 'promotions', 'updates', 'forums')),
  -- Gmail's own marks for a purchase and for a reservation.
  purchase boolean not null default false,
  reservation boolean not null default false,
  inbox boolean not null,
  unread boolean not null,
  starred boolean not null,
  important boolean not null,
  -- auth: a mail about signing in (a code, a password reset, a security notice).
  kind text not null default 'mail'
    constraint gmail_messages_kind check (kind in ('mail', 'auth')),
  -- A line of plain text: no link, no control character, and no four digits in a row
  -- or with single blanks, dots or dashes between them (a code is written "123 456").
  subject text
    constraint gmail_messages_subject check (
      subject is null or (char_length(subject) between 1 and 200 and subject !~ '://'
        and subject !~ '[\u0001-\u001f\u007f]' and subject !~ '[0-9]([[:space:].-]?[0-9]){3}')),
  -- The read that saw this row last.
  read_id uuid not null,
  read_at timestamptz not null default now(),
  primary key (user_id, message_id),
  -- A mail about signing in is a time and a domain only.
  constraint gmail_messages_auth_has_no_subject check (kind <> 'auth' or subject is null),
  -- What the user wrote is not kept.
  constraint gmail_messages_mine_has_no_subject check (not mine or subject is null),
  -- Neither is what a social network says about other people.
  constraint gmail_messages_social_has_no_subject check (category is distinct from 'social' or subject is null),
  -- A subject is what a shop or a venue wrote: promotions, and what Gmail itself marks
  -- as a purchase or a reservation. Nothing else.
  constraint gmail_messages_subject_is_a_companys check (
    subject is null or category = 'promotions' or purchase or reservation)
);
comment on table public.gmail_messages is
  'An index of a user''s Gmail as the last read saw it: time, sender''s domain, Gmail''s labels, and the subject line of promotions, purchases and reservations. No body and no address.';
create index gmail_messages_time on public.gmail_messages (user_id, sent_at);
create index gmail_messages_sender on public.gmail_messages (user_id, from_domain);

create table public.gmail_reads (
  user_id uuid not null references auth.users (id) on delete cascade,
  google_sub text not null
    constraint gmail_reads_sub check (google_sub ~ '^[0-9]{1,40}$'),
  read_id uuid not null,
  -- Mail that came after read_from, up to read_to.
  read_from timestamptz not null,
  read_to timestamptz not null,
  -- Rows this read has kept so far.
  messages integer not null default 0 constraint gmail_reads_messages check (messages >= 0),
  done boolean not null default false,
  -- True when the mailbox held more than one read takes: the oldest mail is missing.
  cut_short boolean not null default false,
  started_at timestamptz not null default now(),
  -- When the read ended.
  read_at timestamptz,
  primary key (user_id, read_id),
  constraint gmail_reads_window check (read_to > read_from),
  constraint gmail_reads_done_has_an_end check (done = (read_at is not null))
);
comment on table public.gmail_reads is
  'The reads of a user''s Gmail: the last one that ended and, beside it, the one in progress.';
-- One of each for a user, and no more.
create unique index gmail_reads_one_done on public.gmail_reads (user_id) where done;
create unique index gmail_reads_one_in_progress on public.gmail_reads (user_id) where not done;

-- The ids Gmail itself marks as a purchase or a reservation, for the read in progress.
-- They are asked for before the mail is, so that a page of rows can be judged against
-- them. They go when the read ends or is given up.
create table public.gmail_read_marks (
  user_id uuid not null references auth.users (id) on delete cascade,
  read_id uuid not null,
  message_id text not null
    constraint gmail_read_marks_id check (message_id ~ '^[0-9A-Za-z_-]{1,64}$'),
  flag text not null
    constraint gmail_read_marks_flag check (flag in ('purchase', 'reservation')),
  primary key (user_id, read_id, message_id, flag)
);
comment on table public.gmail_read_marks is
  'Gmail''s own marks for the read of a user''s Gmail that is in progress: ids only.';

alter table public.gmail_messages enable row level security;
alter table public.gmail_reads enable row level security;
alter table public.gmail_read_marks enable row level security;
revoke all on table public.gmail_messages, public.gmail_reads, public.gmail_read_marks
  from public, anon, authenticated, service_role;
-- The pipeline's role reads what was kept (the persona is made from it later). It writes
-- through the four functions below only, which run with their owner's rights. The marks
-- of a read in progress are nobody's to read.
grant select on table public.gmail_messages, public.gmail_reads to service_role;

-- ---------------------------------------------------------------------------------------
-- A read is kept only for the connection it is made with.

-- The Google account of the user's connection, when it is the one the token came from,
-- is connected and may read the mail. The row is locked to the end of the transaction:
-- the account cannot change under a page that is being kept.
create function public.gmail_connection(p_user_id uuid, p_token_secret uuid)
returns text
language plpgsql security definer set search_path = ''
as $$
declare
  v_sub text;
begin
  select c.google_sub into v_sub from public.google_connections c
  where c.user_id = p_user_id and c.status = 'connected'
    and c.token_secret = p_token_secret
    and 'https://www.googleapis.com/auth/gmail.readonly' = any (c.scopes)
  for no key update;
  if v_sub is null then
    raise exception 'this is not the connection the mail was read with';
  end if;
  return v_sub;
end;
$$;

-- Begins a read (p_read_id is null) or says that a page belongs to one. The window of a
-- read is set when it begins and does not change. A read that has ended is told as
-- done: the caller that did not hear the end asks again and hears it now.
create function public.gmail_read_open(
  p_user_id uuid, p_token_secret uuid, p_read_id uuid, p_from timestamptz, p_to timestamptz
)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_sub text;
  v_read public.gmail_reads%rowtype;
begin
  v_sub := public.gmail_connection(p_user_id, p_token_secret);
  if p_read_id is null then
    if p_from is null or p_to is null or p_to <= p_from then
      raise exception 'the read has no window';
    end if;
    -- A read that was in progress is given up: its pages are refused from here on. The
    -- record of the last read that ended stays.
    delete from public.gmail_reads r where r.user_id = p_user_id and not r.done;
    delete from public.gmail_read_marks k where k.user_id = p_user_id;
    insert into public.gmail_reads as r
      (user_id, google_sub, read_id, read_from, read_to, messages, done, cut_short, started_at, read_at)
    values (p_user_id, v_sub, gen_random_uuid(), p_from, p_to, 0, false, false, now(), null)
    returning r.* into v_read;
  else
    select * into v_read from public.gmail_reads r
    where r.user_id = p_user_id and r.read_id = p_read_id and r.google_sub = v_sub;
    if not found then
      raise exception 'this is not the read in progress';
    end if;
  end if;
  return jsonb_build_object(
    'read_id', v_read.read_id, 'from', v_read.read_from, 'to', v_read.read_to,
    'messages', v_read.messages, 'cut_short', v_read.cut_short, 'done', v_read.done);
end;
$$;

-- One page of rows. A row that is already there is written over: a page may be sent
-- twice. A read takes 50,000 rows and is then marked cut short. Whether a mail is a
-- purchase or a reservation is looked up among the ids Gmail marked, and a subject is
-- kept only for promotions and for those two: any other subject is dropped here.
create function public.gmail_read_keep(
  p_user_id uuid, p_token_secret uuid, p_read_id uuid, p_messages jsonb
)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_sub text;
  v_read public.gmail_reads%rowtype;
  v_total integer;
begin
  v_sub := public.gmail_connection(p_user_id, p_token_secret);
  if p_messages is null or jsonb_typeof(p_messages) <> 'array' then
    raise exception 'messages must be a list';
  end if;
  if jsonb_array_length(p_messages) > 500 then
    raise exception 'too many messages for one page';
  end if;
  select * into v_read from public.gmail_reads r
  where r.user_id = p_user_id and r.read_id = p_read_id and r.google_sub = v_sub and not r.done
  for update;
  if not found then
    raise exception 'this is not the read in progress';
  end if;
  if v_read.messages >= 50000 then
    raise exception 'the read is full';
  end if;

  -- A value of the wrong kind, or one a column refuses, fails the whole page: nothing is
  -- kept from a page that is not understood (a row with no time is one). A mail from
  -- before the window is not kept.
  insert into public.gmail_messages as m
    (user_id, google_sub, message_id, thread_id, sent_at, from_domain, mine, bulk, category,
     purchase, reservation, inbox, unread, starred, important, kind, subject, read_id, read_at)
  select p_user_id, v_sub, r.message_id, r.thread_id, r.sent_at, r.from_domain, r.mine, r.bulk, r.category,
         k.purchase, k.reservation, r.inbox, r.unread, r.starred, r.important, coalesce(r.kind, 'mail'),
         case when r.category = 'promotions' or k.purchase or k.reservation then r.subject end,
         p_read_id, now()
  from jsonb_to_recordset(p_messages) as r(
    message_id text, thread_id text, sent_at timestamptz, from_domain text, mine boolean, bulk boolean,
    category text, inbox boolean, unread boolean, starred boolean, important boolean, kind text, subject text)
  cross join lateral (
    select
      exists (select 1 from public.gmail_read_marks g where g.user_id = p_user_id and g.read_id = p_read_id
              and g.message_id = r.message_id and g.flag = 'purchase') as purchase,
      exists (select 1 from public.gmail_read_marks g where g.user_id = p_user_id and g.read_id = p_read_id
              and g.message_id = r.message_id and g.flag = 'reservation') as reservation
  ) k
  where r.sent_at is null or r.sent_at >= v_read.read_from
  on conflict (user_id, message_id) do update
    set google_sub = excluded.google_sub, thread_id = excluded.thread_id, sent_at = excluded.sent_at,
        from_domain = excluded.from_domain, mine = excluded.mine, bulk = excluded.bulk,
        category = excluded.category, purchase = excluded.purchase, reservation = excluded.reservation, inbox = excluded.inbox,
        unread = excluded.unread, starred = excluded.starred, important = excluded.important,
        kind = excluded.kind, subject = excluded.subject, read_id = excluded.read_id, read_at = excluded.read_at;

  select count(*) into v_total from public.gmail_messages m
  where m.user_id = p_user_id and m.read_id = p_read_id;
  update public.gmail_reads r
    set messages = v_total, cut_short = r.cut_short or v_total >= 50000
  where r.user_id = p_user_id and r.read_id = p_read_id;
  return jsonb_build_object('messages', v_total, 'full', v_total >= 50000);
end;
$$;

-- The ids Gmail itself marks as a purchase or a reservation. They are taken before the
-- mail is: a page of rows is judged against them when it is kept.
create function public.gmail_read_mark(
  p_user_id uuid, p_token_secret uuid, p_read_id uuid, p_flag text, p_ids jsonb
)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_sub text;
  v_marked integer;
begin
  v_sub := public.gmail_connection(p_user_id, p_token_secret);
  if p_flag is null or p_flag not in ('purchase', 'reservation') then
    raise exception 'there is no such mark';
  end if;
  if p_ids is null or jsonb_typeof(p_ids) <> 'array' then
    raise exception 'ids must be a list';
  end if;
  if jsonb_array_length(p_ids) > 500 then
    raise exception 'too many ids for one page';
  end if;
  perform 1 from public.gmail_reads r
  where r.user_id = p_user_id and r.read_id = p_read_id and r.google_sub = v_sub and not r.done
  for update;
  if not found then
    raise exception 'this is not the read in progress';
  end if;
  -- A read takes marks for as many mails as it takes mails.
  if (select count(*) from public.gmail_read_marks k where k.user_id = p_user_id and k.read_id = p_read_id) >= 100000 then
    raise exception 'the read holds all the marks it takes';
  end if;

  insert into public.gmail_read_marks (user_id, read_id, message_id, flag)
  select distinct p_user_id, p_read_id, i.id, p_flag from jsonb_array_elements_text(p_ids) as i(id)
  on conflict do nothing;
  get diagnostics v_marked = row_count;
  return jsonb_build_object('marked', v_marked);
end;
$$;

-- Ends the read. What it did not see is no longer in the mailbox, or is older than the
-- window: those rows go.
create function public.gmail_read_finish(p_user_id uuid, p_token_secret uuid, p_read_id uuid)
returns jsonb
language plpgsql security definer set search_path = ''
as $$
declare
  v_sub text;
  v_read public.gmail_reads%rowtype;
  v_total integer;
begin
  v_sub := public.gmail_connection(p_user_id, p_token_secret);
  select * into v_read from public.gmail_reads r
  where r.user_id = p_user_id and r.read_id = p_read_id and r.google_sub = v_sub and not r.done
  for update;
  if not found then
    raise exception 'this is not the read in progress';
  end if;

  delete from public.gmail_messages m where m.user_id = p_user_id and m.read_id <> p_read_id;
  delete from public.gmail_read_marks k where k.user_id = p_user_id;
  -- The record of the read before gives way to this one.
  delete from public.gmail_reads r where r.user_id = p_user_id and r.read_id <> p_read_id;
  select count(*) into v_total from public.gmail_messages m where m.user_id = p_user_id;
  update public.gmail_reads r
    set messages = v_total, done = true, read_at = now()
  where r.user_id = p_user_id and r.read_id = p_read_id;
  return jsonb_build_object(
    'messages', v_total, 'cut_short', v_read.cut_short, 'from', v_read.read_from, 'to', v_read.read_to);
end;
$$;

-- ---------------------------------------------------------------------------------------
-- The index goes with the Google connection it was read from.

create function public.gmail_forget()
returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  -- The connection is removed, names another Google account now, or was made again
  -- without the mail.
  if tg_op = 'DELETE' or new.google_sub is distinct from old.google_sub
     or not ('https://www.googleapis.com/auth/gmail.readonly' = any (new.scopes)) then
    delete from public.gmail_messages m where m.user_id = old.user_id;
    delete from public.gmail_reads r where r.user_id = old.user_id;
    delete from public.gmail_read_marks k where k.user_id = old.user_id;
  end if;
  return null;
end;
$$;

create trigger gmail_forget
  after delete or update of google_sub, scopes on public.google_connections
  for each row execute function public.gmail_forget();

revoke all on function public.gmail_connection(uuid, uuid) from public, anon, authenticated, service_role;
revoke all on function public.gmail_read_open(uuid, uuid, uuid, timestamptz, timestamptz) from public, anon, authenticated;
revoke all on function public.gmail_read_keep(uuid, uuid, uuid, jsonb) from public, anon, authenticated;
revoke all on function public.gmail_read_mark(uuid, uuid, uuid, text, jsonb) from public, anon, authenticated;
revoke all on function public.gmail_read_finish(uuid, uuid, uuid) from public, anon, authenticated;
revoke all on function public.gmail_forget() from public, anon, authenticated, service_role;
grant execute on function public.gmail_read_open(uuid, uuid, uuid, timestamptz, timestamptz) to service_role;
grant execute on function public.gmail_read_keep(uuid, uuid, uuid, jsonb) to service_role;
grant execute on function public.gmail_read_mark(uuid, uuid, uuid, text, jsonb) to service_role;
grant execute on function public.gmail_read_finish(uuid, uuid, uuid) to service_role;

-- ---------------------------------------------------------------------------------------
-- One place that says what was read from every source.

-- A source keeps its own reads table, in its own shape. This view puts them side by
-- side: the source, who provides it, how much is kept, of when. A new source adds its
-- lines here. It runs with the rights of whoever asks, so it shows no more than the
-- tables under it do.
create view public.source_reads
with (security_invoker = true)
as
  select c.user_id, 'google_calendar'::text as source, 'google'::text as provider,
         c.events as kept, c.read_from, c.read_to, c.cut_short, true as done, c.read_at
  from public.google_calendar_reads c
  union all
  -- The last read of the mail that ended, or the one in progress when none has.
  select g.user_id, 'gmail'::text, 'google'::text,
         g.messages, g.read_from, g.read_to, g.cut_short, g.done, coalesce(g.read_at, g.started_at)
  from public.gmail_reads g
  where g.done or not exists (select 1 from public.gmail_reads d where d.user_id = g.user_id and d.done);
comment on view public.source_reads is
  'What was read for a user from every source: one line for a source, over each source''s own reads table.';
revoke all on table public.source_reads from public, anon, authenticated, service_role;
grant select on table public.source_reads to service_role;
