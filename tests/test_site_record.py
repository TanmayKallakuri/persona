import unittest
from datetime import date

from persona.site_record import validate_site_record

HOST = "shop.example.com"


def record(**changes):
    base = {
        "summary": "A demo shop. An account holds orders, addresses and a wishlist.",
        "signin_url": "https://shop.example.com/login",
        "account_map": {"register": "https://shop.example.com/register"},
        "forbidden_patterns": ["cart/add", "checkout", "logout"],
        "agent_policy_quote": None,
        "agent_policy_checked_at": date.today().isoformat(),
        "collector_order": ["session"],
    }
    base.update(changes)
    return base


class SiteRecordTest(unittest.TestCase):
    def test_a_good_record_passes(self):
        self.assertEqual(validate_site_record(record(), HOST), [])

    def test_a_url_on_another_host_fails(self):
        self.assertTrue(validate_site_record(record(signin_url="https://evil.example.net/login"), HOST))
        bad_map = {"orders": "https://other.example.com/orders"}
        self.assertTrue(validate_site_record(record(account_map=bad_map), HOST))

    def test_a_missing_field_fails(self):
        incomplete = record()
        del incomplete["signin_url"]
        self.assertTrue(validate_site_record(incomplete, HOST))


if __name__ == "__main__":
    unittest.main()
