import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx
from notion_client.errors import APIResponseError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from notion_transport import PacedNotionClient, error_details


class TransportTests(unittest.TestCase):
    def client(self, responses):
        def send(request):
            self.calls.append(request)
            return responses.pop(0)
        self.calls = []
        client = PacedNotionClient(auth="test", client=httpx.Client(transport=httpx.MockTransport(send)))
        self.addCleanup(client.close)
        return client

    def response(self, status, code="rate_limited", message="test", **kwargs):
        return httpx.Response(status, json={"object": "error", "code": code, "message": message, **kwargs}, headers={"Retry-After": "2", "x-request-id": "test-request"})

    @patch("notion_transport.time.sleep")
    def test_rate_limited_create_retries_after_header(self, sleep):
        client = self.client([self.response(429), httpx.Response(200, json={"id": "created"})])
        with patch("notion_transport.random.uniform", return_value=0):
            result = client.pages.create(parent={"database_id": "db"}, properties={})
        self.assertEqual(result["id"], "created")
        self.assertEqual(len(self.calls), 2)
        sleep.assert_any_call(2)

    @patch("notion_transport.time.sleep")
    def test_ambiguous_create_server_error_is_not_repeated(self, sleep):
        client = self.client([self.response(503, code="service_unavailable")])
        with self.assertRaises(APIResponseError):
            client.pages.create(parent={"database_id": "db"}, properties={})
        self.assertEqual(len(self.calls), 1)

    @patch("notion_transport.time.sleep")
    def test_read_only_query_can_retry_server_error(self, sleep):
        client = self.client([self.response(503, code="service_unavailable"), httpx.Response(200, json={"results": []})])
        self.assertEqual(client.databases.query(database_id="db")["results"], [])
        self.assertEqual(len(self.calls), 2)

    @patch("notion_transport.time.sleep")
    def test_validation_failure_reports_status_and_redacts_secret(self, sleep):
        secret = "ntn_" + "x" * 30
        client = self.client([self.response(400, code="validation_error", message="invalid " + secret)])
        with self.assertRaises(APIResponseError) as caught:
            client.pages.create(parent={"database_id": "db"}, properties={})
        with patch.dict(os.environ, {"NOTION_TOKEN": secret}):
            details = error_details(caught.exception)
        self.assertIn("Notion HTTP 400", details)
        self.assertIn("validation_error", details)
        self.assertIn("test-request", details)
        self.assertNotIn(secret, details)
        self.assertEqual(len(self.calls), 1)

    @patch("notion_transport.time.sleep")
    def test_blocked_integration_is_not_retried(self, sleep):
        client = self.client([self.response(429, additional_data={"rate_limit_reason": "public_api_request_blocked"})])
        with self.assertRaises(APIResponseError):
            client.databases.query(database_id="db")
        self.assertEqual(len(self.calls), 1)

    @patch("notion_transport.time.sleep")
    def test_retry_limit(self, sleep):
        client = self.client([self.response(429) for _ in range(6)])
        with self.assertRaises(APIResponseError):
            client.databases.query(database_id="db")
        self.assertEqual(len(self.calls), 6)

    @patch("notion_transport.time.sleep")
    def test_paces_successful_requests(self, sleep):
        client = self.client([httpx.Response(200, json={}), httpx.Response(200, json={})])
        with patch("notion_transport.time.monotonic", side_effect=[0, 0.05, 0.4]):
            client.databases.query(database_id="db")
            client.databases.query(database_id="db")
        self.assertAlmostEqual(sleep.call_args.args[0], 0.35)


if __name__ == "__main__":
    unittest.main()
