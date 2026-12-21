"""Step J: the persona endpoint's four calls. No network."""

import json
import unittest
import unittest.mock

import httpx

from persona.persona_store import PersonaStore, PersonaStoreError, persona_url

INGEST = "https://backend.example/functions/v1/ingest"
TOKEN = "made-up-token-123"
USER = "11111111-1111-1111-1111-111111111111"


class PersonaStoreTest(unittest.TestCase):
    def setUp(self):
        self.sent: list[tuple] = []
        self.answer: object = (200, json.dumps({"ok": True}))

    def post(self, url, token, body):
        self.sent.append((url, token, body))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    def store(self) -> PersonaStore:
        return PersonaStore(INGEST, TOKEN, post=self.post)

    def test_the_address_is_the_ingest_address_with_its_last_segment_replaced(self):
        self.assertEqual(persona_url(INGEST), "https://backend.example/functions/v1/persona")
        self.assertEqual(persona_url(INGEST + "/ "), "https://backend.example/functions/v1/persona")

    def test_each_call_sends_its_body_once_with_the_token_as_the_header_value(self):
        store = self.store()
        traits = [{"kind": "interest", "name": "interest:desk lamps"}]
        labels = [
            {"id": "a", "state": "labelled", "subject": "desk lamps", "brand": None},
            {"id": "b", "state": "sensitive", "subject": None, "brand": None},
        ]
        calls = (
            (lambda: store.inputs(USER, "America/Los_Angeles", "model:model-a", 2, 3),
             {"op": "inputs", "user_id": USER, "tz": "America/Los_Angeles", "maker": "model:model-a",
              "version": 2, "page": 3}),
            (lambda: store.labels(USER, "model:model-a", 2, labels),
             {"op": "labels", "user_id": USER, "maker": "model:model-a", "version": 2, "labels": labels}),
            (lambda: store.publish(USER, "America/Los_Angeles", "model:model-a", 2, traits),
             {"op": "publish", "user_id": USER, "tz": "America/Los_Angeles", "maker": "model:model-a",
              "version": 2, "traits": traits}),
            (lambda: store.read(USER), {"op": "read", "user_id": USER}),
            (lambda: store.notes(USER), {"op": "notes", "user_id": USER}),
        )  # fmt: skip
        for call, body in calls:
            self.sent.clear()
            self.assertEqual(call(), {"ok": True})
            self.assertEqual(
                self.sent, [("https://backend.example/functions/v1/persona", TOKEN, body)]
            )

    def test_the_first_page_of_inputs_is_page_0(self):
        self.store().inputs("u", "America/Los_Angeles", "model:model-a", 2, 0)
        self.assertEqual(
            self.sent[0][2],
            {"op": "inputs", "user_id": "u", "tz": "America/Los_Angeles", "maker": "model:model-a",
             "version": 2, "page": 0},
        )  # fmt: skip

    def test_compute_and_store_are_gone(self):
        store = self.store()
        self.assertFalse(hasattr(store, "compute"))
        self.assertFalse(hasattr(store, "store"))

    def test_an_empty_trait_list_is_still_sent_to_publish(self):
        self.store().publish(USER, "UTC", "model:model-a", 2, [])
        self.assertEqual(self.sent[0][2]["traits"], [])
        self.assertEqual(self.sent[0][2]["op"], "publish")

    def test_the_default_post_sends_the_token_in_the_x_ingest_token_header(self):
        seen = {}

        def handler(request):
            seen["header"] = request.headers.get("x-ingest-token")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"ok": True})

        from persona import dream_store

        real = httpx.Client

        def client(**kwargs):
            return real(transport=httpx.MockTransport(handler), **kwargs)

        with unittest.mock.patch.object(dream_store.httpx, "Client", client):
            self.assertEqual(PersonaStore(INGEST, TOKEN).read(USER), {"ok": True})
        self.assertEqual(seen, {"header": TOKEN, "body": {"op": "read", "user_id": USER}})

    def test_a_400_raises_with_the_error_text_and_one_try(self):
        self.answer = (400, json.dumps({"error": f"a trait name is given twice {TOKEN}"}))
        with self.assertRaises(PersonaStoreError) as raised:
            self.store().publish(USER, "UTC", "model:model-a", 2, [])
        self.assertEqual(raised.exception.status, 400)
        self.assertEqual(raised.exception.text, "a trait name is given twice <token redacted>")
        self.assertNotIn(TOKEN, str(raised.exception))
        self.assertEqual(len(self.sent), 1)

    def test_a_500_with_no_json_raises_with_its_text_cut_and_cleaned(self):
        self.answer = (500, TOKEN + "x" * 2000)
        with self.assertRaises(PersonaStoreError) as raised:
            self.store().read(USER)
        self.assertEqual(raised.exception.status, 500)
        self.assertEqual(len(raised.exception.text), 800)
        self.assertNotIn(TOKEN, raised.exception.text)
        self.assertEqual(len(self.sent), 1)

    def test_a_reply_that_is_not_an_object_raises(self):
        for text in ("[1, 2]", "not json", '"text"', "null", ""):
            self.answer = (200, text)
            with self.assertRaises(PersonaStoreError, msg=text) as raised:
                self.store().inputs(USER, "UTC", "model:model-a", 2, 0)
            self.assertEqual(raised.exception.status, 200)

    def test_a_transport_error_raises_with_status_0_and_no_token(self):
        self.answer = httpx.ConnectError(f"cannot reach the host with {TOKEN}")
        with self.assertRaises(PersonaStoreError) as raised:
            self.store().labels(USER, "model:model-a", 2, [])
        self.assertEqual(raised.exception.status, 0)
        self.assertEqual(raised.exception.text, "the connection failed (ConnectError)")
        self.assertNotIn(TOKEN, str(raised.exception))
        self.assertEqual(len(self.sent), 1)


if __name__ == "__main__":
    unittest.main()
