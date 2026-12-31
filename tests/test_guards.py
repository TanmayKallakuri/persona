import sys
import unittest

from persona.guards import (
    NAVIGATION_BUTTON_NAMES,
    PAGE_KINDS,
    REASON_CODES,
    ReadAddresses,
    allowed_hosts_ok,
    block_kind,
    check_arguments,
    check_click,
    check_landing,
    check_navigate,
    history_page,
    kinds_ok,
    order_page,
    page_kind,
    read_page,
    saved_page,
    viewed_page,
    watched_page,
)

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
            "https://shop.example.com/sign-out",
            "https://shop.example.com/account?do=SignOut",
            "https://shop.example.com/logoff",
            "https://shop.example.com/orders/7/cancel",
            "https://shop.example.com/membership/cancel-membership",
            "https://shop.example.com/mail/unsubscribe?u=1",
            "https://shop.example.com/bill/pay",
            "https://shop.example.com/pay-now",
            "https://shop.example.com/payment/start",
            "https://shop.example.com/orders/7/buy-again",
            "https://shop.example.com/buy/7",
            "https://shop.example.com/orders/7/reorder",
            "https://shop.example.com/account/close-account",
        ):
            self.assertFalse(check_navigate(url, HOST).allowed, url)
        # The short words count only when they stand alone.
        for url in (
            "https://shop.example.com/preorders", "https://shop.example.com/repayable", "https://shop.example.com/buyers",
            "https://shop.example.com/account/subscriptions", "https://shop.example.com/orders",
        ):  # fmt: skip
            self.assertTrue(check_navigate(url, HOST).allowed, url)

    def test_http_is_refused_with_its_code(self):
        decision = check_navigate("http://shop.example.com/account", HOST)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, "url_not_https")

    def test_each_refusal_returns_its_code(self):
        for url, code in (
            ("https://shop.example.com/a\\b", "url_bad_character"),
            ("https://shop.example.com/a b", "url_bad_character"),
            ("https://shop.example.com:port/", "url_not_parsed"),
            ("ftp://shop.example.com/", "url_not_https"),
            ("javascript:void(0)", "url_not_https"),
            ("", "url_not_https"),
            ("https://shop.example.com:8443/", "url_port"),
            ("https://shop.example.com:80/", "url_port"),
            ("https://other.example.com/", "url_off_site"),
            ("https://shop.example.com/index.php?route=checkout/checkout", "url_forbidden_pattern"),
        ):
            decision = check_navigate(url, HOST)
            self.assertFalse(decision.allowed, url)
            self.assertEqual(decision.code, code, url)
        # Nothing is trimmed: the address is judged as the value that would be opened.
        for url, code in (
            (" https://shop.example.com/account", "url_bad_character"),
            ("https://shop.example.com/account\n", "url_bad_character"),
            ("\u00a0https://shop.example.com/account", "url_not_https"),
        ):
            self.assertEqual(check_navigate(url, HOST).code, code, repr(url))
        allowed = check_navigate("https://shop.example.com:443/account", HOST)
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.code, "")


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

    def test_toggle_navigation_and_toggle_menu_buttons_are_allowed(self):
        self.assertTrue(self.click(tag="button", role="button", name="Toggle navigation"))
        self.assertTrue(self.click(tag="button", role="button", name="Toggle menu"))
        self.assertFalse(self.click(tag="button", role="button", name="Toggle wishlist"))
        self.assertFalse(self.click(tag="button", role="button", name="Toggle navigation now"))

    def code(self, **element):
        decision = check_click(element, HOST, PAGE)
        self.assertFalse(decision.allowed, element)
        return decision.code

    def test_each_refusal_returns_its_code(self):
        link = {"tag": "a", "role": "link", "name": "A link"}
        button = {"tag": "button", "role": "button"}
        self.assertEqual(self.code(**button, name="Close", in_frame=True), "element_in_frame")
        self.assertEqual(self.code(**link, href="/account", in_frame=True), "element_in_frame")
        self.assertEqual(self.code(tag="input", name="Close", in_frame=True), "element_in_frame")
        for tag in ("input", "select", "textarea", "option", "form"):
            self.assertEqual(self.code(tag=tag, name="Next"), "element_not_clickable", tag)
        self.assertEqual(self.code(tag="div", role="", name="Next"), "element_not_clickable")
        self.assertEqual(self.code(tag="a", role="link", name="No href"), "element_not_clickable")
        self.assertEqual(self.code(**link, href="/a\\b"), "url_bad_character")
        self.assertEqual(self.code(**link, href="/account", target="_blank"), "link_new_tab")
        self.assertEqual(self.code(**link, href="http://shop.example.com/account"), "url_not_https")
        self.assertEqual(self.code(**link, href="javascript:void(0)"), "url_not_https")
        self.assertEqual(self.code(**link, href="https://shop.example.com:8443/"), "url_port")
        self.assertEqual(self.code(**link, href="https://other.example.com/"), "url_off_site")
        self.assertEqual(self.code(**link, href="/cart/add?id=1"), "url_forbidden_pattern")
        self.assertEqual(self.code(**link, href="#top"), "link_same_page")
        self.assertEqual(self.code(**button, name="Add to cart"), "button_not_listed")
        self.assertEqual(self.code(**button, name=""), "button_not_listed")
        self.assertEqual(self.code(**button, name="Next", in_form=True), "button_in_form")
        self.assertEqual(
            self.code(**button, name="Next", in_form=True, type="submit"), "button_in_form"
        )
        self.assertTrue(check_click({**button, "name": "Next", "in_form": True, "type": "button"}, HOST, PAGE).allowed)

    def test_every_listed_button_name_is_allowed_in_any_case_and_with_a_symbol(self):
        self.assertEqual(len(NAVIGATION_BUTTON_NAMES), 15)
        for name in NAVIGATION_BUTTON_NAMES:
            for shown in (name, name.upper(), name.title(), f"{name} \u00bb", f"  {name}!", f"\u2630 {name}"):
                self.assertTrue(self.click(tag="button", role="button", name=shown), shown)
                self.assertTrue(self.click(tag="div", role="button", name=shown), shown)

    def test_a_button_is_not_allowed_by_its_first_word(self):
        for name in (
            "Close ad", "Close account", "Accept offer", "Show password", "Next day delivery",
            "Show", "Expand", "More options", "Menu item",
        ):  # fmt: skip
            self.assertEqual(self.code(tag="button", role="button", name=name), "button_not_listed", name)

    def test_guards_import_nothing_from_browser_use(self):
        self.assertNotIn("browser_use", sys.modules)


