-- Step AG: Plaid's test bank is a practice site.
--
-- What Plaid's Sandbox gives is made-up spending. Marked as practice, the line
-- plaid_sandbox is left out of every persona, like the practice shops. Said by a founder
-- (Phoenix, 16 December 2026). The line plaid, for real banks, is not touched.

update public.site_registry set practice = true where site = 'plaid_sandbox';
