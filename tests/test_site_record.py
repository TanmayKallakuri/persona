import unittest
from datetime import date

from persona.site_record import stamp_site_record, validate_site_record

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

    def test_an_http_sign_in_address_fails(self):
        problems = validate_site_record(record(signin_url="http://shop.example.com/login"), HOST)
        self.assertEqual(problems, ["signin_url is not a URL on shop.example.com"])
        bad_map = {"orders": "http://shop.example.com/orders"}
        self.assertTrue(validate_site_record(record(account_map=bad_map), HOST))

    def test_a_stamped_record_passes_for_its_date_whatever_today_is(self):
        from_the_model = record()
        del from_the_model["agent_policy_checked_at"]
        del from_the_model["collector_order"]
        self.assertTrue(validate_site_record(from_the_model, HOST))  # the two fields are missing

        day = date(2001, 2, 3)
        stamped = stamp_site_record(from_the_model, day)
        self.assertEqual(stamped["agent_policy_checked_at"], "2001-02-03")
        self.assertEqual(stamped["collector_order"], ["session"])
        self.assertNotIn("collector_order", from_the_model)  # the given record is not changed
        self.assertEqual(validate_site_record(stamped, HOST, day), [])
        self.assertEqual(
            validate_site_record(stamped, HOST), ["agent_policy_checked_at is not today's date"]
        )
        # Whatever the model wrote in those fields is replaced.
        wrong = stamp_site_record(record(agent_policy_checked_at="1999-01-01", collector_order=["email"]), day)
        self.assertEqual(validate_site_record(wrong, HOST, day), [])


if __name__ == "__main__":
    unittest.main()
