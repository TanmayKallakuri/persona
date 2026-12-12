-- Step M: the site row eBay's events hang on. eBay is read only through its own API, with
-- the account holder's own token. No browser agent runs on this site.
insert into public.site_registry (site, summary, export_method, collector_order)
values (
  'ebay',
  'eBay buyer account. Read only through eBay''s Trading API, with the account holder''s own token. No browser agent runs on this site.',
  '{"kind": "official_api", "call": "Trading API GetOrders, buyer role", "reach": "the last 90 days"}'::jsonb,
  array['api']
)
on conflict (site) do nothing;
