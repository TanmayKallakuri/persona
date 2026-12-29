"""The list of real sites (persona/sites.toml): what a merged entry has to be. The backend
checks the addresses and hosts again when it takes the list."""

import re
import unittest

from persona.guards import (
    allowed_hosts_ok,
    approved_address,
    covered,
    host_of,
    read_page,
)
from persona.mapping import OWN_SITES, SIGNIN_PAGES, SITES

FIELDS = {"name", "summary", "logins", "signin", "check", "read", "hosts"}
DOMAIN = re.compile(r"([a-z0-9-]+\.)+[a-z]{2,}")


class SitesTest(unittest.TestCase):
    def test_every_entry_is_whole_and_its_addresses_and_hosts_are_ones_the_reader_takes(self):
        self.assertTrue(OWN_SITES)
        for site, entry in OWN_SITES.items():
            with self.subTest(site):
                self.assertRegex(site, r"\A[a-z0-9]{1,40}\Z")
                self.assertEqual(set(entry), FIELDS)
                self.assertTrue(1 <= len(entry["name"]) <= 60 and entry["summary"].strip())
                self.assertTrue(entry["logins"] and all(DOMAIN.fullmatch(domain) for domain in entry["logins"]))
                self.assertTrue(allowed_hosts_ok(entry["hosts"]))
                host = host_of(entry["check"])
                self.assertTrue(covered(host, entry["hosts"]))
                for address in (entry["signin"], entry["check"], *entry["read"]):
                    self.assertTrue(address.startswith("https://"))
                    self.assertEqual(host_of(address), host)
                self.assertFalse(entry["read"][0].endswith("/*"))  # a dream starts there
                self.assertTrue(approved_address(entry["check"], entry["read"]))
                # The first page is one whose text is read, or the list of the pages that are.
                pages = [address.replace("/*", "/1") for address in entry["read"]]
                self.assertTrue(any(read_page(page, entry["read"]) for page in pages))

    def test_the_list_is_all_a_new_site_needs(self):
        for site, entry in OWN_SITES.items():
            self.assertEqual(SIGNIN_PAGES[site], (entry["signin"], entry["check"]))
            self.assertEqual(SITES[site], f"https://{host_of(entry['check'])}/")

    def test_no_domain_is_two_sites(self):
        """A login in a password file belongs to one site, by its domain."""
        domains = [domain for entry in OWN_SITES.values() for domain in entry["logins"]]
        for one in domains:
            self.assertEqual([other for other in domains if one == other or one.endswith(f".{other}")], [one])


if __name__ == "__main__":
    unittest.main()
