"""Step H: the page block's own rules. No browser: a fake route stands in for Playwright's."""

import asyncio
import unittest

from persona.page_guard import REFUSED_KEPT, PageGuard, address_for_trace, method_for_trace


class FakeRequest:
    def __init__(self, method, url="https://shop.test/api/cancel/123?token=abc#frag"):
        self._method = method
        self.url = url

    @property
    def method(self):
        if isinstance(self._method, BaseException):
            raise self._method
        return self._method


class FakeRoute:
    def __init__(self, method, url=None, continue_error=None, abort_error=None):
        self.request = FakeRequest(method) if url is None else FakeRequest(method, url)
        self.continued = 0
        self.aborted: list[tuple] = []
        self._continue_error, self._abort_error = continue_error, abort_error

    async def continue_(self):
        self.continued += 1
        if self._continue_error:
            raise self._continue_error

    async def abort(self, *arguments):
        self.aborted.append(arguments)
        if self._abort_error:
            raise self._abort_error


def handle(guard: PageGuard, route: FakeRoute) -> FakeRoute:
    asyncio.run(guard._handle(route))
    return route


class AddressForTraceTest(unittest.TestCase):
    def test_only_scheme_host_port_and_the_plain_words_of_the_path_are_kept(self):
        same = (
            "https://shop.test/",
            "https://shop.test",
            "https://shop.test//double//",
            "https://shop.test/api/v12/x",
            "https://shop.test/persona-page-block-check",
            "https://shop.test/api/track.json",
            "https://shop.test/" + "a" * 32,
        )
        cases = {
            "https://user:pw@shop.test:8443/api/cancel/123?token=abc#frag": "https://shop.test:8443/api/cancel/*",
            "https://shop.test/reset/TOKEN123": "https://shop.test/reset/*",
            "https://shop.test/api/v1/cart/8f3a2b9c/items": "https://shop.test/api/v1/cart/*/items",
            "https://shop.test/api/v123/x": "https://shop.test/api/*/x",
            "https://shop.test/Account/Orders": "https://shop.test/*/*",
            "https://shop.test/a%20b/c": "https://shop.test/*/c",
            "https://shop.test/" + "a" * 33: "https://shop.test/*",
            "https://[bad": "",
            **{address: address for address in same},
        }  # fmt: skip
        for address, result in cases.items():
            self.assertEqual(address_for_trace(address), result, address)
        self.assertEqual(address_for_trace("https://shop.test/a?b=c"), "https://shop.test/a")

    def test_a_text_that_cannot_be_parsed_gives_an_empty_text(self):
        self.assertEqual(address_for_trace("https://[bad/a"), "")
        self.assertEqual(address_for_trace("https://shop.test:port/a"), "")

    def test_a_long_address_is_cut_to_300_characters(self):
        long_address = "https://shop.test" + "/word" * 200
        self.assertEqual(len(long_address), 1017)
        self.assertEqual(address_for_trace(long_address), long_address[:300])


class MethodForTraceTest(unittest.TestCase):
    def test_the_four_writes_give_themselves(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(method_for_trace(method), method)

    def test_any_other_method_gives_other(self):
        for method in ("CONNECT", "TRACE", "", "post", "X" * 5000):
            self.assertEqual(method_for_trace(method), "OTHER", method[:10])


class HandleTest(unittest.TestCase):
    def test_a_read_is_passed_on_and_not_counted(self):
        guard = PageGuard()
        for method in ("GET", "HEAD", "OPTIONS"):
            route = handle(guard, FakeRoute(method))
            self.assertEqual((route.continued, route.aborted), (1, []), method)
        self.assertEqual((guard.refused, guard.refused_count, guard._lost), ([], 0, False))

    def test_anything_else_is_failed_and_counted(self):
        listed = (
            ("POST", "POST"), ("PUT", "PUT"), ("PATCH", "PATCH"), ("DELETE", "DELETE"),
            ("post", "POST"), ("CONNECT", "OTHER"), ("", "OTHER"), ("X" * 5000, "OTHER"),
            (RuntimeError("no method"), "OTHER"),
        )  # fmt: skip
        guard = PageGuard()
        for method, _ in listed:
            route = handle(guard, FakeRoute(method))
            self.assertEqual((route.continued, route.aborted), (0, [("blockedbyclient",)]), str(method)[:10])
        self.assertEqual(guard.refused_count, len(listed))
        self.assertEqual(
            guard.refused,
            [(name, "https://shop.test/api/cancel/*") for _, name in listed],
        )
        self.assertFalse(guard._lost)

    def test_a_write_is_listed_without_the_id_in_its_path(self):
        guard = PageGuard()
        handle(guard, FakeRoute("POST", "https://shop.test/api/orders/12345?x=1"))
        self.assertEqual(guard.refused, [("POST", "https://shop.test/api/orders/*")])

    def test_the_count_goes_on_after_50_are_kept(self):
        guard = PageGuard()
        for number in range(51):
            handle(guard, FakeRoute("POST", f"https://shop.test/track/{number}"))
        self.assertEqual(REFUSED_KEPT, 50)
        self.assertEqual((guard.refused_count, len(guard.refused)), (51, 50))
        self.assertEqual(guard.refused[-1], ("POST", "https://shop.test/track/*"))

    def test_a_read_that_cannot_be_passed_on_does_not_lose_the_guard(self):
        guard = PageGuard()
        route = handle(guard, FakeRoute("GET", continue_error=RuntimeError("the page went away")))
        self.assertEqual((route.continued, route.aborted), (1, []))
        self.assertEqual((guard._lost, guard.refused_count), (False, 0))

    def test_a_write_that_cannot_be_failed_loses_the_guard(self):
        guard = PageGuard()
        route = handle(guard, FakeRoute("POST", abort_error=RuntimeError("made-up failure")))
        self.assertEqual((route.continued, route.aborted), (0, [("blockedbyclient",)]))
        self.assertTrue(guard._lost)
        self.assertFalse(guard.healthy())
        self.assertEqual(guard.refused_count, 1)

    def test_a_request_whose_method_cannot_be_read_is_failed_like_a_write(self):
        guard = PageGuard()
        route = handle(guard, FakeRoute(RuntimeError("no method")))
        self.assertEqual((route.continued, route.aborted), (0, [("blockedbyclient",)]))
        self.assertEqual(guard.refused, [("OTHER", "https://shop.test/api/cancel/*")])
        self.assertEqual((guard.refused_count, guard._lost), (1, False))


if __name__ == "__main__":
    unittest.main()
