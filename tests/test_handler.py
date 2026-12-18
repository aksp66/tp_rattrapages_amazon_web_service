"""Tests unitaires de la fonction Lambda (DynamoDB est simulé avec des mocks)."""
import base64
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

os.environ.setdefault("TABLE_NAME", "test-table")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import handler  # noqa: E402  (le chemin doit être ajouté avant l'import)


def make_event(route_key, body=None, query=None, base64_encode=False):
    """Fabrique un événement API Gateway (HTTP API, payload v2.0) minimal."""
    event = {"routeKey": route_key, "isBase64Encoded": False}
    if body is not None:
        raw = body if isinstance(body, str) else json.dumps(body)
        if base64_encode:
            raw = base64.b64encode(raw.encode("utf-8")).decode("ascii")
            event["isBase64Encoded"] = True
        event["body"] = raw
    if query is not None:
        event["queryStringParameters"] = query
    return event


class HandlerTestCase(unittest.TestCase):
    def setUp(self):
        self.table = MagicMock()
        self.batch = self.table.batch_writer.return_value.__enter__.return_value
        patcher = patch.object(handler, "_get_table", return_value=self.table)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, event):
        response = handler.lambda_handler(event, None)
        return response["statusCode"], json.loads(response["body"])


class CreateWordsTests(HandlerTestCase):
    def test_post_single_word(self):
        status, body = self.call(make_event("POST /words", {"word": "bonjour"}))
        self.assertEqual(status, 201)
        self.assertEqual(body["count"], 1)
        self.batch.put_item.assert_called_once()
        item = self.batch.put_item.call_args.kwargs["Item"]
        self.assertEqual(item["word"], "bonjour")
        self.assertIn("id", item)
        self.assertIn("createdAt", item)

    def test_post_multiple_words(self):
        status, body = self.call(make_event("POST /words", {"words": ["a", "b", "c"]}))
        self.assertEqual(status, 201)
        self.assertEqual(body["count"], 3)
        self.assertEqual(self.batch.put_item.call_count, 3)

    def test_post_strips_whitespace(self):
        self.call(make_event("POST /words", {"word": "  salut  "}))
        item = self.batch.put_item.call_args.kwargs["Item"]
        self.assertEqual(item["word"], "salut")

    def test_post_base64_body(self):
        event = make_event("POST /words", {"word": "encodé"}, base64_encode=True)
        status, _ = self.call(event)
        self.assertEqual(status, 201)
        self.assertEqual(self.batch.put_item.call_args.kwargs["Item"]["word"], "encodé")

    def test_post_invalid_requests(self):
        invalid_events = {
            "corps absent": make_event("POST /words"),
            "JSON invalide": make_event("POST /words", "pas du json"),
            "JSON non objet": make_event("POST /words", "[1, 2]"),
            "aucun champ": make_event("POST /words", {}),
            "mot vide": make_event("POST /words", {"word": ""}),
            "mot blanc": make_event("POST /words", {"word": "   "}),
            "mot non texte": make_event("POST /words", {"word": 123}),
            "words non liste": make_event("POST /words", {"words": "abc"}),
            "words vide": make_event("POST /words", {"words": []}),
            "words mixte": make_event("POST /words", {"words": ["ok", 5]}),
            "mot trop long": make_event("POST /words", {"word": "x" * 101}),
            "trop de mots": make_event("POST /words", {"words": ["a"] * 26}),
        }
        for name, event in invalid_events.items():
            with self.subTest(name):
                status, body = self.call(event)
                self.assertEqual(status, 400)
                self.assertIn("error", body)
        self.batch.put_item.assert_not_called()

    def test_dynamodb_error_returns_500_without_leaking_details(self):
        self.batch.put_item.side_effect = ClientError(
            {"Error": {"Code": "InternalServerError", "Message": "secret-detail"}},
            "PutItem",
        )
        status, body = self.call(make_event("POST /words", {"word": "x"}))
        self.assertEqual(status, 500)
        self.assertNotIn("secret-detail", json.dumps(body))


class ListWordsTests(HandlerTestCase):
    def test_get_returns_items(self):
        self.table.scan.return_value = {
            "Items": [{"id": "1", "word": "a", "createdAt": "2026-01-01T00:00:00+00:00"}]
        }
        status, body = self.call(make_event("GET /words"))
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 1)
        self.assertNotIn("nextToken", body)
        self.table.scan.assert_called_once_with(Limit=handler.DEFAULT_LIMIT)

    def test_get_custom_limit(self):
        self.table.scan.return_value = {"Items": []}
        status, _ = self.call(make_event("GET /words", query={"limit": "10"}))
        self.assertEqual(status, 200)
        self.table.scan.assert_called_once_with(Limit=10)

    def test_get_pagination_round_trip(self):
        self.table.scan.return_value = {"Items": [], "LastEvaluatedKey": {"id": "abc"}}
        _, body = self.call(make_event("GET /words"))
        token = body["nextToken"]

        self.table.scan.reset_mock()
        self.table.scan.return_value = {"Items": []}
        status, _ = self.call(make_event("GET /words", query={"nextToken": token}))
        self.assertEqual(status, 200)
        self.table.scan.assert_called_once_with(
            Limit=handler.DEFAULT_LIMIT, ExclusiveStartKey={"id": "abc"}
        )

    def test_get_invalid_limit(self):
        for value in ("abc", "0", "-1", "101"):
            with self.subTest(value):
                status, _ = self.call(make_event("GET /words", query={"limit": value}))
                self.assertEqual(status, 400)
        self.table.scan.assert_not_called()

    def test_get_invalid_token(self):
        forged = base64.urlsafe_b64encode(b'{"other": "x"}').decode()
        for value in ("!!!", "bm90LWpzb24=", forged):
            with self.subTest(value):
                status, _ = self.call(make_event("GET /words", query={"nextToken": value}))
                self.assertEqual(status, 400)
        self.table.scan.assert_not_called()


class RoutingTests(HandlerTestCase):
    def test_unknown_route(self):
        status, _ = self.call(make_event("DELETE /words"))
        self.assertEqual(status, 404)

    def test_missing_route_key(self):
        status, _ = self.call({})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