class BlockCheckTest(unittest.TestCase):
    def page(self, **probe):
        return block_kind({"status": 200, "challenge": False, "captcha_visible": False,
                           "text_chars": 5000, **probe})  # fmt: skip

    def test_a_normal_page_is_not_a_block(self):
        self.assertEqual(self.page(), "")
        self.assertEqual(block_kind({}), "")

    def test_http_403_and_429_are_blocks(self):
        self.assertEqual(self.page(status=403), "http_403")
        self.assertEqual(self.page(status=429), "http_429")

    def test_a_challenge_page_is_a_block(self):
        self.assertEqual(self.page(challenge=True, text_chars=40), "challenge")

    def test_a_captcha_widget_on_a_page_with_content_is_not_a_block(self):
        self.assertEqual(self.page(captcha_visible=True, text_chars=200), "")
        self.assertEqual(self.page(captcha_visible=True, text_chars=5000), "")

    def test_a_visible_captcha_with_little_other_text_is_a_block(self):
        self.assertEqual(self.page(captcha_visible=True, text_chars=199), "captcha")
        self.assertEqual(self.page(captcha_visible=True, text_chars=None), "captcha")

    def test_a_hidden_captcha_frame_is_not_a_block(self):
        self.assertEqual(self.page(captcha_visible=False, text_chars=0), "")


