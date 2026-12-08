import sys
import unittest

from persona.guards import check_click, check_navigate

HOST = "shop.example.com"
PAGE = "https://shop.example.com/products"


class NavigateGuardTest(unittest.TestCase):
    def test_same_host_url_is_allowed(self):
        self.assertTrue(check_navigate("https://shop.example.com/account/login", HOST).allowed)

    def test_another_host_is_refused(self):
        self.assertFalse(check_navigate("https://other.example.com/", HOST).allowed)
        self.assertFalse(check_navigate("https://example.com/", HOST).allowed)

    def test_forbidden_pattern_is_refused(self):
        for url in (
            "https://shop.example.com/cart/add?id=1",
            "https://shop.example.com/add-to-cart/7",
            "https://shop.example.com/index.php?route=checkout/checkout",
            "https://shop.example.com/index.php?route=account/logout",
            "https://shop.example.com/wishlist/remove/3",
            "https://shop.example.com/address/delete?id=2",
        ):
            self.assertFalse(check_navigate(url, HOST).allowed, url)


class ClickGuardTest(unittest.TestCase):
    def click(self, **element):
        return check_click(element, HOST, PAGE).allowed

    def test_link_to_another_host_is_refused(self):
        self.assertFalse(self.click(tag="a", role="link", name="Partner", href="https://other.example.com/"))

    def test_button_not_on_the_allowlist_is_refused(self):
        self.assertFalse(self.click(tag="button", role="button", name="Add to cart"))

    def test_text_input_is_refused(self):
        self.assertFalse(self.click(tag="input", role="textbox", name="Email", type="text"))

    def test_same_host_link_is_allowed(self):
        self.assertTrue(self.click(tag="a", role="link", name="My account", href="/account"))

    def test_button_named_next_is_allowed(self):
        self.assertTrue(self.click(tag="button", role="button", name="Next"))

    def test_guards_import_nothing_from_browser_use(self):
        self.assertNotIn("browser_use", sys.modules)


if __name__ == "__main__":
    unittest.main()
