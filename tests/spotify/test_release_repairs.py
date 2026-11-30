"""Publisher outcomes for edition-backed joined credits and title spellings."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import json
from urllib.parse import parse_qs, urlsplit

from .test_publish_playlist import (
    AlbumPublishingSpotifyClient, DiscogsTrack, ReleaseTracklistLookup, SpotifyAlbumCandidate,
    SpotifyAlbumTrack, SpotifyApiError, SpotifyPlaylist, SpotifyPlaylistItem, SpotifyPublishInvocation,
    SpotifyRateLimitDeferredError, SpotifyRequestControl, SpotifyTrackCandidate, build_spotify_track_search_queries, playlist_row,
    playlist_track, publish_spotify_playlists, write_playlist_master,
)
from publishers.spotify.match_cache import (
    MATCHER_VERSION, cache_track_match, load_spotify_track_match_cache, record_cached_recording_conflict,
    save_spotify_track_match_cache,
    spotify_track_match_key,
)
from publishers.spotify.matching import MANUAL_URI_ONLY_MATCH_STRATEGY, TrackMatchDecision
from publishers.spotify.client import HttpResponse, SpotifyClient, parse_playlist_item_track
from publishers.spotify.release_matching import resolve_release_with_album


class EvidenceClient(AlbumPublishingSpotifyClient):
    def __init__(self, album, listing, searches):
        super().__init__((album,), {album.album_id: listing}, searches)
        self.album = album
        self.broad_albums: tuple[SpotifyAlbumCandidate, ...] = (album,)
        self.pages = {}
        self.detail_calls = []
        self.detail_error: SpotifyApiError | None = None
        self.playlists = [SpotifyPlaylist("target", "Repairs", "", self.current_user_id)]

    def search_albums_with_coverage(self, access_token, query, limit=10):
        self.album_searches.append((access_token, query, limit))
        return ((self.album,) if 'artist:"' in query else self.broad_albums), True

    def get_album_tracks_with_coverage(self, access_token, album_id):
        return self.get_album_tracks(access_token, album_id), True

    def search_tracks_with_page_evidence(self, access_token, query, limit=10):
        hits = self.search_tracks(access_token, query, limit)
        return self.pages.get(query, (hits, "complete" if query.startswith('track:"') else "truncated"))

    def get_track_observation(self, access_token, track_id):
        self.detail_calls.append(track_id)
        if self.detail_error:
            raise self.detail_error
        return self.candidates_by_uri[f"spotify:track:{track_id}"]


def pressing(joined=False):
    names = ("Current", "Northern Lights", "Rivière", "In Between", "Driftwood", "Glass City", "Southbound")
    if joined:
        names = (*names, "Old Station")
    artist = "North & Vale" if joined else "Vale"
    rows = tuple(playlist_track("Repairs", "101", "Estuary", name, artist, str(i))
                 for i, name in enumerate(names, 1))
    artists = ("North", "Vale") if joined else ("Vale",)
    album = SpotifyAlbumCandidate("estuary", "spotify:album:estuary", "Estuary", artists, len(names))
    listing = tuple(
        SpotifyAlbumTrack(f"spotify:track:cut{i}", name if joined or i != 3 else "Riviere", artists, 1, i, True)
        for i, name in enumerate(names, 1)
    )
    hits = tuple(SpotifyTrackCandidate(item.uri, item.name, item.artists, album.name, album.album_id,
                                       f"USABC260000{i}", True) for i, item in enumerate(listing, 1))
    searches = {query: (hit,) for row, hit in zip(rows, hits) for query in build_spotify_track_search_queries(row)}
    client = EvidenceClient(album, listing, searches)
    if not joined:
        client.broad_albums = tuple(SpotifyAlbumCandidate(f"other{i}", f"spotify:album:other{i}",
                                    album.name, ("Another Act",), 1) for i in range(5))
        client.album_tracks_by_id.update((other.album_id, ()) for other in client.broad_albums)
    lookup = ReleaseTracklistLookup("101", artist, album.name, "2026",
        tuple(DiscogsTrack(row.track_number, row.track_name, row.artist_name) for row in rows), ())
    return rows, hits, client, lookup


class SpotifyReleaseRepairTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.master = self.directory / "Repairs" / "Repairs.csv"
        self.cache = self.directory / "matches.json"

    def publish(self, rows, client, lookup, **options):
        write_playlist_master(self.master, [playlist_row(row.release_id, row.album_name, row.track_name,
                                           row.artist_name, row.track_number) for row in rows])
        return publish_spotify_playlists(self.directory, self.directory / "report", client, "token",
            playlist_master_paths=(self.master,), discogs_tracklists={"101": lookup},
            match_cache_path=self.cache, apply=options.pop("apply", False), **options)

    def seed_held(self, rows, status):
        save_spotify_track_match_cache(self.cache, {spotify_track_match_key(row): {
            "release_id": row.release_id, "track_number": row.track_number, "track_name": row.track_name,
            "artist_name": row.artist_name, "album_name": row.album_name, "match_status": status,
            "matcher_version": 16, "album_recovery_attempt_matcher_version": 16,
        } for row in rows})

    def test_complete_focused_album_cannot_repair_malformed_broad_search_receipt(self):
        rows, hits, fixture, lookup = pressing(joined=True)
        artists = [{"name": artist} for artist in fixture.album.artists]
        album = dict(id="estuary", uri="spotify:album:estuary", name="Estuary", artists=artists, total_tracks=8)
        other = dict(album, id="other", uri="spotify:album:other", artists=[{"name": "Someone Else"}])
        listing = [dict(id=hit.uri.split(":")[-1], uri=hit.uri, name=hit.name, artists=artists, is_playable=True,
                        disc_number=1, track_number=i) for i, hit in enumerate(hits, 1)]
        page = dict(items=[other], limit=1, offset=0, total=2, next="https://api.spotify.com/v1/search?offset=1")
        for broad, expected_count in ((page, 8), (dict(page, items=[{}]), 0), (dict(page, next=None), 0),
                                      ({k: v for k, v in page.items() if k != "next"}, 0)):
            with self.subTest(broad=broad):
                def transport(request):
                    url = urlsplit(request.url)
                    if url.path.endswith("/tracks"):
                        result = dict(items=listing, limit=50, offset=0, total=8, next=None)
                    elif 'artist:"' in parse_qs(url.query)["q"][0]:
                        result = {"albums": dict(page, items=[album], total=1, next=None)}
                    else:
                        result = {"albums": broad}
                    return HttpResponse(200, {}, json.dumps(result))
                result = resolve_release_with_album(rows, SpotifyClient(transport=transport), "token",
                                                    search_limit=1, source_tracklist=lookup)
                self.assertEqual(len(result.decisions), expected_count)

    def test_accented_recording_is_added_once_and_reports_existing_even_with_partial_metadata(self):
        rows, hits, client, lookup = pressing()
        self.seed_held(rows, "ambiguous")
        hit = hits[2]
        for name, expected in (("Wrong Song", "ambiguous"), ("Riviere", "already_present"), ("", "already_present")):
            with self.subTest(name=name):
                client.playlist_items_by_id["target"] = [SpotifyPlaylistItem(hit.uri, name, (), "", position=13)]
                summary = self.publish(rows, client, lookup)
                self.assertEqual(summary.decisions[2].status, expected)
                self.assertEqual(summary.decisions[2].spotify_uri, "" if expected == "ambiguous" else hit.uri)
        client.playlist_items_by_id["target"] = []
        preview = self.publish(rows, client, lookup)
        self.assertEqual((preview.decisions[2].status, preview.decisions[2].spotify_uri), ("would_add", hit.uri))
        applied = self.publish(rows, client, lookup, apply=True)
        self.assertEqual(applied.decisions[2].status, "added")
        self.assertEqual(self.publish(rows, client, lookup, apply=True).decisions[2].status, "already_present")
        self.assertEqual(sum(batch.count(hit.uri) for _, batch, _ in client.add_calls), 1)
        record = load_spotify_track_match_cache(self.cache)[spotify_track_match_key(rows[2])]
        self.assertEqual(record["spelling_coverage"], "scoped_album")

    def test_strict_spelling_position_reopens_current_cache_miss_despite_ordinary_alignment(self):
        rows, hits, client, lookup = pressing()
        client.broad_albums = (client.album,)
        target, hit = rows[2], hits[2]
        records = {}
        cache_track_match(records, TrackMatchDecision(
            target, "ambiguous", "", "Previous searches could not confirm a spelling match",
            review_candidates=(hit,),
        ))
        save_spotify_track_match_cache(self.cache, records)

        result = self.publish(rows, client, lookup)

        self.assertEqual((result.decisions[2].status, result.decisions[2].spotify_uri), ("would_add", hit.uri))
        self.assertEqual([query for _, query, _ in client.searches], list(build_spotify_track_search_queries(target)))

    def test_spelling_requires_two_complete_queries_and_consistent_broad_observations(self):
        rows, hits, client, lookup = pressing()
        queries = build_spotify_track_search_queries(rows[2])
        hit = hits[2]
        rival = replace(hit, uri="spotify:track:rival", album_id="rival", isrc="USABC2600999")
        for query, page in ((queries[0], ((), "complete")), (queries[1], ((hit,), "truncated")),
                            (queries[1], ((hit, rival), "complete")), (queries[-1], ((hit,), "invalid")),
                            (queries[-1], ((replace(hit, isrc="USABC2600999"),), "truncated"))):
            with self.subTest(query=query, page=page):
                self.seed_held(rows, "ambiguous")
                client.pages = {query: page}
                summary = self.publish(rows, client, lookup)
                self.assertEqual((summary.decisions[2].status, summary.decisions[2].spotify_uri), ("ambiguous", ""))

    def test_joined_credit_recovers_all_positions_on_a_one_search_budget_and_rechecks_playability(self):
        rows, hits, client, lookup = pressing(joined=True)
        self.seed_held(rows, "unmatched")
        first = self.publish(rows, client, lookup, max_new_searches_per_run=1)
        self.assertEqual([(row.status, row.spotify_uri) for row in first.decisions],
                         [("would_add", hit.uri) for hit in hits])
        listing = client.album_tracks_by_id["estuary"]
        client.album_tracks_by_id["estuary"] = (listing[0], replace(listing[1], is_playable=False), *listing[2:])
        second = self.publish(rows, client, lookup)
        self.assertEqual(second.decisions[1].spotify_uri, "")
        self.assertEqual(second.would_add_count, 7)

    def test_partial_playlist_artist_array_keeps_known_credits_and_observations(self):
        rows, hits, client, lookup = pressing(joined=True)
        hit = hits[0]
        def observation(artist):
            return parse_playlist_item_track(dict(uri=hit.uri, name=hit.name, album={"name": hit.album_name},
                                                  artists=[{"name": artist}, {}]))
        for artists, status in ((("North",), "already_present"), (("North", 42), "already_present"),
                                (("North", "42"), "ambiguous"), (("North", "Different"), "ambiguous")):
            with self.subTest(artists=artists):
                client.playlist_items_by_id["target"] = [observation(artist) for artist in artists]
                self.assertEqual(self.publish(rows, client, lookup).decisions[0].status, status)

    def test_joined_recovery_preserves_manual_and_ordinary_matches_and_protected_conflicts(self):
        rows, hits, client, lookup = pressing(joined=True)
        self.seed_held(rows, "unmatched")
        records = load_spotify_track_match_cache(self.cache)
        records[spotify_track_match_key(rows[0])].update(
            match_status="manual", match_strategy=MANUAL_URI_ONLY_MATCH_STRATEGY, spotify_uri="spotify:track:manual",
        )
        records[spotify_track_match_key(rows[1])].update(match_status="matched", spotify_uri="spotify:track:prior")
        record_cached_recording_conflict(records[spotify_track_match_key(rows[3])], "Conflicting source recordings")
        save_spotify_track_match_cache(self.cache, records)
        result = self.publish(rows, client, lookup)
        self.assertEqual([d.spotify_uri for d in result.decisions],
                         ["spotify:track:manual", "spotify:track:prior", hits[2].uri, "", *[h.uri for h in hits[4:]]])
        self.assertEqual(result.decisions[3].status, "ambiguous")
        self.assertEqual(load_spotify_track_match_cache(self.cache)[spotify_track_match_key(rows[0])]["match_status"], "manual")

    def test_detail_transport_error_prevents_partial_replacement(self):
        rows, _, client, lookup = pressing(joined=True)
        listing = client.album_tracks_by_id["estuary"]
        client.album_tracks_by_id["estuary"] = (*listing[:-1], replace(listing[-1], is_playable=None))
        for error in (SpotifyApiError("Spotify track lookup failed with status 500"), SpotifyRateLimitDeferredError(300, 60)):
            with self.subTest(error=error):
                client.detail_error = error
                with self.assertRaises(type(error)):
                    self.publish(rows, client, lookup, apply=True, publisher_sync_mode="replace", allow_partial=True)
                self.assertFalse(client.replace_calls or client.add_calls)

    def test_configured_replacement_keeps_unverified_numeric_release_out_and_source_repeats_in_order(self):
        rows, hits, client, lookup = pressing(joined=True)
        unknown = tuple(playlist_track("Repairs", "202", "6.05", name, "Other Label", str(i))
                        for i, name in enumerate(("1.0", "2.0", "3.0", "4.0", "5.0", "6.0", "7.0", "8.0"), 1))
        source = (*rows, *unknown, rows[0])
        with self.assertRaises(ValueError):
            self.publish(source, client, lookup, apply=True, publisher_sync_mode="replace")
        self.assertFalse(client.replace_calls or client.add_calls)
        result = self.publish(source, client, lookup, apply=True, publisher_sync_mode="replace", allow_partial=True)
        self.assertEqual(result.unmatched_count, 8)
        self.assertTrue(all(decision.status == "unmatched" and "album" in decision.reason
                            for decision in result.decisions[8:16]))
        self.assertEqual(client.replace_calls[-1][1], (*[hit.uri for hit in hits], hits[0].uri))

    def test_one_search_cap_can_finish_accented_row_when_started_by_fresh_invocation(self):
        rows, hits, client, lookup = pressing()
        # The ordinary rows already resolved before the matcher upgrade.
        self.seed_held(rows, "ambiguous")
        records = load_spotify_track_match_cache(self.cache)
        for position, (row, hit) in enumerate(zip(rows, hits)):
            if position != 2:
                records[spotify_track_match_key(row)].update(match_status="matched", spotify_uri=hit.uri)
        save_spotify_track_match_cache(self.cache, records)
        result = self.publish(rows, client, lookup, max_new_searches_per_run=1)
        self.assertEqual((result.decisions[2].status, result.decisions[2].spotify_uri), ("would_add", hits[2].uri))

    def test_completed_detail_proofs_survive_a_cooldown_but_new_process_rechecks_them(self):
        rows, hits, client, lookup = pressing(joined=True)
        client.album_tracks_by_id["estuary"] = tuple(replace(item, is_playable=None)
                                                       for item in client.album_tracks_by_id["estuary"])
        original = client.get_track_observation
        def pause_once(access_token, track_id):
            if track_id == "cut3":
                client.get_track_observation = original
                raise SpotifyRateLimitDeferredError(300, 60)
            return original(access_token, track_id)
        client.get_track_observation = pause_once
        options = dict(completed_album_attempts=set(), invocation=SpotifyPublishInvocation(SpotifyRequestControl()))
        with self.assertRaises(SpotifyRateLimitDeferredError):
            self.publish(rows, client, lookup, **options)
        result = self.publish(rows, client, lookup, **options)
        self.assertEqual([d.spotify_uri for d in result.decisions], [hit.uri for hit in hits])
        self.assertEqual(client.detail_calls.count("cut1"), 1)
        self.publish(rows, client, lookup)
        self.assertEqual(client.detail_calls.count("cut1"), 2)

    def test_continuous_pass_reuses_recording_proof_and_rechecks_inventory(self):
        rows, hits, client, lookup = pressing(joined=True)
        extra = playlist_track("Repairs", "202", "Single", "Last Row", "Solo")
        extra_hit = SpotifyTrackCandidate("spotify:track:last", "Last Row", ("Solo",), "Single")
        client.candidates_by_query[build_spotify_track_search_queries(extra)[0]] = (extra_hit,)
        attempts = set()
        invocation = SpotifyPublishInvocation(SpotifyRequestControl())
        options = dict(completed_album_attempts=attempts, invocation=invocation, max_new_searches_per_run=1)
        first = self.publish((*rows, extra), client, lookup, **options)
        self.assertEqual(first.stop_reason, "search_budget")
        client.playlist_items_by_id["target"] = [SpotifyPlaylistItem(hits[0].uri, "", (), "")]
        before = len(client.album_searches)
        second = self.publish((*rows, extra), client, lookup, **options)
        self.assertEqual((second.stop_reason, second.decisions[0].status), ("complete", "already_present"))
        self.assertEqual(len(client.album_searches), before)

    def test_capped_pass_counts_new_spelling_confirmation_and_excludes_replay(self):
        rows, hits, client, lookup = pressing()
        rows = (*rows[:5], replace(rows[5], track_name="Gláss City", spotify_search_query="Vale Gláss City Estuary"), rows[6])
        lookup = replace(lookup, tracks=(*lookup.tracks[:5], replace(lookup.tracks[5], title=rows[5].track_name), lookup.tracks[6]))
        client.candidates_by_query.update({q: (hits[5],) for q in build_spotify_track_search_queries(rows[5])})
        separator = playlist_track("Repairs", "202", "Other Single", "Separator", "Solo")
        last = playlist_track("Repairs", "203", "Final Single", "Last Row", "Solo")
        records = {}
        for index, (row, hit) in enumerate(zip(rows, hits), 1):
            if index not in {3, 6}:
                cache_track_match(records, TrackMatchDecision(row, "matched", hit.uri, "Previously matched", hit))
        for row in (separator, last):
            hit = SpotifyTrackCandidate(f"spotify:track:cut{row.release_id}", row.track_name, ("Solo",), row.album_name)
            cache_track_match(records, TrackMatchDecision(row, "matched", hit.uri, "Previously matched", hit))
        save_spotify_track_match_cache(self.cache, records)
        source = (*rows[:3], separator, *rows[3:], last)
        options = dict(invocation=SpotifyPublishInvocation(SpotifyRequestControl()), completed_album_attempts=set(),
                       max_new_searches_per_run=1)
        for expected_index in (2, 6):
            partial = self.publish(source, client, lookup, **options)
            self.assertEqual(partial.stop_reason, "search_budget")
            self.assertEqual(partial.decisions[expected_index].match_source, "search")
            self.assertEqual(partial.decisions[expected_index].status, "would_add")
            self.assertTrue(partial.resume_progress_made)
        complete = self.publish(source, client, lookup, **options)
        self.assertEqual((complete.stop_reason, complete.search_count, complete.resume_progress_made), ("complete", 0, False))

    def test_changed_isrc_on_existing_album_hint_rechecks_release_proof(self):
        rows, hits, client, lookup = pressing()
        old_hit = replace(hits[0], isrc="USABC2600999")
        records = {}
        cache_track_match(records, TrackMatchDecision(rows[0], "ambiguous", "", "Old observation", review_candidates=(old_hit,)))
        records[spotify_track_match_key(rows[0])]["matcher_version"] = MATCHER_VERSION - 1
        save_spotify_track_match_cache(self.cache, records)
        options = dict(invocation=SpotifyPublishInvocation(SpotifyRequestControl()), completed_album_attempts=set(),
                       max_new_searches_per_run=1)

        first = self.publish(rows, client, lookup, **options)
        self.assertEqual(first.decisions[0].spotify_uri, hits[0].uri)
        self.assertEqual(len(client.album_searches), 2)
        self.publish(rows, client, lookup, **options)

        self.assertEqual(len(client.album_searches), 4)

    def test_cold_capped_spelling_reuses_its_album_and_two_structured_searches(self):
        rows, hits, client, lookup = pressing()
        invocation = SpotifyPublishInvocation(SpotifyRequestControl())
        options = dict(invocation=invocation, completed_album_attempts=set(), max_new_searches_per_run=1)
        for _ in range(len(rows) + 1):
            result = self.publish(rows, client, lookup, **options)
            if result.stop_reason == "complete":
                break
        self.assertEqual(result.stop_reason, "complete")
        self.assertEqual(result.decisions[2].spotify_uri, hits[2].uri)
        self.assertEqual(len(client.album_searches), 2)
        structured = build_spotify_track_search_queries(rows[2])[:2]
        self.assertEqual(sum(query in structured for _, query, _ in client.searches), 2)
        records = load_spotify_track_match_cache(self.cache)
        records[spotify_track_match_key(rows[0])]["spotify_album_id"] = "new-edition"
        save_spotify_track_match_cache(self.cache, records)
        result = self.publish(rows, client, lookup, invocation=invocation,
                              completed_album_attempts=options["completed_album_attempts"])
        self.assertGreater(len(client.album_searches), 2)
        self.assertEqual((result.decisions[2].status, result.decisions[2].spotify_uri), ("ambiguous", ""))