class ArgumentsTest(unittest.TestCase):
    def test_allowed_arguments_are_recorded_and_absent_ones_are_not(self):
        for name, params, recorded in (
            ("navigate", {"url": "https://shop.example.com/" + "a" * 600}, {"url": ("https://shop.example.com/" + "a" * 600)[:500]}),
            ("navigate", {"url": "https://shop.example.com/", "new_tab": False}, {"url": "https://shop.example.com/"}),
            ("click", {"index": 4}, {}),
            ("scroll", {}, {}),
            ("scroll", {"down": False, "pages": 0.5, "index": None}, {"down": False, "pages": 0.5, "index": None}),
            ("scroll", {"pages": 10, "index": 3}, {"pages": 10, "index": 3}),
            ("extract", {"query": "q" * 1000}, {"query": "q" * 200}),
            (
                "extract",
                {"query": "links", "extract_links": True, "extract_images": False, "start_from_char": 0,
                 "already_collected": [], "output_schema": None},
                {"query": "links", "extract_links": True, "extract_images": False, "start_from_char": 0},
            ),
            ("wait", {}, {}),
            ("wait", {"seconds": 15}, {"seconds": 15}),
            ("done", {"data": {"summary": "secret"}}, {}),
            ("done", {"data": {}, "success": False, "files_to_display": []}, {"success": False}),
            ("done", {"data": {}, "files_to_display": None}, {}),
        ):  # fmt: skip
            decision, args = check_arguments(name, params)
            self.assertTrue(decision.allowed, (name, params, decision.reason))
            self.assertEqual(args, recorded, (name, params))

    def test_an_unknown_or_out_of_range_argument_is_refused_not_raised(self):
        for name, params, argument in (
            ("navigate", {}, "url"),
            ("navigate", {"url": 5}, "url"),
            ("navigate", {"url": "https://shop.example.com/", "new_tab": "yes"}, "new_tab"),
            ("navigate", {"url": "https://shop.example.com/", "extra": 1}, "unknown"),
            ("click", {}, "index"),
            ("click", {"index": 0}, "index"),
            ("click", {"index": True}, "index"),
            ("click", {"index": "4"}, "index"),
            ("click", {"index": 4.0}, "index"),
            ("click", {"coordinate_x": 10, "coordinate_y": 20}, "unknown"),
            ("click", {"index": 4, "coordinate_x": 10}, "unknown"),
            ("scroll", {"pages": 1000}, "pages"),
            ("scroll", {"pages": 0}, "pages"),
            ("scroll", {"pages": True}, "pages"),
            ("scroll", {"pages": float("nan")}, "pages"),
            ("scroll", {"pages": "2"}, "pages"),
            ("scroll", {"down": 1}, "down"),
            ("scroll", {"index": 0}, "index"),
            ("scroll", {"made_up_speed": 3}, "unknown"),
            ("extract", {}, "query"),
            ("extract", {"query": ""}, "query"),
            ("extract", {"query": "q" * 1001}, "query"),
            ("extract", {"query": ["q"]}, "query"),
            ("extract", {"query": "q", "extract_links": "true"}, "extract_links"),
            ("extract", {"query": "q", "extract_images": 1}, "extract_images"),
            ("extract", {"query": "q", "start_from_char": -1}, "start_from_char"),
            ("extract", {"query": "q", "start_from_char": 5_000_001}, "start_from_char"),
            ("extract", {"query": "q", "already_collected": ["x"] * 101}, "already_collected"),
            ("extract", {"query": "q", "already_collected": ["x" * 501]}, "already_collected"),
            ("extract", {"query": "q", "already_collected": ["x", 5]}, "already_collected"),
            ("extract", {"query": "q", "already_collected": "x"}, "already_collected"),
            ("extract", {"query": "q", "already_collected": None}, "already_collected"),
            ("extract", {"query": "q", "output_schema": {"type": "object"}}, "output_schema"),
            ("wait", {"seconds": 0}, "seconds"),
            ("wait", {"seconds": 3600}, "seconds"),
            ("wait", {"seconds": 2.5}, "seconds"),
            ("done", {}, "data"),
            ("done", {"data": "text"}, "data"),
            ("done", {"data": {}, "success": "yes"}, "success"),
            ("done", {"data": {}, "files_to_display": ["a.txt"]}, "files_to_display"),
            ("done", {"data": {}, "text": "x"}, "unknown"),
            ("scroll", None, "arguments"),
            ("scroll", [1, 2], "arguments"),
        ):  # fmt: skip
            decision, args = check_arguments(name, params)
            self.assertFalse(decision.allowed, (name, params))
            self.assertEqual(decision.code, "args_not_valid", (name, params))
            # Exactly which argument, and nothing else: never a value or a made-up name.
            self.assertEqual(args, {"argument": argument}, (name, params))

    def test_already_collected_is_allowed_within_limits_and_only_counted(self):
        items = ["made-up item one", "made-up item two", "https://shop.example.com/made-up"]
        decision, args = check_arguments("extract", {"query": "q", "already_collected": items})
        self.assertTrue(decision.allowed)
        self.assertEqual(args, {"query": "q", "already_collected_count": 3})
        for collected in (["x"] * 100, ["x" * 500]):
            decision, args = check_arguments("extract", {"query": "q", "already_collected": collected})
            self.assertTrue(decision.allowed)
            self.assertEqual(args["already_collected_count"], len(collected))
        # An empty list is allowed and nothing is recorded for it.
        self.assertEqual(
            check_arguments("extract", {"query": "q", "already_collected": []})[1], {"query": "q"}
        )

    def test_a_recorded_address_holds_no_control_character(self):
        decision, args = check_arguments("navigate", {"url": "https://shop.example.com/a\x00b\x1fc\ud800"})
        self.assertTrue(decision.allowed)  # the shape is fine; check_navigate refuses the address
        self.assertEqual(args, {"url": "https://shop.example.com/a?b?c?"})

    def test_a_new_tab_and_an_unknown_action_have_their_own_codes(self):
        decision, args = check_arguments("navigate", {"url": "https://shop.example.com/", "new_tab": True})
        self.assertEqual((decision.allowed, decision.code), (False, "new_tab"))
        self.assertEqual(args, {"url": "https://shop.example.com/"})
        decision, args = check_arguments("find_text", {"text": "x"})
        self.assertEqual((decision.allowed, decision.code, args), (False, "action_not_available", {}))


