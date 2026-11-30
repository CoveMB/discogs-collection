import sys
import json
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIRECTORY = PROJECT_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIRECTORY))

from publishers.spotify.client import (
    HttpRequest,
    HttpResponse,
    SpotifyAlbumCandidate,
    SpotifyAlbumLookupError,
    SpotifyAlbumTrack,
    SpotifyPlaylist,
    SpotifyPlaylistItem,
    SpotifyApiError,
    SpotifyClient,
    SpotifyRateLimitDeferredError,
    SpotifyRateLimitRetriesExhaustedError,
    SpotifyRetryPolicy,
    SpotifyTrackCandidate,
    SpotifyTrackNotFoundError,
)


class SpotifyClientTests(unittest.TestCase):
    def test_continuous_pause_survives_debug_log_failure_but_not_ctrl_c(self):
        from publishers.spotify.client import SpotifyRateLimitPauseError
        from publishers.spotify.request_control import SpotifyRequestControl
        from tests.spotify.test_request_control import FakeClock

        for failure in (OSError("LOG_SENTINEL"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                clock = FakeClock()
                control = SpotifyRequestControl(1, continuous=True, monotonic=clock.monotonic,
                                                wall_time=lambda: 1700000000, sleep=clock.sleep)
                lines = []
                def log(message):
                    lines.append(message)
                    if "_response" in message:
                        raise failure
                client = SpotifyClient(
                    transport=lambda request: HttpResponse(429, {"Retry-After": "7200"}, '{"error":{"reason":"QUOTA_EXCEEDED"}}'),
                    request_control=control, debug_log=log,
                )
                expected = KeyboardInterrupt if isinstance(failure, KeyboardInterrupt) else SpotifyRateLimitPauseError
                with self.assertRaises(expected) as caught:
                    client.search_tracks("TOKEN_SENTINEL", "QUERY_SENTINEL")
                self.assertEqual(control.request_count, 1)
                self.assertEqual(clock.sleeps, [])
                self.assertEqual(len(lines), 2)
                if isinstance(caught.exception, KeyboardInterrupt):
                    self.assertIsInstance(caught.exception.__cause__, SpotifyRateLimitPauseError)
                if isinstance(caught.exception, SpotifyRateLimitPauseError):
                    self.assertEqual(caught.exception.info.retry_after_seconds, 7200)
                    self.assertIn("2023-11-15T00:13:20+00:00", control.pause_description(caught.exception.info))
                    self.assertNotIn("LOG_SENTINEL", str(caught.exception))

    def test_continuous_first_429_unwinds_without_retry_or_payload_leak(self):
        from publishers.spotify import client as module
        from publishers.spotify.request_control import SpotifyRequestControl
        from tests.spotify.test_request_control import FakeClock
        self.assertTrue(hasattr(module, "SpotifyRateLimitPauseError"))
        clock = FakeClock()
        control = SpotifyRequestControl(1, continuous=True, monotonic=clock.monotonic,
                                        wall_time=lambda: 1700000000, sleep=clock.sleep)
        calls = []
        def transport(request):
            calls.append(request)
            return HttpResponse(429, {"Retry-After": "7200"}, '{"secret":"BODY_SENTINEL"}')
        client = SpotifyClient(transport=transport, request_control=control, sleep=clock.sleep)
        with self.assertRaises(module.SpotifyRateLimitPauseError) as caught:
            client.search_tracks("TOKEN_SENTINEL", "QUERY_SENTINEL")
        self.assertEqual(len(calls), 1)
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(caught.exception.info.retry_after_seconds, 7200)
        for sentinel in ("TOKEN_SENTINEL", "QUERY_SENTINEL", "BODY_SENTINEL"):
            self.assertNotIn(sentinel, str(caught.exception))

    def test_continuous_terminal_responses_are_sanitized_and_not_retried(self):
        from publishers.spotify.request_control import SpotifyRequestControl
        for response in (HttpResponse(500, {}, "BODY_SENTINEL"), HttpResponse(200, {}, "BODY_SENTINEL"),
                         HttpResponse(200, {}, "[]"), HttpResponse(200, {}, "{}"),
                         HttpResponse(200, {}, '{"tracks":{"items":[{}]}}')):
            calls = []
            def transport(request):
                calls.append(request)
                return response
            client = SpotifyClient(transport=transport, request_control=SpotifyRequestControl(1, continuous=True))
            with self.assertRaises(SpotifyApiError) as caught:
                client.search_tracks("TOKEN_SENTINEL", "QUERY_SENTINEL")
            self.assertEqual(len(calls), 1)
            for sentinel in ("BODY_SENTINEL", "TOKEN_SENTINEL", "QUERY_SENTINEL"):
                self.assertNotIn(sentinel, str(caught.exception))
        calls = []
        def failure(request):
            calls.append(request)
            raise OSError("TRANSPORT_SENTINEL")
        client = SpotifyClient(transport=failure, request_control=SpotifyRequestControl(1, continuous=True))
        with self.assertRaises(SpotifyApiError) as caught:
            client.add_playlist_items("TOKEN_SENTINEL", "playlist", ["spotify:track:alpha"])
        self.assertNotIn("TRANSPORT_SENTINEL", str(caught.exception))
        self.assertEqual(len(calls), 1)

    def test_unexpected_success_status_is_sanitized_and_not_retried(self):
        from publishers.spotify.request_control import SpotifyRequestControl
        client = SpotifyClient(transport=lambda request: HttpResponse(200, {}, '{"secret":"BODY_SENTINEL"}'), request_control=SpotifyRequestControl(1, continuous=True))
        with self.assertRaises(SpotifyApiError) as caught:
            client.create_playlist("TOKEN_SENTINEL", "Synthetic")
        self.assertNotIn("BODY_SENTINEL", str(caught.exception))
        self.assertEqual(client.request_control.request_count, 1)

    def test_retry_policy_falls_back_for_nonfinite_headers(self):
        policy = SpotifyRetryPolicy()
        for value in ("nan", "inf", "-inf", "1e309"):
            with self.subTest(value=value):
                self.assertEqual(policy.rate_limit_wait_seconds({"rEtRy-AfTeR": value}), 60.0)

    def test_request_starts_are_spaced_at_transport(self):
        from publishers.spotify.request_control import SpotifyRequestControl
        from tests.spotify.test_request_control import FakeClock

        clock = FakeClock()
        control = SpotifyRequestControl(1.0, monotonic=clock.monotonic, sleep=clock.sleep)
        requests = []
        starts = []
        responses = [
            HttpResponse(200, {}, '{"tracks":{"items":[]}}'),
            HttpResponse(200, {}, '{"items":[],"next":"page-two"}'),
            HttpResponse(200, {}, '{"items":[],"next":null}'),
            HttpResponse(200, {}, '{"items":[],"next":"page-two"}'),
            HttpResponse(200, {}, '{"items":[],"next":null}'),
            HttpResponse(200, {}, '{"id":"owner"}'),
            HttpResponse(200, {}, '{"items":[],"next":"page-two"}'),
            HttpResponse(200, {}, '{"items":[],"next":null}'),
            HttpResponse(201, {}, '{"id":"playlist","name":"Synthetic"}'),
            HttpResponse(201, {}, '{}'),
            HttpResponse(201, {}, '{}'),
            HttpResponse(200, {}, '{}'),
        ]

        def transport(request):
            requests.append(request)
            starts.append(clock.now)
            return responses.pop(0)

        client = SpotifyClient(transport=transport, sleep=clock.sleep, request_control=control)
        client.search_tracks("synthetic-token", "synthetic query")
        client.get_album_tracks("synthetic-token", "album")
        client.list_current_user_playlists("synthetic-token")
        client.get_current_user_id("synthetic-token")
        client.get_playlist_items("synthetic-token", "playlist")
        client.create_playlist("synthetic-token", "Synthetic")
        client.add_playlist_items("synthetic-token", "playlist", [f"spotify:track:{index}" for index in range(101)], position=2)
        client.replace_playlist_items("synthetic-token", "playlist", ["spotify:track:replacement"])

        self.assertEqual(starts, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
        self.assertEqual(control.request_count, 12)
        self.assertEqual([request.method for request in requests], ["GET"] * 8 + ["POST"] * 3 + ["PUT"])
        self.assertIn("offset=50", requests[2].url)
        self.assertIn("offset=50", requests[4].url)
        self.assertIn("offset=50", requests[7].url)
        first_add = json.loads(requests[9].body)
        last_add = json.loads(requests[10].body)
        self.assertEqual(len(first_add["uris"]), 100)
        self.assertEqual(first_add["position"], 2)
        self.assertEqual(last_add, {"uris": ["spotify:track:100"], "position": 102})

    def test_retry_wait_overlaps_pacing_and_counts_every_attempt(self):
        from publishers.spotify.request_control import SpotifyRequestControl
        from tests.spotify.test_request_control import FakeClock

        for header, expected_starts in (("4", [0.0, 4.0]), ("0.5", [0.0, 1.0])):
            with self.subTest(header=header):
                clock = FakeClock()
                control = SpotifyRequestControl(1.0, monotonic=clock.monotonic, sleep=clock.sleep)
                starts = []
                responses = [HttpResponse(429, {"rEtRy-AfTeR": header}, ""), HttpResponse(200, {}, '{"tracks":{"items":[]}}')]

                def transport(request):
                    starts.append(clock.now)
                    return responses.pop(0)

                client = SpotifyClient(transport=transport, sleep=clock.sleep, request_control=control)
                client.search_tracks("token", "query")
                self.assertEqual(starts, expected_starts)
                self.assertEqual(control.request_count, 2)

    def test_default_retry_budget_has_four_attempts_and_three_fallback_waits(self):
        from publishers.spotify.request_control import SpotifyRequestControl
        from tests.spotify.test_request_control import FakeClock

        for header in (None, "", "0", "-1", "nan", "inf", "-inf", "1e309", "not-seconds"):
            with self.subTest(header=header):
                clock = FakeClock()
                control = SpotifyRequestControl(1.0, monotonic=clock.monotonic, sleep=clock.sleep)
                starts = []

                def transport(request):
                    starts.append(clock.now)
                    return HttpResponse(429, {} if header is None else {"Retry-After": header}, "")

                client = SpotifyClient(transport=transport, sleep=clock.sleep, request_control=control)
                with self.assertRaises(SpotifyRateLimitRetriesExhaustedError):
                    client.search_tracks("token", "query")
                self.assertEqual(starts, [0, 60, 120, 180])
                self.assertEqual(clock.sleeps, [60, 60, 60])
                self.assertEqual(control.request_count, 4)

    def test_retry_wait_limit_includes_exactly_480_seconds(self):
        for delay, expected_waits in (("480", [480.0]), ("480.1", []), ("9999", [])):
            with self.subTest(delay=delay):
                responses = [HttpResponse(429, {"Retry-After": delay}, ""), HttpResponse(200, {}, '{"tracks":{"items":[]}}')]
                sleeps = []
                client = SpotifyClient(transport=lambda request: responses.pop(0), sleep=sleeps.append)
                if expected_waits:
                    client.search_tracks("token", "query")
                else:
                    with self.assertRaises(SpotifyRateLimitDeferredError):
                        client.search_tracks("token", "query")
                self.assertEqual(sleeps, expected_waits)

    def test_transport_failure_is_counted_without_retry(self):
        def transport(request):
            raise OSError("synthetic transport failure")

        client = SpotifyClient(transport=transport)
        with self.assertRaises(OSError):
            client.search_tracks("token", "query")
        self.assertEqual(client.request_control.request_count, 1)

    def test_error_responses_and_malformed_success_are_counted_without_retry(self):
        for response, error in (
            (HttpResponse(0, {}, "synthetic timeout"), SpotifyApiError),
            (HttpResponse(500, {}, "synthetic server failure"), SpotifyApiError),
            (HttpResponse(200, {}, "malformed JSON"), SpotifyApiError),
            (HttpResponse(200, {}, "{}"), SpotifyApiError),
        ):
            with self.subTest(status=response.status):
                client = SpotifyClient(transport=lambda request: response)
                with self.assertRaises(error):
                    client.search_tracks("token", "query")
                self.assertEqual(client.request_control.request_count, 1)

    def test_invalid_retry_header_is_not_echoed_to_debug_output(self):
        lines = []
        responses = [HttpResponse(429, {"Retry-After": "private-header-sentinel"}, "private-body-sentinel"), HttpResponse(200, {}, '{"tracks":{"items":[]}}')]
        client = SpotifyClient(transport=lambda request: responses.pop(0), sleep=lambda seconds: None, debug_log=lines.append)
        client.search_tracks("private-token-sentinel", "private-query-sentinel")
        self.assertNotIn("private-", "\n".join(lines))
        self.assertIn("retry_after=(unusable)", "\n".join(lines))

    def test_search_tracks_sends_structured_query_as_spotify_q_parameter(self):
        captured_requests = []

        def transport(request):
            captured_requests.append(request)
            return HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"tracks":{"items":[{"uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}]}}'
                ),
            )

        client = SpotifyClient(transport=transport)

        candidates = client.search_tracks(
            access_token="access-token",
            query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
            limit=10,
        )

        self.assertEqual(
            captured_requests[0].url,
            (
                "https://api.spotify.com/v1/search?"
                "q=track%3A%22Alpha+One%22+artist%3A%22Alpha+Artist%22+album%3A%22Alpha+Album%22"
                "&type=track&limit=10"
            ),
        )
        self.assertEqual(captured_requests[0].headers["Authorization"], "Bearer access-token")
        self.assertEqual(
            candidates,
            (
                SpotifyTrackCandidate(
                    uri="spotify:track:alpha",
                    name="Alpha One",
                    artists=("Alpha Artist",),
                    album_name="Alpha Album",
                ),
            ),
        )

    def test_search_albums_sends_album_query_and_parses_candidates(self):
        captured_requests = []

        def transport(request):
            captured_requests.append(request)
            return HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"albums":{"items":[{"id":"album-1","uri":"spotify:album:album-1",'
                    '"name":"Numbers and Colours","artists":[{"name":"Example Artist"}],'
                    '"total_tracks":6}]}}'
                ),
            )

        client = SpotifyClient(transport=transport)

        candidates = client.search_albums(
            access_token="access-token",
            query='album:"Numbers and Colours"',
            limit=10,
        )

        self.assertEqual(
            captured_requests[0].url,
            (
                "https://api.spotify.com/v1/search?"
                "q=album%3A%22Numbers+and+Colours%22&type=album&limit=10"
            ),
        )
        self.assertEqual(
            candidates,
            (
                SpotifyAlbumCandidate(
                    album_id="album-1",
                    uri="spotify:album:album-1",
                    name="Numbers and Colours",
                    artists=("Example Artist",),
                    total_tracks=6,
                    has_complete_album_metadata=False,
                ),
            ),
        )

    def test_scoped_album_search_preserves_complete_credits_and_paging(self):
        album = {
            "id": "edition1", "uri": "spotify:album:edition1", "name": "Signals",
            "artists": [{"name": "North"}, {"name": "East"}], "total_tracks": 7,
        }
        page = {"items": [album], "offset": 0, "limit": 1, "total": 1, "next": None}
        query = 'album:"Signals" artist:"North"'

        for label, response_page, complete, artists, credits_complete in (
            ("complete", page, True, ("North", "East"), True),
            ("partial credits", {**page, "items": [{**album, "artists": [{"name": "North"}, {}]}]},
             True, ("North",), False),
            ("truncated", {**page, "total": 2, "next": "https://api.spotify.com/v1/search?offset=1"},
             False, ("North", "East"), True),
            ("wrong limit", {**page, "limit": 10}, False, ("North", "East"), True),
            ("missing next", {field: value for field, value in page.items() if field != "next"},
             False, ("North", "East"), True),
            ("conflicting identity", {**page, "items": [{**album, "uri": "spotify:album:another"}]},
             False, ("North", "East"), True),
            ("invalid declared count", {**page, "items": [{**album, "total_tracks": "7"}]},
             False, ("North", "East"), True),
        ):
            with self.subTest(label=label):
                def transport(request):
                    self.assertEqual(
                        request.url,
                        "https://api.spotify.com/v1/search?q=album%3A%22Signals%22+artist%3A%22North%22"
                        "&type=album&limit=1",
                    )
                    return HttpResponse(200, {}, json.dumps({"albums": response_page}))

                client = SpotifyClient(transport=transport)
                candidates, covered = client.search_albums_with_coverage("access-token", query, limit=1)
                self.assertEqual(covered, complete)
                self.assertEqual(len(candidates), 1)
                self.assertEqual(
                    (candidates[0].album_id, candidates[0].artists, candidates[0].artist_credits_complete),
                    ("edition1", artists, credits_complete),
                )

    def test_search_albums_with_coverage_preserves_partial_catalogue_observations(self):
        album = {
            "id": "edition1", "uri": "spotify:album:edition1", "name": "Signals",
            "artists": [{"name": "North"}], "total_tracks": 7,
        }
        for label, item, ordinarily_visible in (
            ("signed ID", {**album, "id": "+7", "uri": "spotify:album:+7"}, True),
            ("empty ID", {**album, "id": ""}, False),
            ("missing ID", {field: value for field, value in album.items() if field != "id"}, False),
            ("missing title", {field: value for field, value in album.items() if field != "name"}, False),
            ("coerced cardinality", {**album, "total_tracks": "7"}, True),
        ):
            with self.subTest(label=label):
                page = {"items": [item], "offset": 0, "limit": 1, "total": 1, "next": None}
                client = SpotifyClient(
                    transport=lambda request: HttpResponse(200, {}, json.dumps({"albums": page})),
                )
                candidates, complete = client.search_albums_with_coverage("access-token", "Signals", limit=1)
                self.assertFalse(complete)
                self.assertEqual(len(candidates), 1)
                self.assertFalse(candidates[0].has_complete_album_metadata)
                self.assertTrue(candidates[0].artist_credits_complete)
                self.assertEqual(candidates[0].artists, ("North",))
                self.assertEqual(
                    client.search_albums("access-token", "Signals", limit=1),
                    candidates if ordinarily_visible else (),
                )

    def test_search_tracks_with_page_evidence_distinguishes_truncated_from_invalid(self):
        track = {
            "id": "light", "uri": "spotify:track:light", "name": "After Light",
            "artists": [{"name": "North"}], "album": {"id": "edition1", "name": "Signals"},
            "is_playable": True,
        }
        complete = {"items": [track], "offset": 0, "limit": 1, "total": 1, "next": None}
        truncated = {**complete, "total": 2, "next": "https://api.spotify.com/v1/search?offset=1"}
        for label, page, limit, expected, expected_uris in (
            ("complete", complete, 1, "complete", ("spotify:track:light",)),
            ("truncated", truncated, 1, "truncated", ("spotify:track:light",)),
            ("empty", {**complete, "items": [], "total": 0}, 1, "complete", ()),
            ("missing limit", {field: value for field, value in truncated.items() if field != "limit"},
             1, "invalid", ("spotify:track:light",)),
            ("boolean limit", {**truncated, "limit": True}, 1, "invalid", ("spotify:track:light",)),
            ("wrong offset", {**truncated, "offset": 1}, 1, "invalid", ("spotify:track:light",)),
            ("non-numeric total", {**truncated, "total": "2"}, 1, "invalid", ("spotify:track:light",)),
            ("no next despite total", {**truncated, "next": None}, 1, "invalid", ("spotify:track:light",)),
            ("next despite total", {**truncated, "total": 1}, 1, "invalid", ("spotify:track:light",)),
            ("wrong next offset", {**truncated, "next": "https://api.spotify.com/v1/search?offset=2"},
             1, "invalid", ("spotify:track:light",)),
            ("dropped item", {**complete, "limit": 2, "total": 2, "items": [track, {}]},
             2, "invalid", ("spotify:track:light",)),
            ("partial credits", {**complete, "items": [{**track, "artists": [{"name": "North"}, {}]}]},
             1, "invalid", ("spotify:track:light",)),
            ("conflicting identity", {**complete, "items": [{**track, "id": "different"}]},
             1, "invalid", ("spotify:track:light",)),
        ):
            with self.subTest(label=label):
                client = SpotifyClient(transport=lambda request: HttpResponse(200, {}, json.dumps({"tracks": page})))
                candidates, evidence = client.search_tracks_with_page_evidence("access-token", "After Light", limit)
                self.assertEqual(evidence, expected)
                self.assertEqual(tuple(candidate.uri for candidate in candidates), expected_uris)
                self.assertEqual(client.request_control.request_count, 1)

    def test_search_parses_optional_edition_evidence(self):
        candidate_fields = (
            {"external_ids": {"isrc": " usaaa2600001 "}, "is_playable": True},
            {"external_ids": {"isrc": "invalid"}, "is_playable": False},
            {"external_ids": {"isrc": 123456789012}, "is_playable": "true"},
            {"external_ids": {"isrc": "UſAAA2600001"}, "is_playable": 0},
            {},
            {"restrictions": {"reason": "market"}},
            {"restrictions": {"reason": "product"}, "is_playable": True},
        )
        items = [
            {
                "uri": f"spotify:track:copy{index}",
                "name": "After Light",
                "artists": [{"name": "Harbour Lines"}],
                "album": {"id": f"edition{index}", "name": "Tidal Signals"},
                **fields,
            }
            for index, fields in enumerate(candidate_fields)
        ]
        captured_requests: list[HttpRequest] = []

        def transport(request: HttpRequest) -> HttpResponse:
            captured_requests.append(request)
            return HttpResponse(200, {}, json.dumps({"tracks": {"items": items}}))

        candidates = SpotifyClient(transport=transport).search_tracks(
            "access-token", 'track:"After Light"', limit=7,
        )

        self.assertEqual(
            [(request.method, request.url) for request in captured_requests],
            [("GET", "https://api.spotify.com/v1/search?q=track%3A%22After+Light%22&type=track&limit=7")],
        )
        self.assertEqual(
            [(candidate.isrc, candidate.is_playable) for candidate in candidates],
            [("USAAA2600001", True), ("", False), ("", None), ("", None),
             ("", None), ("", False), ("", False)],
        )

    def test_get_album_tracks_reads_order_and_playability_across_pages(self):
        captured_requests = []
        responses = [
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"uri":"spotify:track:one","name":"White",'
                    '"artists":[{"name":"Example Artist"}],"disc_number":1,'
                    '"track_number":1,"is_playable":true}],"next":"next-page"}'
                ),
            ),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"uri":"spotify:track:two","name":"Grey",'
                    '"artists":[{"name":"Example Artist"}],"disc_number":1,'
                    '"track_number":2,"is_playable":false}],"next":null}'
                ),
            ),
        ]

        def transport(request):
            captured_requests.append(request)
            return responses.pop(0)

        client = SpotifyClient(transport=transport)

        tracks = client.get_album_tracks(
            access_token="access-token",
            album_id="album/one",
        )

        self.assertEqual(
            tracks,
            (
                SpotifyAlbumTrack(
                    uri="spotify:track:one",
                    name="White",
                    artists=("Example Artist",),
                    disc_number=1,
                    track_number=1,
                    is_playable=True,
                ),
                SpotifyAlbumTrack(
                    uri="spotify:track:two",
                    name="Grey",
                    artists=("Example Artist",),
                    disc_number=1,
                    track_number=2,
                    is_playable=False,
                ),
            ),
        )
        self.assertIn("/albums/album%2Fone/tracks?", captured_requests[0].url)
        self.assertIn("offset=0", captured_requests[0].url)
        self.assertIn("offset=50", captured_requests[1].url)

    def test_get_album_tracks_with_coverage_checks_every_page(self):
        items = [
            {"id": f"song{number}", "uri": f"spotify:track:song{number}", "name": f"Track {number}",
             "artists": [{"name": "North"}], "disc_number": 1, "track_number": number}
            for number in range(1, 53)
        ]
        first = {
            "items": items[:50], "offset": 0, "limit": 50, "total": 51,
            "next": "https://api.spotify.com/v1/albums/edition1/tracks?offset=50&limit=50",
        }
        last = {"items": items[50:51], "offset": 50, "limit": 50, "total": 51, "next": None}
        for label, first_page, last_page, complete, count in (
            ("complete", first, last, True, 51),
            ("skipped offset", {**first, "next": "https://api.spotify.com/v1/albums/edition1/tracks?offset=51"},
             last, False, 51),
            ("changing total", first, {**last, "items": items[50:], "total": 52}, False, 52),
            ("missing terminal link", first, {field: value for field, value in last.items() if field != "next"},
             False, 51),
            ("dropped item", first, {**last, "items": [{}]}, False, 50),
            ("invalid position", first, {**last, "items": [{**items[50], "track_number": "51"}]}, False, 51),
            ("conflicting identity", first, {**last, "items": [{**items[50], "id": "different"}]}, False, 51),
            ("restricted track", first, {**last, "items": [{**items[50], "restrictions": {"reason": "market"}}]},
             True, 51),
        ):
            with self.subTest(label=label):
                requests = []
                pages = iter((first_page, last_page))

                def transport(request):
                    requests.append(request.url)
                    return HttpResponse(200, {}, json.dumps(next(pages)))

                tracks, covered = SpotifyClient(transport=transport).get_album_tracks_with_coverage("access-token", "edition1")
                self.assertEqual((covered, len(tracks)), (complete, count))
                self.assertEqual(requests, [
                    "https://api.spotify.com/v1/albums/edition1/tracks?limit=50&offset=0",
                    "https://api.spotify.com/v1/albums/edition1/tracks?limit=50&offset=50",
                ])
                self.assertEqual(tracks[0].uri, "spotify:track:song1")
                self.assertEqual(tracks[-1].uri, f"spotify:track:song{count}")
                self.assertIs(tracks[-1].is_playable, False if label == "restricted track" else None)

    def test_album_tracklist_requires_valid_track_ids_when_only_uri_is_supplied(self):
        track = {"name": "Opening", "artists": [{"name": "North"}], "disc_number": 1, "track_number": 1}
        for identifier, expected in (("cut1", True), ("cut-1", False), ("cüt1", False)):
            with self.subTest(identifier=identifier):
                page = {"items": [{**track, "uri": f"spotify:track:{identifier}"}],
                        "offset": 0, "limit": 50, "total": 1, "next": None}
                client = SpotifyClient(transport=lambda request: HttpResponse(200, {}, json.dumps(page)))

                _, complete = client.get_album_tracks_with_coverage("access-token", "edition1")

                self.assertEqual(complete, expected)

    def test_get_album_tracks_with_coverage_propagates_malformed_items(self):
        for items in (None, {}):
            with self.subTest(items=items):
                payload = {"items": items, "offset": 0, "limit": 50, "total": 0, "next": None}
                client = SpotifyClient(
                    transport=lambda request: HttpResponse(200, {}, json.dumps(payload)),
                )
                with self.assertRaises(SpotifyAlbumLookupError):
                    client.get_album_tracks_with_coverage("access-token", "edition1")

    def test_track_lookup_distinguishes_not_found_from_operational_errors(self):
        from publishers.spotify.request_control import SpotifyRequestControl

        for continuous in (False, True):
            for status in (404, 503):
                with self.subTest(continuous=continuous, status=status):
                    client = SpotifyClient(
                        transport=lambda request: HttpResponse(status, {}, "BODY_SENTINEL"),
                        request_control=SpotifyRequestControl(continuous=continuous),
                    )
                    with self.assertRaises(SpotifyApiError) as caught:
                        client.get_track_observation("access-token", "light")
                    expected_error = SpotifyTrackNotFoundError if status == 404 else SpotifyApiError
                    self.assertIs(type(caught.exception), expected_error)
                    self.assertNotIn("BODY_SENTINEL", str(caught.exception))
                    self.assertEqual(client.request_control.request_count, 1)

    def test_track_lookup_rejects_relinked_and_unavailable_observations(self):
        track = {
            "id": "light", "uri": "spotify:track:light", "name": "After Light",
            "artists": [{"name": "North"}], "album": {"id": "edition1", "name": "Signals"},
        }
        relinked = {
            **track, "id": "replacement", "uri": "spotify:track:replacement", "is_playable": True,
            "linked_from": {"id": "light", "uri": "spotify:track:light"},
        }
        for label, payload, uri, playable in (
            ("available", {**track, "is_playable": True}, "spotify:track:light", True),
            ("unknown", track, "spotify:track:light", None),
            ("local", {**track, "is_local": True, "is_playable": True}, "spotify:track:light", False),
            ("restricted", {**track, "restrictions": {"reason": "market"}, "is_playable": True},
             "spotify:track:light", False),
            ("relinked", relinked, "spotify:track:replacement", False),
        ):
            with self.subTest(label=label):
                client = SpotifyClient(transport=lambda request: HttpResponse(200, {}, json.dumps(payload)))
                observation = client.get_track_observation("access-token", "light")
                self.assertEqual((observation.uri, observation.is_playable), (uri, playable))

        for label, payload in (
            ("different URI", {**relinked, "linked_from": {"id": "someoneelse"}}),
            ("inconsistent relink", {**relinked, "linked_from": {"id": "light", "uri": "spotify:track:someoneelse"}}),
            ("malformed credits", {**track, "artists": [{"name": "North"}, {}]}),
            ("malformed playability", {**track, "is_playable": "true"}),
        ):
            with self.subTest(label=label):
                client = SpotifyClient(transport=lambda request: HttpResponse(200, {}, json.dumps(payload)))
                with self.assertRaises(SpotifyApiError):
                    client.get_track_observation("access-token", "light")

    def test_lists_current_user_playlists_across_pages(self):
        captured_requests = []
        responses = [
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"id":"playlist-1","name":"Discogs - House",'
                    '"external_urls":{"spotify":"https://open.spotify.com/playlist/playlist-1"}}],'
                    '"next":"next-page"}'
                ),
            ),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"id":"playlist-2","name":"Discogs - Techno",'
                    '"external_urls":{"spotify":"https://open.spotify.com/playlist/playlist-2"}}],'
                    '"next":null}'
                ),
            ),
        ]

        def transport(request):
            captured_requests.append(request)
            return responses.pop(0)

        client = SpotifyClient(transport=transport)

        playlists = client.list_current_user_playlists(access_token="access-token")

        self.assertEqual(
            playlists,
            (
                SpotifyPlaylist(
                    playlist_id="playlist-1",
                    name="Discogs - House",
                    url="https://open.spotify.com/playlist/playlist-1",
                ),
                SpotifyPlaylist(
                    playlist_id="playlist-2",
                    name="Discogs - Techno",
                    url="https://open.spotify.com/playlist/playlist-2",
                ),
            ),
        )
        self.assertEqual(captured_requests[0].method, "GET")
        self.assertIn("https://api.spotify.com/v1/me/playlists?", captured_requests[0].url)
        self.assertIn("offset=0", captured_requests[0].url)
        self.assertIn("offset=50", captured_requests[1].url)

    def test_reads_current_user_id_and_playlist_ownership_metadata(self):
        captured_requests = []
        responses = [
            HttpResponse(status=200, headers={}, body='{"id":"current-user"}'),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"id":"playlist-1","name":"Discogs - House",'
                    '"owner":{"id":"current-user"},"public":false,"collaborative":false,'
                    '"external_urls":{"spotify":"https://open.spotify.com/playlist/playlist-1"}},'
                    '{"id":"playlist-2","name":"Discogs - House",'
                    '"owner":{"id":"other-user"},"public":true,"collaborative":true,'
                    '"external_urls":{"spotify":"https://open.spotify.com/playlist/playlist-2"}}],'
                    '"next":null}'
                ),
            ),
        ]

        def transport(request):
            captured_requests.append(request)
            return responses.pop(0)

        client = SpotifyClient(transport=transport)

        current_user_id = client.get_current_user_id(access_token="access-token")
        playlists = client.list_current_user_playlists(access_token="access-token")

        self.assertEqual(current_user_id, "current-user")
        self.assertEqual(captured_requests[0].url, "https://api.spotify.com/v1/me")
        self.assertEqual(
            playlists,
            (
                SpotifyPlaylist(
                    playlist_id="playlist-1",
                    name="Discogs - House",
                    url="https://open.spotify.com/playlist/playlist-1",
                    owner_id="current-user",
                    public=False,
                    collaborative=False,
                ),
                SpotifyPlaylist(
                    playlist_id="playlist-2",
                    name="Discogs - House",
                    url="https://open.spotify.com/playlist/playlist-2",
                    owner_id="other-user",
                    public=True,
                    collaborative=True,
                ),
            ),
        )

    def test_lists_unnamed_playlists_and_continues_pagination(self):
        from publishers.spotify.request_control import SpotifyRequestControl

        for continuous in (False, True):
            for name in ("", " \t "):
                with self.subTest(continuous=continuous, name=name):
                    captured_requests = []
                    responses = [
                        HttpResponse(200, {}, json.dumps({
                            "items": [{
                                "id": "unnamed-playlist",
                                "name": name,
                                "owner": {"id": "current-user"},
                                "public": False,
                                "collaborative": False,
                                "external_urls": {"spotify": "https://open.spotify.com/playlist/unnamed-playlist"},
                            }],
                            "next": "https://api.spotify.com/v1/me/playlists?limit=50&offset=50",
                        })),
                        HttpResponse(200, {}, json.dumps({
                            "items": [{"id": "target-playlist", "name": "Discogs - Synthetic"}],
                            "next": None,
                        })),
                    ]

                    def transport(request):
                        captured_requests.append(request)
                        return responses.pop(0)

                    control = SpotifyRequestControl(continuous=continuous)
                    client = SpotifyClient(transport=transport, request_control=control)

                    playlists = client.list_current_user_playlists("synthetic-token")

                    self.assertEqual(playlists, (
                        SpotifyPlaylist(
                            playlist_id="unnamed-playlist",
                            name="",
                            url="https://open.spotify.com/playlist/unnamed-playlist",
                            owner_id="current-user",
                            public=False,
                        ),
                        SpotifyPlaylist(playlist_id="target-playlist", name="Discogs - Synthetic", url=""),
                    ))
                    self.assertEqual([request.method for request in captured_requests], ["GET", "GET"])
                    self.assertIn("offset=50", captured_requests[1].url)
                    self.assertEqual(control.request_count, 2)

    def test_continuous_playlist_list_rejects_malformed_entries(self):
        from publishers.spotify.request_control import SpotifyRequestControl

        for item in (None, {}, {"name": "BODY_SENTINEL"}, {"id": "playlist"},
                     {"id": "", "name": ""}, {"id": "playlist", "name": None},
                     {"id": "playlist", "name": 42}, {"id": "playlist", "name": True},
                     {"id": "playlist", "name": []}, {"id": "playlist", "name": {}}):
            with self.subTest(item=item):
                response = HttpResponse(200, {}, json.dumps({
                    "items": [{"id": "valid-playlist", "name": "BODY_SENTINEL"}, item],
                    "next": None,
                }))
                control = SpotifyRequestControl(continuous=True)
                client = SpotifyClient(transport=lambda request: response, request_control=control)

                with self.assertRaises(SpotifyApiError) as caught:
                    client.list_current_user_playlists("TOKEN_SENTINEL")

                self.assertEqual(control.request_count, 1)
                self.assertNotIn("BODY_SENTINEL", str(caught.exception))
                self.assertNotIn("TOKEN_SENTINEL", str(caught.exception))

    def test_get_playlist_items_reads_tracks_across_pages(self):
        captured_requests = []
        responses = [
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"track":{"uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}}],'
                    '"next":"next-page"}'
                ),
            ),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"track":{"uri":"spotify:track:beta","name":"Beta One",'
                    '"artists":[{"name":"Beta Artist"}],"album":{"name":"Beta Album"}}}],'
                    '"next":null}'
                ),
            ),
        ]

        def transport(request):
            captured_requests.append(request)
            return responses.pop(0)

        client = SpotifyClient(transport=transport)

        items = client.get_playlist_items(access_token="access-token", playlist_id="playlist-1")

        self.assertEqual(
            items,
            (
                SpotifyPlaylistItem(
                    uri="spotify:track:alpha",
                    name="Alpha One",
                    artists=("Alpha Artist",),
                    album_name="Alpha Album",
                ),
                SpotifyPlaylistItem(
                    uri="spotify:track:beta",
                    name="Beta One",
                    artists=("Beta Artist",),
                    album_name="Beta Album",
                    position=50,
                ),
            ),
        )
        self.assertEqual(captured_requests[0].method, "GET")
        self.assertIn("/playlists/playlist-1/items?", captured_requests[0].url)
        self.assertIn("offset=0", captured_requests[0].url)
        self.assertIn("offset=50", captured_requests[1].url)

    def test_get_playlist_items_reads_added_at_and_zero_based_positions(self):
        captured_requests = []
        responses = [
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"added_at":"2026-01-01T00:00:00Z",'
                    '"track":{"uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}}],'
                    '"next":"next-page"}'
                ),
            ),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"added_at":"2026-01-02T00:00:00Z",'
                    '"track":{"uri":"spotify:track:beta","name":"Beta One",'
                    '"artists":[{"name":"Beta Artist"}],"album":{"name":"Beta Album"}}}],'
                    '"next":null}'
                ),
            ),
        ]

        def transport(request):
            captured_requests.append(request)
            return responses.pop(0)

        client = SpotifyClient(transport=transport)

        items = client.get_playlist_items(access_token="access-token", playlist_id="playlist-1")

        self.assertEqual(
            items,
            (
                SpotifyPlaylistItem(
                    uri="spotify:track:alpha",
                    name="Alpha One",
                    artists=("Alpha Artist",),
                    album_name="Alpha Album",
                    added_at="2026-01-01T00:00:00Z",
                    position=0,
                ),
                SpotifyPlaylistItem(
                    uri="spotify:track:beta",
                    name="Beta One",
                    artists=("Beta Artist",),
                    album_name="Beta Album",
                    added_at="2026-01-02T00:00:00Z",
                    position=50,
                ),
            ),
        )
        self.assertIn("added_at", captured_requests[0].url)

    def test_get_playlist_items_reads_current_item_field(self):
        captured_requests = []
        responses = [
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"items":[{"item":{"type":"track","uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}}],'
                    '"next":null,"total":1}'
                ),
            ),
        ]

        def transport(request):
            captured_requests.append(request)
            return responses.pop(0)

        client = SpotifyClient(transport=transport)

        items = client.get_playlist_items(access_token="access-token", playlist_id="playlist-1")

        self.assertEqual(
            items,
            (
                SpotifyPlaylistItem(
                    uri="spotify:track:alpha",
                    name="Alpha One",
                    artists=("Alpha Artist",),
                    album_name="Alpha Album",
                ),
            ),
        )
        self.assertIn("item%28uri", captured_requests[0].url)

    def test_get_playlist_items_rejects_unparsed_nonempty_pages(self):
        responses = [
            HttpResponse(
                status=200,
                headers={},
                body='{"items":[{"item":{"type":"track","name":"Alpha One"}}],"next":null,"total":1}',
            ),
        ]

        def transport(request):
            return responses.pop(0)

        client = SpotifyClient(transport=transport)

        with self.assertRaisesRegex(SpotifyApiError, "could not parse any playlist tracks"):
            client.get_playlist_items(access_token="access-token", playlist_id="playlist-1")

    def test_create_playlist_posts_private_playlist_and_parses_result(self):
        captured_requests = []

        def transport(request):
            captured_requests.append(request)
            return HttpResponse(
                status=201,
                headers={},
                body=(
                    '{"id":"playlist-1","name":"Discogs - House",'
                    '"external_urls":{"spotify":"https://open.spotify.com/playlist/playlist-1"}}'
                ),
            )

        client = SpotifyClient(transport=transport)

        playlist = client.create_playlist(
            access_token="access-token",
            name="Discogs - House",
            public=False,
            description="Generated from Discogs collection",
        )

        self.assertEqual(
            playlist,
            SpotifyPlaylist(
                playlist_id="playlist-1",
                name="Discogs - House",
                url="https://open.spotify.com/playlist/playlist-1",
            ),
        )
        self.assertEqual(captured_requests[0].method, "POST")
        self.assertEqual(captured_requests[0].url, "https://api.spotify.com/v1/me/playlists")
        self.assertEqual(
            json.loads(captured_requests[0].body.decode("utf-8")),
            {
                "name": "Discogs - House",
                "public": False,
                "description": "Generated from Discogs collection",
            },
        )

    def test_add_playlist_items_posts_uri_batches_of_one_hundred(self):
        captured_requests = []

        def transport(request):
            captured_requests.append(request)
            return HttpResponse(status=201, headers={}, body="{}")

        client = SpotifyClient(transport=transport)
        uris = tuple(f"spotify:track:{index}" for index in range(101))

        result = client.add_playlist_items(
            access_token="access-token",
            playlist_id="playlist-1",
            uris=uris,
        )

        self.assertIsNone(result)
        self.assertEqual([request.method for request in captured_requests], ["POST", "POST"])
        self.assertEqual(captured_requests[0].url, "https://api.spotify.com/v1/playlists/playlist-1/items")
        self.assertEqual(len(json.loads(captured_requests[0].body.decode("utf-8"))["uris"]), 100)
        self.assertEqual(json.loads(captured_requests[1].body.decode("utf-8"))["uris"], ["spotify:track:100"])
        self.assertNotIn("position", json.loads(captured_requests[0].body.decode("utf-8")))
        self.assertNotIn("position", json.loads(captured_requests[1].body.decode("utf-8")))

    def test_add_playlist_items_posts_position_when_provided(self):
        captured_requests = []

        def transport(request):
            captured_requests.append(request)
            return HttpResponse(status=201, headers={}, body="{}")

        client = SpotifyClient(transport=transport)

        client.add_playlist_items(
            access_token="access-token",
            playlist_id="playlist-1",
            uris=("spotify:track:alpha", "spotify:track:beta"),
            position=2,
        )

        self.assertEqual(
            json.loads(captured_requests[0].body.decode("utf-8")),
            {
                "uris": ["spotify:track:alpha", "spotify:track:beta"],
                "position": 2,
            },
        )

    def test_replace_playlist_items_puts_first_uri_batch(self):
        captured_requests = []

        def transport(request):
            captured_requests.append(request)
            return HttpResponse(status=200, headers={}, body="{}")

        client = SpotifyClient(transport=transport)

        result = client.replace_playlist_items(
            access_token="access-token",
            playlist_id="playlist-1",
            uris=("spotify:track:alpha", "spotify:track:beta"),
        )

        self.assertIsNone(result)
        self.assertEqual(captured_requests[0].method, "PUT")
        self.assertEqual(captured_requests[0].url, "https://api.spotify.com/v1/playlists/playlist-1/items")
        self.assertEqual(
            json.loads(captured_requests[0].body.decode("utf-8"))["uris"],
            ["spotify:track:alpha", "spotify:track:beta"],
        )

    def test_add_playlist_items_raises_spotify_api_error_for_non_201(self):
        def transport(request):
            return HttpResponse(status=400, headers={}, body="fixed body")

        client = SpotifyClient(transport=transport)

        with self.assertRaises(SpotifyApiError) as raised:
            client.add_playlist_items(
                access_token="access-token",
                playlist_id="playlist-1",
                uris=("spotify:track:alpha",),
            )

        self.assertEqual(
            str(raised.exception),
            "Spotify playlist add items failed with status 400: fixed body",
        )

    def test_replace_playlist_items_raises_spotify_api_error_for_non_200(self):
        def transport(request):
            return HttpResponse(status=400, headers={}, body="fixed body")

        client = SpotifyClient(transport=transport)

        with self.assertRaises(SpotifyApiError) as raised:
            client.replace_playlist_items(
                access_token="access-token",
                playlist_id="playlist-1",
                uris=("spotify:track:alpha",),
            )

        self.assertEqual(
            str(raised.exception),
            "Spotify playlist replace items failed with status 400: fixed body",
        )

    def test_add_playlist_items_preserves_success_response_json_validation(self):
        def transport(request):
            return HttpResponse(status=201, headers={}, body="not json")

        client = SpotifyClient(transport=transport)

        with self.assertRaises(json.JSONDecodeError):
            client.add_playlist_items(
                access_token="access-token",
                playlist_id="playlist-1",
                uris=("spotify:track:alpha",),
            )

    def test_replace_playlist_items_preserves_success_response_json_validation(self):
        def transport(request):
            return HttpResponse(status=200, headers={}, body="not json")

        client = SpotifyClient(transport=transport)

        with self.assertRaises(json.JSONDecodeError):
            client.replace_playlist_items(
                access_token="access-token",
                playlist_id="playlist-1",
                uris=("spotify:track:alpha",),
            )

    def test_track_search_retries_one_gateway_failure_and_parses_success(self):
        responses = iter((
            HttpResponse(502, {}, "first gateway failure"),
            HttpResponse(
                200,
                {},
                '{"tracks":{"items":[{"uri":"spotify:track:alpha","name":"Alpha One",'
                '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}]}}',
            ),
        ))
        requests: list[HttpRequest] = []
        sleeps: list[float] = []

        def transport(request: HttpRequest) -> HttpResponse:
            requests.append(request)
            return next(responses)

        client = SpotifyClient(transport=transport, sleep=sleeps.append)
        candidates = client.search_tracks("token", 'track:"Alpha One" artist:"Alpha Artist"')

        self.assertEqual(tuple(candidate.uri for candidate in candidates), ("spotify:track:alpha",))
        self.assertEqual([request.method for request in requests], ["GET", "GET"])
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(client.request_control.request_count, 2)
        self.assertEqual(sleeps, [1.0])

    def test_track_search_gateway_retry_budget_survives_rate_limit_retry(self):
        first_failure = HttpResponse(502, {}, "first gateway failure")
        last_failure = HttpResponse(502, {}, "last gateway failure")
        rate_limit = HttpResponse(429, {"Retry-After": "2"}, "")
        success = HttpResponse(200, {}, '{"tracks":{"items":[]}}')
        for failures, expected_sleeps in (
            ((first_failure, last_failure), [1.0]),
            ((first_failure, rate_limit, last_failure), [1.0, 2.0]),
        ):
            with self.subTest(statuses=[response.status for response in failures]):
                responses = iter((*failures, success))
                sleeps: list[float] = []
                client = SpotifyClient(transport=lambda request: next(responses), sleep=sleeps.append)

                with self.assertRaisesRegex(SpotifyApiError, "status 502: last gateway failure"):
                    client.search_tracks("token", "query")

                self.assertEqual(client.request_control.request_count, len(failures))
                self.assertEqual(sleeps, expected_sleeps)

    def test_track_search_gateway_retry_skips_continuous_and_other_statuses(self):
        from publishers.spotify.request_control import SpotifyRequestControl

        for continuous, status in ((True, 502), (False, 503)):
            with self.subTest(continuous=continuous, status=status):
                responses = iter((HttpResponse(status, {}, ""), HttpResponse(200, {}, '{"tracks":{"items":[]}}')))
                sleeps: list[float] = []
                control = SpotifyRequestControl(continuous=continuous)
                client = SpotifyClient(
                    transport=lambda request: next(responses), sleep=sleeps.append, request_control=control,
                )

                with self.assertRaisesRegex(SpotifyApiError, f"status {status}"):
                    client.search_tracks("token", "query")

                self.assertEqual(control.request_count, 1)
                self.assertEqual(sleeps, [])

    def test_album_search_gateway_failure_is_not_retried(self):
        responses = iter((HttpResponse(502, {}, ""), HttpResponse(200, {}, '{"albums":{"items":[]}}')))
        sleeps: list[float] = []
        client = SpotifyClient(transport=lambda request: next(responses), sleep=sleeps.append)

        with self.assertRaisesRegex(SpotifyApiError, "status 502"):
            client.search_albums("token", "query")

        self.assertEqual(client.request_control.request_count, 1)
        self.assertEqual(sleeps, [])

    def test_gateway_retry_does_not_use_the_generic_request_default(self):
        failure = HttpResponse(502, {}, "generic gateway failure")
        responses = iter((failure, HttpResponse(200, {}, '{"id":"test-user"}')))
        sleeps: list[float] = []
        client = SpotifyClient(transport=lambda request: next(responses), sleep=sleeps.append)
        request = HttpRequest("GET", "https://api.spotify.com/v1/me", {})

        self.assertEqual(client.request_with_rate_limit_retries(request), failure)
        self.assertEqual(client.request_control.request_count, 1)
        self.assertEqual(sleeps, [])

    def test_gateway_retry_does_not_replay_playlist_replace(self):
        responses = iter((HttpResponse(502, {}, ""), HttpResponse(200, {}, "{}")))
        sleeps: list[float] = []
        client = SpotifyClient(transport=lambda request: next(responses), sleep=sleeps.append)

        with self.assertRaisesRegex(SpotifyApiError, "status 502"):
            client.replace_playlist_items("token", "playlist", ("spotify:track:alpha",))

        self.assertEqual(client.request_control.request_count, 1)
        self.assertEqual(sleeps, [])

    def test_search_tracks_honors_retry_after_before_retrying_rate_limit(self):
        responses = [
            HttpResponse(status=429, headers={"Retry-After": "2"}, body='{"error":"rate limited"}'),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"tracks":{"items":[{"uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}]}}'
                ),
            ),
        ]
        sleep_calls = []

        def transport(request):
            return responses.pop(0)

        client = SpotifyClient(transport=transport, sleep=sleep_calls.append)

        candidates = client.search_tracks(
            access_token="access-token",
            query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
        )

        self.assertEqual(sleep_calls, [2.0])
        self.assertEqual(candidates[0].uri, "spotify:track:alpha")

    def test_search_tracks_writes_safe_debug_logs_for_rate_limit_retries(self):
        responses = [
            HttpResponse(status=429, headers={"Retry-After": "2"}, body="Too many requests"),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"tracks":{"items":[{"uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}]}}'
                ),
            ),
        ]
        debug_lines = []

        def transport(request):
            return responses.pop(0)

        client = SpotifyClient(
            transport=transport,
            sleep=lambda _seconds: None,
            debug_log=debug_lines.append,
        )

        candidates = client.search_tracks(
            access_token="access-token",
            query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
        )

        self.assertEqual(candidates[0].uri, "spotify:track:alpha")
        self.assertEqual(
            debug_lines,
            [
                "spotify_search_request attempt=1",
                "spotify_search_response attempt=1 status=429 retry_after=2",
                "spotify_rate_limit_retry attempt=1 max_retries=3 wait_seconds=2.0",
                "spotify_search_request attempt=2",
                "spotify_search_response attempt=2 status=200 retry_after=(none)",
            ],
        )
        self.assertNotIn("Alpha One", "\n".join(debug_lines))
        self.assertNotIn("access-token", "\n".join(debug_lines))

    def test_search_tracks_writes_transport_error_kind_for_status_zero(self):
        debug_lines = []

        def transport(request):
            return HttpResponse(
                status=0,
                headers={},
                body="<urlopen error [Errno 8] nodename nor servname provided>",
            )

        client = SpotifyClient(
            transport=transport,
            debug_log=debug_lines.append,
        )

        with self.assertRaisesRegex(SpotifyApiError, "Spotify search failed with status 0"):
            client.search_tracks(
                access_token="access-token",
                query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
            )

        self.assertEqual(
            debug_lines,
            [
                "spotify_search_request attempt=1",
                "spotify_search_response attempt=1 status=0 retry_after=(none) transport_error=dns_or_name_resolution",
            ],
        )
        self.assertNotIn("Alpha One", "\n".join(debug_lines))
        self.assertNotIn("access-token", "\n".join(debug_lines))

    def test_search_tracks_reads_retry_after_header_case_insensitively(self):
        responses = [
            HttpResponse(status=429, headers={"retry-after": "3"}, body="Too many requests"),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"tracks":{"items":[{"uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}]}}'
                ),
            ),
        ]
        sleep_calls = []

        def transport(request):
            return responses.pop(0)

        client = SpotifyClient(transport=transport, sleep=sleep_calls.append)

        candidates = client.search_tracks(
            access_token="access-token",
            query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
        )

        self.assertEqual(sleep_calls, [3.0])
        self.assertEqual(candidates[0].uri, "spotify:track:alpha")

    def test_default_retry_policy_honors_large_retry_after_values(self):
        retry_policy = SpotifyRetryPolicy()

        self.assertEqual(retry_policy.rate_limit_wait_seconds({"Retry-After": "9999"}), 9999.0)

    def test_search_tracks_retries_repeated_rate_limits_until_success(self):
        responses = [
            HttpResponse(status=429, headers={"Retry-After": "2"}, body="Too many requests"),
            HttpResponse(status=429, headers={"Retry-After": "4"}, body="Too many requests"),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"tracks":{"items":[{"uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}]}}'
                ),
            ),
        ]
        sleep_calls = []

        def transport(request):
            return responses.pop(0)

        client = SpotifyClient(
            transport=transport,
            sleep=sleep_calls.append,
            retry_policy=SpotifyRetryPolicy(max_rate_limit_retries=3),
        )

        candidates = client.search_tracks(
            access_token="access-token",
            query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
        )

        self.assertEqual(sleep_calls, [2.0, 4.0])
        self.assertEqual(candidates[0].uri, "spotify:track:alpha")

    def test_search_tracks_uses_fallback_wait_when_rate_limit_has_no_retry_after(self):
        responses = [
            HttpResponse(status=429, headers={}, body="Too many requests"),
            HttpResponse(
                status=200,
                headers={},
                body=(
                    '{"tracks":{"items":[{"uri":"spotify:track:alpha","name":"Alpha One",'
                    '"artists":[{"name":"Alpha Artist"}],"album":{"name":"Alpha Album"}}]}}'
                ),
            ),
        ]
        sleep_calls = []

        def transport(request):
            return responses.pop(0)

        client = SpotifyClient(
            transport=transport,
            sleep=sleep_calls.append,
            retry_policy=SpotifyRetryPolicy(max_rate_limit_retries=1, fallback_retry_after_seconds=30),
        )

        candidates = client.search_tracks(
            access_token="access-token",
            query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
        )

        self.assertEqual(sleep_calls, [30.0])
        self.assertEqual(candidates[0].uri, "spotify:track:alpha")

    def test_search_tracks_reports_rate_limit_after_retry_budget_is_exhausted(self):
        responses = [
            HttpResponse(status=429, headers={"Retry-After": "1"}, body="Too many requests"),
            HttpResponse(status=429, headers={"Retry-After": "1"}, body="Too many requests"),
            HttpResponse(status=429, headers={"Retry-After": "1"}, body="Too many requests"),
        ]
        sleep_calls = []

        def transport(request):
            return responses.pop(0)

        client = SpotifyClient(
            transport=transport,
            sleep=sleep_calls.append,
            retry_policy=SpotifyRetryPolicy(max_rate_limit_retries=2),
        )

        with self.assertRaisesRegex(SpotifyRateLimitRetriesExhaustedError, "Spotify rate limit retries were exhausted"):
            client.search_tracks(
                access_token="access-token",
                query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
            )

        self.assertEqual(sleep_calls, [1.0, 1.0])

    def test_search_tracks_fails_fast_when_retry_after_exceeds_max_wait(self):
        responses = [
            HttpResponse(status=429, headers={"Retry-After": "9999"}, body="Too many requests"),
        ]
        sleep_calls = []
        debug_lines = []

        def transport(request):
            return responses.pop(0)

        client = SpotifyClient(
            transport=transport,
            sleep=sleep_calls.append,
            retry_policy=SpotifyRetryPolicy(max_rate_limit_retries=1, max_rate_limit_wait_seconds=480),
            debug_log=debug_lines.append,
        )

        with self.assertRaises(SpotifyRateLimitDeferredError) as error:
            client.search_tracks(
                access_token="access-token",
                query='track:"Alpha One" artist:"Alpha Artist" album:"Alpha Album"',
            )

        self.assertEqual(
            str(error.exception),
            "Spotify rate limit Retry-After is 2 hours 46 minutes 39 seconds, exceeding max wait 8 minutes. "
            "Retry later. After the cooldown expires, run only scripts/publishers/spotify/publish_playlist.py.",
        )
        self.assertEqual(sleep_calls, [])
        self.assertEqual(
            debug_lines,
            [
                "spotify_search_request attempt=1",
                "spotify_search_response attempt=1 status=429 retry_after=9999",
                "spotify_rate_limit_deferred attempt=1 max_wait_seconds=480 retry_after_seconds=9999.0",
            ],
        )
        self.assertNotIn("Alpha One", "\n".join(debug_lines))
        self.assertNotIn("access-token", "\n".join(debug_lines))


class RenewableSpotifyClientTests(unittest.TestCase):
    def test_provider_overrides_stale_endpoint_token_at_transport(self):
        requests = []

        class Provider:
            def get_access_token(self, force_refresh=False):
                return "fresh"

        def transport(request):
            requests.append(request)
            return HttpResponse(200, {}, '{"id":"owner"}')

        client = SpotifyClient(transport=transport)
        client.token_provider = Provider()
        client.get_current_user_id("stale")
        self.assertEqual(requests[0].headers["Authorization"], "Bearer fresh")

    def test_refresh_after_pacing_records_actual_dispatch_and_preserves_omitted_fields(self):
        import tempfile
        from pathlib import Path
        from publishers.spotify.env import SpotifySettings
        from publishers.spotify.session import SpotifySession
        from publishers.spotify.token_cache import SpotifyToken, load_spotify_token, save_spotify_token
        from publishers.spotify.request_control import SpotifyRequestControl
        from tests.spotify.test_request_control import FakeClock

        clock = FakeClock()
        starts = []
        tokens = []
        refresh_starts = []
        with tempfile.TemporaryDirectory() as directory:
            settings = SpotifySettings("client", "http://localhost/callback", Path(directory) / "token.json")
            original = SpotifyToken("old", "refresh", 61, "scope", "Bearer")
            save_spotify_token(settings.token_cache_path, original)

            def token_transport(request):
                refresh_starts.append(clock.now)
                clock.sleep(2)
                return HttpResponse(200, {}, '{"access_token":"fresh","expires_in":3600}')

            session = SpotifySession(settings, original, ("scope",), wall_time=clock.monotonic, token_transport=token_transport)

            def transport(request):
                starts.append(clock.now)
                tokens.append(request.headers["Authorization"])
                saved = load_spotify_token(settings.token_cache_path)
                assert saved is not None
                self.assertEqual(request.headers["Authorization"], "Bearer " + saved.access_token)
                self.assertEqual(saved.refresh_token, "refresh")
                self.assertEqual(saved.scope, "scope")
                return HttpResponse(200, {}, '{"id":"owner"}')

            control = SpotifyRequestControl(1, monotonic=clock.monotonic, sleep=clock.sleep)
            client = SpotifyClient(transport=transport, request_control=control, token_provider=session)
            for _ in range(3):
                client.get_current_user_id("ignored")
            self.assertEqual(starts, [0, 3, 4])
            self.assertEqual(refresh_starts, [1])
            self.assertEqual(tokens, ["Bearer old", "Bearer fresh", "Bearer fresh"])
            self.assertEqual(control.request_count, 3)
            self.assertEqual(session.refresh_count, 1)

    def test_one_forced_refresh_for_get_and_rejected_post_with_paced_retry(self):
        from publishers.spotify.client import SpotifyAuthenticationError
        from publishers.spotify.request_control import SpotifyRequestControl
        from tests.spotify.test_request_control import FakeClock

        for method in ("GET", "POST"):
            for statuses in ((401, 200), (401, 401), (403,), (429, 401, 200), (401, 429, 401)):
                with self.subTest(method=method, statuses=statuses):
                    clock = FakeClock()
                    refreshes = []
                    requests = []
                    starts = []
                    remaining = list(statuses)

                    class Provider:
                        def get_access_token(self, force_refresh=False):
                            refreshes.append(force_refresh)
                            return "fresh" if any(refreshes) else "old"

                    def transport(request):
                        requests.append(request)
                        starts.append(clock.now)
                        return HttpResponse(remaining.pop(0), {"Retry-After": "2"}, '{"secret":"response-secret"}')

                    control = SpotifyRequestControl(1, monotonic=clock.monotonic, sleep=clock.sleep)
                    client = SpotifyClient(transport=transport, sleep=clock.sleep, request_control=control, token_provider=Provider())
                    request = HttpRequest(method, "https://api.spotify.com/v1/example", {"Authorization":"Bearer ignored", "Content-Type":"application/json"}, b'{"uris":["spotify:track:a"]}' if method == "POST" else None)
                    if statuses[-1] != 200:
                        with self.assertRaises(SpotifyAuthenticationError) as caught:
                            client.request_with_rate_limit_retries(request)
                        self.assertNotIn("response-secret", str(caught.exception))
                    else:
                        self.assertEqual(client.request_with_rate_limit_retries(request).status, 200)
                    self.assertEqual(len(requests), len(statuses))
                    self.assertEqual(sum(refreshes), 0 if statuses == (403,) else 1)
                    self.assertEqual(control.request_count, len(statuses))
                    self.assertTrue(all(b-a >= 1 for a,b in zip(starts, starts[1:])))
                    self.assertTrue(all(r.body == request.body and r.headers["Content-Type"] == "application/json" for r in requests))
                    self.assertEqual(requests[0].headers["Authorization"], "Bearer old")
                    if 401 in statuses and len(statuses) > 1:
                        self.assertEqual(requests[-1].headers["Authorization"], "Bearer fresh")

    def test_uncertain_write_is_never_replayed_and_provider_none_stays_compatible(self):
        for failure in (HttpResponse(500, {}, ""), TimeoutError("uncertain"), HttpResponse(401, {}, ""), HttpResponse(403, {}, "")):
            with self.subTest(failure=failure):
                requests = []

                def transport(request):
                    requests.append(request)
                    if isinstance(failure, Exception):
                        raise failure
                    return failure

                client = SpotifyClient(transport=transport)
                request = HttpRequest("POST", "https://api.spotify.com/v1/example", {"Authorization":"Bearer raw"}, b"body")
                if isinstance(failure, Exception):
                    with self.assertRaises(TimeoutError):
                        client.request_with_rate_limit_retries(request)
                else:
                    self.assertEqual(client.request_with_rate_limit_retries(request), failure)
                self.assertEqual(requests, [request])

    def test_provider_does_not_retry_transport_or_server_write_failure(self):
        class Provider:
            def get_access_token(self, force_refresh=False):
                if force_refresh:
                    raise AssertionError("Uncertain writes must not force refresh")
                return "fresh"

        for failure in (HttpResponse(500, {}, ""), TimeoutError("uncertain")):
            requests = []

            def transport(request):
                requests.append(request)
                if isinstance(failure, Exception):
                    raise failure
                return failure

            client = SpotifyClient(transport=transport, token_provider=Provider())
            with self.assertRaises((SpotifyApiError, TimeoutError)):
                client.add_playlist_items("ignored", "target", ("spotify:track:one",))
            self.assertEqual(len(requests), 1)


if __name__ == "__main__":
    unittest.main()
