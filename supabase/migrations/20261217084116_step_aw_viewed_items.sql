-- Step AW: what a person looked at on a shop (a recently viewed list) is stored once.
--
-- The reader now reads a recently viewed page of the approved list as well as the order
-- pages and the saved-items pages, and stores each item as an event of type viewed. The
-- page shows no date for an item, so the event carries the day of the read.
--
-- A viewed item is stored once: its item_ref is built by code from the page's address
-- and the item's name, so a later read of the same list adds nothing.
--
-- Nothing else changes here. No check on events is widened: the type viewed was allowed
-- from the first schema. persona_words and persona_events are not replaced in this file.

create unique index events_session_viewed_once
  on public.events (user_id, site, item_ref)
  where collector = 'session' and type = 'viewed';
