import io
import os
import sys
import tempfile
import unittest
from contextlib import chdir
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request
from urllib.response import addinfourl


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIRECTORY = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIRECTORY))

import discogs_style_enricher as enricher  # noqa: E402
import discogs_tracklists as tracklists  # noqa: E402
from shared import discogs_api  # noqa: E402


class DiscogsResponse(addinfourl):
    msg = "Synthetic response"


class SharedDiscogsApiTests(unittest.TestCase):
    def test_workflow_modules_use_shared_discogs_api_infrastructure(self):
        self.assertIs(enricher.DiscogsRateLimiter, discogs_api.DiscogsRateLimiter)
        self.assertIs(enricher.http_get, discogs_api.http_get)
        self.assertIs(enricher.make_http_json_getter, discogs_api.make_http_json_getter)
        self.assertIs(tracklists.make_http_json_getter, discogs_api.make_http_json_getter)
        self.assertEqual(enricher.DISCOGS_API_ROOT, discogs_api.DISCOGS_API_ROOT)
        self.assertEqual(tracklists.DISCOGS_API_ROOT, discogs_api.DISCOGS_API_ROOT)

    def test_discogs_requests_use_flag_then_environment_then_dotenv(self):
        url = "https://api.discogs.com/releases/1"
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            Path(".env").write_text('DISCOGS_TOKEN="file-token"\n', encoding="utf-8")
            for explicit, environment, expected in (
                (None, "", "file-token"),
                (None, " shell-token ", "shell-token"),
                (" flag-token ", "shell-token", "flag-token"),
            ):
                with (
                    self.subTest(explicit=explicit, environment=environment),
                    patch.dict(os.environ, {"DISCOGS_TOKEN": environment}),
                    patch.object(
                        discogs_api, "urlopen",
                        return_value=DiscogsResponse(io.BytesIO(b'{"id": 1}'), Message(), url, 200),
                    ) as send,
                ):
                    get_json = discogs_api.make_http_json_getter("test-client", explicit, 1)
                    self.assertEqual(get_json(url), {"id": 1})
                    request = send.call_args.args[0]
                    self.assertEqual(request.get_header("Authorization"), f"Discogs token={expected}")
                    self.assertEqual(request.full_url, url)

    def test_missing_and_malformed_tokens_fail_before_transport(self):
        url = "https://api.discogs.com/releases/1"
        for token in ("", "  \t", "fake-private\nheader"):
            with (
                self.subTest(token=token),
                patch.dict(os.environ, {"DISCOGS_TOKEN": "shell-token"}),
                patch.object(discogs_api, "urlopen", side_effect=AssertionError("Unexpected HTTP request")) as send,
            ):
                get_json = discogs_api.make_http_json_getter("test-client", token, 1)
                with self.assertRaisesRegex(RuntimeError, "DISCOGS_TOKEN") as raised:
                    get_json(url)
                send.assert_not_called()
                self.assertNotIn("fake-private", str(raised.exception))

    def test_401_reports_safe_token_guidance_without_retrying(self):
        url = "https://api.discogs.com/releases/1"
        token = "private-test-token"
        error = HTTPError(url, 401, "private-response-body", Message(), io.BytesIO(token.encode()))
        with patch.object(discogs_api, "urlopen", side_effect=error) as send:
            get_json = discogs_api.make_http_json_getter("test-client", token, 1)
            with self.assertRaisesRegex(RuntimeError, "HTTP 401") as raised:
                get_json(url)
        self.assertIn("DISCOGS_TOKEN", str(raised.exception))
        self.assertNotIn(token, str(raised.exception))
        self.assertNotIn("private-response-body", str(raised.exception))
        send.assert_called_once()

    def test_redirects_keep_the_token_within_the_discogs_https_origin(self):
        start = "https://api.discogs.com/releases/1"
        for target in ("https://api.discogs.com/releases/2", "https://example.invalid/releases/2"):
            requests: list[tuple[str, str | None]] = []

            def respond(_handler: object, request: Request) -> DiscogsResponse:
                requests.append((request.full_url, request.get_header("Authorization")))
                headers = Message()
                if request.full_url == start:
                    headers["Location"] = target
                    return DiscogsResponse(io.BytesIO(), headers, start, 302)
                return DiscogsResponse(io.BytesIO(b'{"id": 2}'), headers, target, 200)

            with self.subTest(target=target), patch("urllib.request.HTTPSHandler.https_open", new=respond):
                get_json = discogs_api.make_http_json_getter("test-client", "fixture-token", 1)
                if target.startswith("https://api.discogs.com/"):
                    self.assertEqual(get_json(start), {"id": 2})
                    self.assertEqual(requests, [(start, "Discogs token=fixture-token"), (target, "Discogs token=fixture-token")])
                else:
                    with self.assertRaises(RuntimeError):
                        get_json(start)
                    self.assertEqual(requests, [(start, "Discogs token=fixture-token")])

    def test_direct_requests_outside_the_discogs_https_origin_are_rejected(self):
        for url in ("https://example.invalid/releases/1", "http://api.discogs.com/releases/1"):
            with (
                self.subTest(url=url),
                patch.object(discogs_api, "urlopen", side_effect=AssertionError("Unexpected HTTP request")) as send,
            ):
                get_json = discogs_api.make_http_json_getter("test-client", "fixture-token", 1)
                with self.assertRaises(RuntimeError):
                    get_json(url)
                send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