class LandingTest(unittest.TestCase):
    def test_a_landing_must_be_https_on_the_sites_host(self):
        self.assertTrue(check_landing("https://shop.example.com/account", HOST).allowed)
        self.assertTrue(check_landing("about:blank", HOST).allowed)
        self.assertTrue(check_landing("chrome-error://chromewebdata/", HOST).allowed)
        for url in ("http://shop.example.com/account", "https://other.example.com/", "http://[bad"):
            decision = check_landing(url, HOST)
            self.assertEqual((decision.allowed, decision.code), (False, "left_site"), url)


class AllowedHostsTest(unittest.TestCase):
    def test_a_list_of_host_names_can_be_used(self):
        twenty = [f"host-{number}.example.com" for number in range(20)]
        for hosts in (
            ["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"],
            ["shop.xn--bcher-kva.example", "*.practicesoftwaretesting.com"],
            twenty,
        ):
            self.assertIs(allowed_hosts_ok(hosts), True, hosts)

    def test_anything_else_is_refused(self):
        twenty_one = [f"host-{number}.example.com" for number in range(21)]
        too_long = "a" * 60 + "." + ".".join(["a" * 61] * 3) + ".example"
        self.assertEqual(len(too_long), 254)
        self.assertIs(allowed_hosts_ok([too_long[1:]]), True)  # 253 characters pass
        for hosts in (
            "a.example.com",
            [],
            twenty_one,
            ["A.example.com"],
            ["https://a.example.com"],
            ["a.example.com:443"],
            ["a.example.com/x"],
            ["8.8.8.8"],
            ["[2001:4860:4860::8888]"],
            ["8.8.4.0/24"],
            ["*"],
            ["*.com"],
            ["api.*.com"],
            ["*.*.example.com"],
            ["localhost"],
            ["a.example.com."],
            ["evil .com"],
            ["a_b.example.com"],
            ["a.example.com", 5],
            ["a.example.com", "a.example.com"],
            [too_long],
            None,
            ("a.example.com",),
            ["a.example.com\n"],
            ["a.example.com", ["b.example.com"]],
        ):
            self.assertIs(allowed_hosts_ok(hosts), False, hosts)


class PageKindTest(unittest.TestCase):
    """What a page holds, for a site whose pages were found after a sign-in."""

    LIST = f"https://{HOST}/my/stuff"

    def kinds(self, kinds: dict, url: str) -> tuple:
        pages = ReadAddresses(list(kinds), kinds)
        said = (order_page(url, pages), saved_page(url, pages), viewed_page(url, pages), watched_page(url, pages))
        self.assertEqual(read_page(url, pages), any(said))
        return page_kind(url, pages), history_page(url, pages)

    def test_the_kind_that_was_found_counts_and_not_the_words_of_the_address(self):
        for kind in PAGE_KINDS:
            self.assertEqual(self.kinds({self.LIST: kind}, self.LIST), (kind, kind == "orders"))
        wishes = f"https://{HOST}/wishlist"
        self.assertEqual(self.kinds({wishes: "watched"}, wishes), ("watched", False))
        # The same addresses as a plain list are read by their words, as before.
        self.assertEqual((page_kind(self.LIST, [self.LIST]), page_kind(wishes, [wishes])), ("", "saved"))

    def test_a_list_of_orders_gives_only_links_when_they_are_read_one_by_one(self):
        kinds = {self.LIST: "orders", f"{self.LIST}/*": "orders", f"https://{HOST}/later": "saved"}
        self.assertEqual(self.kinds(kinds, self.LIST), ("", False))
        self.assertEqual(self.kinds(kinds, f"{self.LIST}/A1"), ("orders", False))
        self.assertEqual(self.kinds(kinds, f"https://{HOST}/later"), ("saved", False))

    def test_a_kind_approves_nothing(self):
        kinds = {self.LIST: "orders"}
        for url in (f"{self.LIST}/A1", f"{self.LIST}?tab=1", "https://other.example.com/my/stuff", None, 5):
            self.assertEqual(self.kinds(kinds, url), ("", False), url)

    def test_kinds_ok(self):
        self.assertTrue(kinds_ok({self.LIST: "orders"}, [self.LIST]))
        for kinds in (
            None, [], {}, {self.LIST: "bank"}, {self.LIST: None}, {self.LIST: ["orders"]},
            {self.LIST: "orders", f"{self.LIST}/*": "orders"}, {f"{self.LIST}/": "orders"},
        ):  # fmt: skip
            self.assertFalse(kinds_ok(kinds, [self.LIST]), kinds)


class ReasonCodesTest(unittest.TestCase):
    def test_every_code_fits_the_form_the_backend_accepts(self):
        self.assertEqual(len(REASON_CODES), 66)
        self.assertEqual(len(set(REASON_CODES)), 66)
        for code in REASON_CODES:
            self.assertRegex(code, r"^[a-z0-9_]{1,40}$")

    def test_every_code_the_guards_return_is_listed(self):
        link = {"tag": "a", "role": "link", "name": "A link"}
        button = {"tag": "button", "role": "button"}
        decisions = [
            check_navigate(url, HOST)
            for url in (
                "https://shop.example.com/a\\b", "https://shop.example.com:port/",
                "http://shop.example.com/", "https://shop.example.com:8443/",
                "https://other.example.com/", "https://shop.example.com/checkout",
            )
        ]  # fmt: skip
        decisions += [
            check_click(element, HOST, PAGE)
            for element in (
                {**button, "name": "Close", "in_frame": True},
                {"tag": "input", "name": "Email"},
                {"tag": "span", "name": "Next"},
                {**link, "href": "/a\\b"},
                {**link, "href": "/account", "target": "_blank"},
                {**link, "href": "https://other.example.com/"},
                {**link, "href": "#top"},
                {**button, "name": "Buy now"},
                {**button, "name": "Next", "in_form": True},
            )
        ]
        decisions += [
            check_arguments("navigate", {"url": "https://shop.example.com/", "new_tab": True})[0],
            check_arguments("scroll", {"pages": 1000})[0],
            check_arguments("evaluate", {})[0],
            check_landing("http://shop.example.com/", HOST),
        ]
        codes = {decision.code for decision in decisions}
        self.assertTrue(all(not decision.allowed for decision in decisions))
        self.assertLessEqual(codes, set(REASON_CODES))
        # Every code the pure guards own was produced above. The rest belong to the worker,
        # to sign-in, to the signed-in reader and to the kept session.
        worker_codes = {
            "element_not_found", "reply_not_valid", "check_failed", "limit_steps",
            "limit_page_loads",
        }  # fmt: skip
        signin_codes = {
            "signin_wrong_host", "signin_form_unclear", "signin_rejected",
            "signin_not_confirmed", "signin_error", "signin_code_not_received", "no_login_stored",
            "puzzle", "phone_code", "question", "signin_view_failed", "person_needed", "user_signin_not_finished", "user_signin_not_confirmed", "user_signin_error",
        }  # fmt: skip
        reader_codes = {
            "address_not_approved", "no_page_opened", "reader_not_finished", "page_blocked",
            "reader_model_not_allowed", "page_not_taken", "extract_timeout",
            "extract_reply_not_valid", "extract_call_failed", "extract_failed",
            "order_page_not_read", "hosts_not_approved", "browser_not_restricted",
            "page_block_not_set", "page_block_lost", "write_blocked",
            "page_incomplete", "page_unreadable", "purchases_rejected", "access_blocked",
            "no_history_found", "find_call_failed", "limit_spend",
            "site_not_read", "orders_from_the_list", "orders_one_by_one",
        }  # fmt: skip
        session_codes = (
            "session_not_signed_in", "no_kept_session", "session_error", "session_not_kept",
        )  # fmt: skip
        self.assertEqual(
            REASON_CODES[-7:-4], ("page_block_not_set", "page_block_lost", "write_blocked")
        )
        self.assertEqual(REASON_CODES[-4:], session_codes)
        self.assertEqual(
            codes,
            set(REASON_CODES) - worker_codes - signin_codes - reader_codes - set(session_codes),
        )


if __name__ == "__main__":
    unittest.main()
