#!/usr/bin/env python3
"""Spotify playlist publishing from generated playlist CSVs."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, cast


SCRIPTS_DIRECTORY = Path(__file__).resolve().parents[2]
if str(SCRIPTS_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))

from discogs_tracklists import ReleaseTracklistLookup, load_tracklist_cache  # noqa: E402
from publishers.spotify.authorization_flow import DEFAULT_AUTHORIZE_SCOPES, authorize_spotify_interactively  # noqa: E402
from publishers.spotify.client import (  # noqa: E402
    SpotifyAlbumLookupError,
    SpotifyApiError,
    SpotifyAuthenticationError,
    SpotifyClient,
    SpotifyPlaylist,
    SpotifyPlaylistItem,
    SpotifyPlaylistPlanningClient,
    SpotifyPlaylistPublishClient,
    SpotifyRateLimitDeferredError,
    SpotifyRateLimitPauseError,
    SpotifyRateLimitRetriesExhaustedError,
    SpotifyTrackSearchClient,
    SpotifyTrackPageClient,
    SpotifyTrackCoverageClient,
    SpotifyTrackNotFoundError,
    SpotifyTrackObservationClient,
    SpotifyTrackPageEvidenceClient,
)
from publishers.spotify.env import DEFAULT_ENV_PATH, DEFAULT_TOKEN_CACHE_PATH, load_spotify_settings  # noqa: E402
from publishers.spotify.request_control import SpotifyRequestControl, normalize_request_interval_seconds  # noqa: E402
from publishers.spotify.match_cache import (  # noqa: E402
    MATCHER_VERSION,
    album_lookup_candidates_from_cache_record,
    cache_record_has_current_album_recovery_attempt,
    cache_record_has_recording_conflict,
    cache_track_match,
    cached_track_match,
    canonical_album_recovery_candidate_ids,
    load_spotify_track_match_cache,
    record_album_recovery_attempt,
    record_cached_recording_conflict,
    record_cached_version_title_review,
    release_match_needs_live_proof,
    save_spotify_track_match_cache,
    source_track_binding,
    track_match_cache_entry,
    utc_timestamp,
)
from publishers.spotify.matching import (  # noqa: E402
    ALPHANUMERIC_SPACING_MATCH_STRATEGY,
    AMBIGUOUS,
    CATALOGUE_RECORDING_STRATEGIES,
    CATALOGUE_SPELLING_STRATEGY,
    COMPOSER_PREFIX_STRATEGY,
    EXACT_TITLE_RECORDING_STRATEGY,
    CONSTRAINED_TYPO_MATCH_REASON_PREFIX,
    ERROR,
    FEATURED_ARTIST_MATCH_REASON_PREFIX,
    LEADING_IN_TITLE_MATCH_REASON_PREFIX,
    MANUAL_URI_ONLY_MATCH_STRATEGY,
    MATCHED,
    ORIGINAL_MIX_MATCH_REASON_PREFIX,
    REPEATED_PERFORMER_CREDIT_STRATEGY,
    SPOTIFY_TRACK_SEARCH_QUERY_CHARACTER_LIMIT,
    SAME_RECORDING_EDITION_MATCH_STRATEGY,
    SPOTIFY_ORIGINAL_ANNOTATION_MATCH_STRATEGY,
    SPOTIFY_FEATURED_ARTIST_MATCH_REASON_PREFIX,
    UNMATCHED,
    VERSION_SUBSTITUTE_MATCH_STRATEGY,
    PlaylistTrack,
    SpotifyRecordingMetadata,
    TrackMatchDecision,
    SpotifyTrackCandidate,
    build_base_title_version_review_query,
    build_spotify_track_search_queries,
    candidate_matches_track,
    catalogue_spelling_strategy,
    choose_best_track_match,
    complete_version_title_review,
    exact_title_and_full_credits,
    has_aligned_album_position,
    match_exact_title_recording,
    legacy_spotify_track_identity_key,
    normalize_music_text,
    normalize_spotify_isrc,
    normalized_identity_artists,
    resolve_spotify_edition_tie,
    source_credit_names,
    spotify_candidate_identity_key,
    spotify_recording_metadata_from_values,
    spotify_track_identity_key,
    track_match_error,
)
from publishers.spotify.publish_reports import (  # noqa: E402
    build_publish_summary,
    cached_matched_publish_decision_count,
    count_publish_decisions,
    display_report_value,
    flatten_report_details,
    format_artist_names,
    format_candidate_comparison,
    format_field_comparison,
    format_final_playlist_item,
    format_publish_decision,
    format_publish_decisions,
    format_publish_review_details,
    format_spotify_artists,
    format_spotify_candidate,
    format_track_context,
    searched_matched_publish_decision_count,
    write_publish_report,
)
from publishers.spotify.publish_state import (  # noqa: E402
    SpotifyPublishState,
    load_spotify_publish_state,
    record_spotify_publish_state_track,
    save_spotify_publish_state,
    spotify_publish_state_has_track,
)
from publishers.spotify.publish_types import (  # noqa: E402
    ADDED,
    ALREADY_PRESENT,
    APPEND_SYNC_MODE,
    DEFAULT_MAX_NEW_SEARCHES_PER_RUN,
    DUPLICATE_IN_SOURCE,
    INCLUDED,
    MATCH_SOURCE_ALBUM,
    MATCH_SOURCE_CACHE,
    MATCH_SOURCE_SEARCH,
    PUBLISHER_SYNC_MODES,
    REPLACE_SYNC_MODE,
    UNLIMITED_NEW_SEARCHES_PER_RUN,
    WOULD_ADD,
    WOULD_INCLUDE,
    FinalPlaylistItem,
    InfoLog,
    PlaylistPublishContext,
    PlaylistPublishDecision,
    SpotifyPublishSummary,
    SpotifyPublishInvocation,
    SpotifyAlbumAttemptKey,
    SpotifyReleaseProof,
    SpotifyTrackSearchResult,
)
from publishers.spotify.release_matching import (  # noqa: E402
    ALBUM_EXACT_TRACK_MATCH_REASON,
    ALBUM_JOINED_CREDIT_MATCH_STRATEGY,
    ALBUM_POSITION_MATCH_REASON,
    SpotifyAlbumLookupClient,
    album_candidates_from_track_candidates,
    release_is_eligible_for_album_lookup,
    resolve_release_with_album,
)
from publishers.spotify.session import SpotifySession, get_spotify_access_token, load_existing_token  # noqa: E402
from shared.cli import EXPECTED_CLI_ERRORS, print_cli_error, print_cli_summary  # noqa: E402
from shared.cli_args import append_cli_option  # noqa: E402
from shared.debug_log import DebugLog, build_debug_logger  # noqa: E402
from shared.files import read_csv_file  # noqa: E402
from shared.playlist_selection import resolve_playlist_master_paths  # noqa: E402
from shared.progress import ProgressReporter  # noqa: E402
from shared.publisher_config import (  # noqa: E402
    DEFAULT_PLAYLIST_PREFIX,
    DEFAULT_PLAYLIST_SUFFIX,
    DEFAULT_PUBLISHER,
    DEFAULT_PUBLISHER_CONFIG_PATH,
    PublisherConfig,
    load_or_create_publisher_config,
    publisher_playlist_name,
)
from shared.reports import script_report_path  # noqa: E402
from shared.text import clean_cell  # noqa: E402
from shared.tunemymusic import TUNEMYMUSIC_COLUMNS, missing_tunemymusic_columns  # noqa: E402
from shared.workflow_paths import (  # noqa: E402
    DEFAULT_PLAYLIST_OUTPUT_DIRECTORY as SHARED_PLAYLIST_OUTPUT_DIRECTORY,
    DEFAULT_SPOTIFY_MATCH_CACHE_PATH,
    DEFAULT_SPOTIFY_PUBLISH_STATE_CACHE_PATH,
    DEFAULT_TRACKLIST_CACHE_PATH,
)


DEFAULT_PLAYLIST_OUTPUT_DIRECTORY = SHARED_PLAYLIST_OUTPUT_DIRECTORY
DEFAULT_MATCH_CACHE_PATH = DEFAULT_SPOTIFY_MATCH_CACHE_PATH
DEFAULT_PUBLISH_STATE_CACHE_PATH = DEFAULT_SPOTIFY_PUBLISH_STATE_CACHE_PATH
PLAYLIST_DESCRIPTION = "Generated from Discogs collection"
MAXIMUM_TITLE_SEARCH_PAGES = 3


@dataclass(frozen=True)
class SourceMatchEvidence:
    playlist_uri: str
    match: TrackMatchDecision


class PlaylistSourceMatches:
    def __init__(self, starting_uris: set[str]) -> None:
        self.starting_uris = starting_uris
        self.planned_uri_only_by_uri: dict[str, bool] = {}
        self.by_identity: dict[str, SourceMatchEvidence] = {}
        # Label identities record whether edition proof covers this observed or planned URI.
        self.identities_by_uri: dict[str, dict[str, bool]] = {}

    def has_conflicting_uri(
        self, decision: TrackMatchDecision, identity_key: str, *, check_cohort: bool,
    ) -> bool:
        if decision.match_strategy == MANUAL_URI_ONLY_MATCH_STRATEGY:
            return False
        cohort_uris = edition_cohort_uris(decision)
        checked_uris = cohort_uris if check_cohort and cohort_uris else {decision.spotify_uri}
        return any(
            earlier_identity != identity_key and (bool(cohort_uris) or earlier_has_proof)
            for uri in checked_uris
            for earlier_identity, earlier_has_proof in self.identities_by_uri.get(uri, {}).items()
        )

    def remember(
        self,
        identity_key: str,
        decision: TrackMatchDecision,
        publish_decision: PlaylistPublishDecision,
        existing_identity_items: Sequence[SpotifyPlaylistItem],
    ) -> str:
        status = publish_decision.status
        if status not in {WOULD_ADD, WOULD_INCLUDE, ALREADY_PRESENT, DUPLICATE_IN_SOURCE}:
            return ""

        playlist_uri = publish_decision.spotify_uri
        if status == WOULD_ADD:
            self.planned_uri_only_by_uri[playlist_uri] = publish_decision.manual_uri_only
        if publish_decision.manual_uri_only:
            return playlist_uri

        cohort_uris = edition_cohort_uris(decision)
        earlier = self.earlier_append_match(identity_key, decision, publish_decision.target_playlist_name)
        if status == DUPLICATE_IN_SOURCE:
            if earlier is not None and earlier.playlist_uri in append_equivalent_uris(decision):
                playlist_uri = earlier.playlist_uri
            elif earlier is not None or not self.planned_uri_only_by_uri.get(playlist_uri):
                return ""
        elif status == ALREADY_PRESENT and not cohort_uris and existing_identity_items:
            # Ordinary reports can show the selected URI even when inventory matched another URI.
            if not any(item.uri == playlist_uri for item in existing_identity_items):
                playlist_uri = next((item.uri for item in existing_identity_items if item.uri), "")

        if status != WOULD_INCLUDE:
            if earlier is None:
                self.by_identity[identity_key] = SourceMatchEvidence(playlist_uri, decision)
            elif earlier.playlist_uri in cohort_uris and not edition_cohort_uris(earlier.match):
                self.by_identity[identity_key] = replace(earlier, match=decision)
            if (
                decision.match_strategy == EXACT_TITLE_RECORDING_STRATEGY
                and playlist_uri in append_equivalent_uris(decision)
            ):
                for edition in decision.review_candidates:
                    edition_key = spotify_candidate_identity_key(publish_decision.target_playlist_name, edition)
                    self.by_identity.setdefault(edition_key, SourceMatchEvidence(playlist_uri, decision))
        if playlist_uri:
            identities = self.identities_by_uri.setdefault(playlist_uri, {})
            identities[identity_key] = identities.get(identity_key, False) or playlist_uri in cohort_uris
        for uri in cohort_uris:
            if uri in self.starting_uris or identity_key in self.identities_by_uri.get(uri, {}):
                self.identities_by_uri.setdefault(uri, {})[identity_key] = True
        return playlist_uri if status != WOULD_INCLUDE else ""

    def earlier_append_match(
        self, identity_key: str, decision: TrackMatchDecision, target_playlist_name: str,
    ) -> SourceMatchEvidence | None:
        existing = self.by_identity.get(identity_key)
        if existing is not None or decision.match_strategy != EXACT_TITLE_RECORDING_STRATEGY:
            return existing
        linked_uris = append_equivalent_uris(decision)
        for edition in decision.review_candidates:
            earlier = self.by_identity.get(spotify_candidate_identity_key(target_playlist_name, edition))
            if earlier is not None and earlier.playlist_uri in linked_uris:
                return earlier
        return None


@dataclass(frozen=True)
class SourceRecordingObservation:
    metadata: SpotifyRecordingMetadata
    isrc: str
    edition_proof: bool


class SourceRecordingObservations:
    """Recording observations can veto a match without reserving a playlist URI."""

    def __init__(self) -> None:
        self.by_uri: dict[str, list[SourceRecordingObservation]] = {}

    def conflict(
        self, candidates: Sequence[SpotifyTrackCandidate], *, edition_proof: bool,
    ) -> str:
        for candidate in candidates:
            isrc = normalize_spotify_isrc(candidate.isrc)
            metadata = candidate.recording_metadata()
            for earlier in self.by_uri.get(candidate.uri, ()):
                if not (edition_proof or earlier.edition_proof):
                    continue
                if isrc and earlier.isrc and isrc != earlier.isrc:
                    return "pending review because an earlier source row reported a different ISRC for the same Spotify URI"
                if metadata.conflicts_with(earlier.metadata):
                    return "pending review because an earlier source row has conflicting metadata for the same Spotify URI"
        return ""

    def remember(
        self, candidates: Sequence[SpotifyTrackCandidate], *, edition_proof: bool,
    ) -> None:
        for candidate in candidates:
            observation = SourceRecordingObservation(
                candidate.recording_metadata(), normalize_spotify_isrc(candidate.isrc), edition_proof,
            )
            earlier = self.by_uri.setdefault(candidate.uri, [])
            if observation not in earlier:
                earlier.append(observation)


@dataclass(frozen=True)
class PendingAppendTrack:
    decision_index: int
    identity_key: str
    spotify_uri: str
    source_position: int
    known_to_publisher: bool
    final_item: FinalPlaylistItem


@dataclass(frozen=True)
class AppendWriteOperation:
    decision_index: int
    identity_key: str
    spotify_uri: str
    source_position: int
    position: int | None
    known_to_publisher: bool
    final_item: FinalPlaylistItem


@dataclass(frozen=True)
class AppendPlaylistPlan:
    final_items: tuple[FinalPlaylistItem, ...]
    write_operations: tuple[AppendWriteOperation, ...]


def search_spotify_track(
    track: PlaylistTrack,
    spotify_client: SpotifyTrackSearchClient,
    access_token: str,
    search_limit: int,
    fail_on_api_error: bool = False,
    *,
    aligned_album_positions: Sequence[SpotifyTrackCandidate] = (),
    strict_spelling_positions: Sequence[SpotifyTrackCandidate] = (),
    on_search: Callable[[], None] | None = None,
) -> SpotifyTrackSearchResult:
    search_queries = build_spotify_track_search_queries(track)
    searched_queries: list[str] = []
    candidates: list[SpotifyTrackCandidate] = []
    observed_candidates: list[SpotifyTrackCandidate] = []
    query_errors: list[str] = []
    search_count = 0
    successful_search_count = 0
    ordinary_complete = True
    scoped_complete = True
    scoped_uris: set[str] = set()
    spelling_queries: dict[str, set[str]] = {}
    valid_spelling_pages = True
    page_client = spotify_client if strict_spelling_positions and isinstance(spotify_client, SpotifyTrackPageEvidenceClient) else None
    cross_release_tie: TrackMatchDecision | None = None

    for query in search_queries:
        searched_queries.append(query)
        search_count += 1
        if on_search is not None:
            on_search()
        try:
            if page_client is not None or isinstance(spotify_client, SpotifyTrackCoverageClient):
                if page_client is not None:
                    query_candidates, coverage = page_client.search_tracks_with_page_evidence(access_token, query, search_limit)
                    complete = coverage == "complete"
                    valid_spelling_pages = valid_spelling_pages and (complete or (
                        not query.startswith('track:"') and coverage == "truncated"
                    ))
                    if complete and query.startswith('track:"'):
                        spelling_queries[query] = {
                            hit.uri for hit in query_candidates
                            if catalogue_spelling_strategy(track.track_name, source_credit_names(track.artist_name), hit)
                            or exact_title_and_full_credits(track, hit)
                        }
                else:
                    assert isinstance(spotify_client, SpotifyTrackCoverageClient)
                    query_candidates, complete = spotify_client.search_tracks_with_coverage(access_token, query, search_limit)
                ordinary_complete = ordinary_complete and complete
                if query.startswith('track:"'):
                    scoped_complete = scoped_complete and complete
                    if complete:
                        scoped_uris.update(candidate.uri for candidate in query_candidates)
            else:
                query_candidates = spotify_client.search_tracks(access_token=access_token, query=query, limit=search_limit)
        except (SpotifyAuthenticationError, SpotifyRateLimitPauseError, SpotifyRateLimitDeferredError, SpotifyRateLimitRetriesExhaustedError):
            raise
        except SpotifyApiError as error:
            query_errors.append(str(error))
            if is_query_specific_spotify_search_error(error):
                continue
            if fail_on_api_error:
                raise
            return SpotifyTrackSearchResult(
                decision=track_match_error(track, str(error), search_queries=tuple(searched_queries)),
                search_count=search_count,
            )
        successful_search_count += 1
        # An untitled item can disprove edition equivalence for its URI.
        observed_candidates.extend(query_candidates)
        candidates.extend(candidate for candidate in query_candidates if candidate.name)
        decision = choose_best_track_match(
            track,
            tuple(candidates),
            search_queries=tuple(searched_queries),
            allow_leading_in_title_variant=False,
            allow_alphanumeric_spacing_fallback=False,
            allow_constrained_typo_fallback=False,
            allow_version_substitute=False,
            search_observations=observed_candidates,
            allow_catalogue_recovery=False,
        )
        if decision.status in {MATCHED, AMBIGUOUS}:
            if cross_release_tie is not None:
                continue
            if (
                decision.status == AMBIGUOUS and decision.review_candidates
                and all(
                    exact_title_and_full_credits(track, hit) and not candidate_matches_track(track, hit)
                    for hit in decision.review_candidates
                )
            ):
                cross_release_tie = decision
                continue
            return SpotifyTrackSearchResult(
                resolve_spotify_edition_tie(decision, observed_candidates), search_count,
            )

    if successful_search_count == 0 and query_errors:
        return SpotifyTrackSearchResult(
            decision=track_match_error(track, "; ".join(query_errors), search_queries=tuple(searched_queries)),
            search_count=search_count,
        )
    queries = tuple(searched_queries)
    if cross_release_tie is not None:
        decision = match_exact_title_recording(track, observed_candidates, queries)
        if decision is None:
            decision = replace(cross_release_tie, search_queries=queries)
    else:
        decision = choose_best_track_match(
            track, tuple(candidates), queries, allow_constrained_typo_fallback=False, allow_version_substitute=False,
            search_observations=observed_candidates,
            aligned_album_positions=(*aligned_album_positions, *(strict_spelling_positions if page_client else ())),
        )
    if decision.status == UNMATCHED and isinstance(spotify_client, SpotifyTrackPageClient):
        title_query = " ".join(track.track_name.split())
        if (
            0 < len(title_query) <= SPOTIFY_TRACK_SEARCH_QUERY_CHARACTER_LIMIT
            and title_query not in {" ".join(query.split()) for query in queries}
        ):
            return search_spotify_title_only(
                track, spotify_client, access_token, search_limit, observed_candidates, queries, search_count,
                ordinary_complete=ordinary_complete and not query_errors, fail_on_api_error=fail_on_api_error,
                on_search=on_search,
            )
    if decision.status == UNMATCHED:
        decision = choose_best_track_match(
            track, tuple(candidates), queries, search_observations=observed_candidates,
            allow_catalogue_recovery=False,
        )
    if query_errors and decision.match_strategy in CATALOGUE_RECORDING_STRATEGIES | {REPEATED_PERFORMER_CREDIT_STRATEGY}:
        decision = track_match_error(track, "; ".join(query_errors), search_queries=queries)
    elif decision.status == MATCHED and (
        decision.match_strategy in CATALOGUE_RECORDING_STRATEGIES | {REPEATED_PERFORMER_CREDIT_STRATEGY}
    ):
        composer = decision.match_strategy == COMPOSER_PREFIX_STRATEGY
        spelling = decision.match_strategy == CATALOGUE_SPELLING_STRATEGY
        album_covers_composer = (
            not ordinary_complete and composer and scoped_complete and decision.candidate is not None
            and decision.spotify_uri in scoped_uris
            and has_aligned_album_position(decision.candidate, aligned_album_positions)
        )
        scoped_spelling = (
            spelling and page_client is not None and valid_spelling_pages and decision.candidate is not None
            and len(decision.review_candidates) == 1
            and len(search_queries) >= 2 and bool(track.album_name.strip()) and bool(track.artist_name.strip())
            and all(spelling_queries.get(query) == {decision.spotify_uri} for query in search_queries[:2])
            and has_aligned_album_position(decision.candidate, strict_spelling_positions)
            and all(position.is_playable is not False for position in strict_spelling_positions if position.uri == decision.spotify_uri)
        )
        ordinary_spelling = (spelling and ordinary_complete and decision.candidate is not None
                             and has_aligned_album_position(decision.candidate, aligned_album_positions))
        if spelling and (scoped_spelling or ordinary_spelling):
            decision = replace(
                decision, spelling_coverage="search" if ordinary_spelling else "scoped_album",
                reason=f"{decision.reason}. The aligned source release confirms its position.",
            )
        elif spelling or (not ordinary_complete and not album_covers_composer):
            decision = replace(
                decision, status=AMBIGUOUS, candidate=None, spotify_uri="",
                reason="recovery needs review because ordinary search coverage was incomplete",
            )
        elif album_covers_composer:
            decision = replace(
                decision, composer_coverage="album",
                reason=f"{decision.reason}. The complete source album confirms its position.",
            )
        elif composer:
            decision = replace(decision, composer_coverage="search")
    return SpotifyTrackSearchResult(resolve_spotify_edition_tie(decision, observed_candidates), search_count)


def search_spotify_title_only(
    track: PlaylistTrack,
    spotify_client: SpotifyTrackPageClient,
    access_token: str,
    search_limit: int,
    ordinary: Sequence[SpotifyTrackCandidate],
    queries: tuple[str, ...],
    search_count: int,
    *,
    ordinary_complete: bool,
    fail_on_api_error: bool,
    on_search: Callable[[], None] | None,
) -> SpotifyTrackSearchResult:
    query = " ".join(track.track_name.split())
    searched = (*queries, query)
    hits: list[SpotifyTrackCandidate] = []
    offset = 0
    complete = False
    for page_number in range(1, MAXIMUM_TITLE_SEARCH_PAGES + 1):
        search_count += 1
        if on_search is not None:
            on_search()
        try:
            page = spotify_client.search_track_page(access_token, query, search_limit, offset)
        except (SpotifyAuthenticationError, SpotifyRateLimitPauseError, SpotifyRateLimitDeferredError, SpotifyRateLimitRetriesExhaustedError):
            raise
        except SpotifyApiError as error:
            if fail_on_api_error and not is_query_specific_spotify_search_error(error):
                raise
            return SpotifyTrackSearchResult(track_match_error(track, str(error), searched), search_count)
        hits.extend(replace(candidate, title_only_search=True) for candidate in page.candidates)
        if page.next_offset is None:
            complete = len({candidate.uri for candidate in hits}) == len(hits)
            break
        offset = page.next_offset

    exact = match_exact_title_recording(
        track, (*ordinary, *hits), searched, title_search_complete=complete and ordinary_complete,
    )
    if exact is None:
        exact = choose_best_track_match(
            track, tuple(candidate for candidate in ordinary if candidate.name), searched,
            search_observations=(*ordinary, *hits), allow_catalogue_recovery=False,
        )
    coverage = "complete" if complete else "limited"
    return SpotifyTrackSearchResult(
        replace(exact, reason=f"{exact.reason}; title-only search had {coverage} coverage over {page_number} page(s)"),
        search_count,
    )


def is_query_specific_spotify_search_error(error: SpotifyApiError) -> bool:
    return "Query exceeds maximum length of 250 characters" in str(error)


def confirm_joined_album_track(
    decision: TrackMatchDecision, spotify_client: SpotifyTrackSearchClient, access_token: str,
) -> TrackMatchDecision:
    candidate = decision.candidate
    if candidate is None:
        raise ValueError("A joined-credit album match requires its track observation")
    if candidate.is_playable is True:
        return decision
    if candidate.is_playable is None and isinstance(spotify_client, SpotifyTrackObservationClient):
        try:
            detail = spotify_client.get_track_observation(access_token, candidate.uri.rsplit(":", 1)[-1])
        except SpotifyTrackNotFoundError:
            detail = None
        if (detail is not None and detail.is_playable is True and detail.has_complete_recording_metadata
                and detail.uri == candidate.uri and detail.recording_metadata() == candidate.recording_metadata()):
            return replace(decision, candidate=detail, review_candidates=(detail,))
    return replace(decision, status=AMBIGUOUS, spotify_uri="", candidate=None, review_candidates=(candidate,),
                   reason="The joined-credit album position was identified, but Spotify did not confirm a playable matching track.")


@dataclass
class ReleaseAlbumPass:
    """Album decisions and position evidence shared by source rows in one pass."""

    attempted: set[str] = field(default_factory=set)
    decisions: dict[tuple[str, ...], TrackMatchDecision] = field(default_factory=dict)
    aligned: dict[tuple[str, ...], list[SpotifyTrackCandidate]] = field(default_factory=dict)
    spellings: dict[tuple[str, ...], list[SpotifyTrackCandidate]] = field(default_factory=dict)
    proofs: dict[str, SpotifyReleaseProof] = field(default_factory=dict)
    diagnostics: dict[str, str] = field(default_factory=dict)

    def check(
        self, rows: tuple[PlaylistTrack, ...], client: SpotifyAlbumLookupClient, access_token: str,
        search_limit: int, pressing: ReleaseTracklistLookup | None, match_cache: dict[str, dict[str, object]],
        match_cache_path: Path, refresh: bool, timestamp: str, observations: SourceRecordingObservations,
        protected: set[tuple[str, ...]], completed: set[SpotifyAlbumAttemptKey] | None,
        invocation: SpotifyPublishInvocation | None, on_search: Callable[[], None],
    ) -> tuple[bool, bool]:
        release_id = rows[0].release_id
        self.attempted.add(release_id)
        hints = () if refresh else cached_review_candidates_for_release(rows, match_cache, observations)
        album_ids = album_recovery_candidate_ids(rows, hints)
        if not refresh:
            if not album_ids and not release_has_uncached_track(rows, match_cache):
                return False, False
            if release_has_current_album_recovery_attempt(rows, match_cache, album_ids) and not any(
                release_match_needs_live_proof(record)
                for row in rows if (record := track_match_cache_entry(row, match_cache)[1])
            ):
                return False, False

        key = SpotifyAlbumAttemptKey(rows, hints, search_limit, MATCHER_VERSION, pressing)
        proof = invocation.release_proofs.get(key) if invocation is not None else None
        if proof is None and completed is not None and key in completed:
            if invocation is not None:
                for row, candidate in invocation.completed_aligned_album_positions.get(key, ()):
                    self.aligned.setdefault(source_track_binding(row), []).append(candidate)
            return False, False
        started_proof = False
        if proof is not None:
            result = proof.album
        else:
            result = resolve_release_with_album(rows, client, access_token, search_limit, hints, pressing, on_search=on_search)
            if result.strict_spelling_positions or any(
                item.match_strategy == ALBUM_JOINED_CREDIT_MATCH_STRATEGY for item in result.decisions
            ):
                proof = SpotifyReleaseProof(result, hints)
                started_proof = True
                if invocation is not None:
                    invocation.release_proofs[key] = proof
        if proof is not None:
            self.proofs[release_id] = proof
        new_attempt = completed is not None and key not in completed
        if completed is not None:
            completed.add(key)
            if invocation is not None:
                invocation.completed_aligned_album_positions[key] = result.aligned_album_positions
        for row, candidate in result.aligned_album_positions:
            self.aligned.setdefault(source_track_binding(row), []).append(candidate)
        for row, candidate in result.strict_spelling_positions:
            self.spellings.setdefault(source_track_binding(row), []).append(candidate)
        if result.diagnostic:
            self.diagnostics[release_id] = result.diagnostic
        if result.used_fallback_track_candidates and len(result.decisions) < len(rows):
            record_album_recovery_attempt_for_release(rows, match_cache, album_ids)
        for decision in result.decisions:
            _, record = track_match_cache_entry(decision.track, match_cache)
            binding = source_track_binding(decision.track)
            if binding in protected or (not refresh and cache_record_has_recording_conflict(record)):
                continue
            self.decisions[binding] = decision
            if decision.match_strategy != ALBUM_JOINED_CREDIT_MATCH_STRATEGY:
                cache_track_match(match_cache, decision, matched_at=timestamp, refresh_match_cache=refresh)
        save_spotify_track_match_cache(match_cache_path, match_cache)
        return started_proof, new_attempt


def publish_spotify_playlists(
    playlist_output_directory: Path,
    report_path: Path,
    spotify_client: SpotifyPlaylistPlanningClient,
    access_token: str,
    search_limit: int = 10,
    progress: ProgressReporter | None = None,
    playlist_selectors: Sequence[str] | None = None,
    playlist_master_paths: Sequence[Path] | None = None,
    playlist_names_by_master_path: Mapping[Path, str] | None = None,
    debug_log: DebugLog | None = None,
    match_cache_path: Path = DEFAULT_MATCH_CACHE_PATH,
    publish_state_cache_path: Path | None = None,
    publisher_config: PublisherConfig | None = None,
    apply: bool = True,
    publisher_sync_mode: str = APPEND_SYNC_MODE,
    info_log: InfoLog | None = None,
    refresh_match_cache: bool = False,
    max_new_searches_per_run: int = DEFAULT_MAX_NEW_SEARCHES_PER_RUN,
    request_control: SpotifyRequestControl | None = None,
    spotify_session: SpotifySession | None = None,
    invocation: SpotifyPublishInvocation | None = None,
    completed_album_attempts: set[SpotifyAlbumAttemptKey] | None = None,
    discogs_tracklists: Mapping[str, ReleaseTracklistLookup] | None = None,
    *,
    allow_partial: bool = False,
) -> SpotifyPublishSummary:
    if publisher_sync_mode not in PUBLISHER_SYNC_MODES:
        raise ValueError(f"publisher_sync_mode must be one of: {', '.join(PUBLISHER_SYNC_MODES)}")
    if allow_partial and publisher_sync_mode != REPLACE_SYNC_MODE:
        raise ValueError("partial publishing requires replace mode")
    if max_new_searches_per_run < 0:
        raise ValueError("max_new_searches_per_run must be non-negative")
    if playlist_selectors is not None and playlist_master_paths is not None:
        raise ValueError("playlist_selectors and playlist_master_paths cannot both be provided")
    # Planning-only clients are valid for dry runs. Write methods are called only when apply is true.
    write_client = cast(SpotifyPlaylistPublishClient, spotify_client)
    config = publisher_config or PublisherConfig(
        default_publisher=DEFAULT_PUBLISHER,
        playlist_prefix=DEFAULT_PLAYLIST_PREFIX,
        playlist_suffix=DEFAULT_PLAYLIST_SUFFIX,
    )
    resolved_publish_state_cache_path = publish_state_cache_path or default_publish_state_cache_path(match_cache_path)
    match_cache: dict[str, dict[str, object]] | None = None
    publish_state: SpotifyPublishState | None = None
    decisions: list[PlaylistPublishDecision] = []
    final_items: list[FinalPlaylistItem] = []
    playlist_contexts: list[PlaylistPublishContext] = []
    timestamp = utc_timestamp()
    total_tracks = 0
    search_count = 0
    searched_row_count = 0
    cache_hit_count = 0
    processed_track_count = 0
    resume_progress_made = False
    def count_search() -> None:
        nonlocal search_count
        search_count += 1
    replace_validation_error: ValueError | None = None
    primary_error: BaseException | None = None
    try:
        try:
            selected_master_paths = tuple(playlist_master_paths) if playlist_master_paths is not None else resolve_playlist_master_paths(
                playlist_output_directory,
                playlist_selectors,
                allow_all_selector=False,
            )
            playlist_name_overrides = normalize_playlist_names_by_master_path(playlist_names_by_master_path)
            match_cache = load_spotify_track_match_cache(match_cache_path)
            publish_state = load_spotify_publish_state(resolved_publish_state_cache_path)
            planned_write_uris_by_playlist: dict[str, tuple[str, ...]] = {}
            partial_inventory: dict[str, tuple[SpotifyPlaylistItem, ...]] = {}
            replacement_rows_by_proof_uri: dict[str, set[int]] = {}
            conflicting_recording_uris: set[str] = set()
            tracks_by_master_path = {
                playlist_master_path: read_playlist_tracks_from_master_paths(
                    (playlist_master_path,),
                    playlist_names_by_master_path=playlist_name_overrides,
                )
                for playlist_master_path in selected_master_paths
            }
            release_tracks_by_id = group_unique_tracks_by_release_id(tracks_by_master_path)
            album_lookup_client = (
                spotify_client
                if isinstance(spotify_client, SpotifyAlbumLookupClient)
                else None
            )
            release_matches = ReleaseAlbumPass()
            preexisting_matched_cache_keys = (
                set()
                if refresh_match_cache
                else existing_matched_cache_keys(release_tracks_by_id, match_cache)
            )
            recording_observations = SourceRecordingObservations()
            total_tracks = sum(len(tracks) for tracks in tracks_by_master_path.values())
            if progress:
                if apply:
                    progress.label = "Reconciling Spotify playlists"
                progress.start(total_tracks)
            if invocation is not None:
                current_user_id = spotify_client.get_current_user_id(access_token=access_token)
                if invocation.current_user_id is not None and current_user_id != invocation.current_user_id:
                    raise SpotifyAuthenticationError("Spotify account changed; restart with the original account")
                invocation.current_user_id = current_user_id
                spotify_playlists = spotify_client.list_current_user_playlists(access_token=access_token)
            else:
                spotify_playlists = spotify_client.list_current_user_playlists(access_token=access_token)
                current_user_id = spotify_client.get_current_user_id(access_token=access_token)
            for playlist_master_path, playlist_tracks in tracks_by_master_path.items():
                playlist_name = playlist_name_for_master_path(playlist_master_path, playlist_name_overrides)
                target_playlist_name = publisher_playlist_name(playlist_name, config)
                context, existing_items, spotify_playlists = resolve_playlist_context(
                    spotify_client=spotify_client,
                    access_token=access_token,
                    spotify_playlists=spotify_playlists,
                    current_user_id=current_user_id,
                    playlist_name=playlist_name,
                    target_playlist_name=target_playlist_name,
                    apply=apply,
                    info_log=None if allow_partial else info_log,
                )
                if allow_partial:
                    partial_inventory[target_playlist_name] = existing_items
                    context = replace(
                        context, info_message=f"Playlist {target_playlist_name} has {len(existing_items)} existing tracks.",
                    )
                context_index = len(playlist_contexts)
                playlist_contexts.append(context)
                planned_write_uris: list[str] = []
                append_candidates: list[PendingAppendTrack] = []
                source_matches = PlaylistSourceMatches(
                    {item.uri for item in existing_items} if publisher_sync_mode == APPEND_SYNC_MODE else set()
                )
                existing_items_by_identity: dict[str, list[SpotifyPlaylistItem]] = {}
                for item in existing_items:
                    identity_key = spotify_playlist_item_identity_key(target_playlist_name, item)
                    existing_items_by_identity.setdefault(identity_key, []).append(item)
                existing_incomplete_spotify_uris = incomplete_spotify_playlist_item_uris(existing_items)
                existing_items_by_uri = playlist_items_by_uri(existing_items)
                source_positions_by_identity, source_tracks_by_identity = source_order_anchors(
                    target_playlist_name,
                    playlist_tracks,
                    match_cache if publisher_sync_mode == APPEND_SYNC_MODE and not refresh_match_cache else {},
                    existing_incomplete_spotify_uris,
                    existing_items_by_uri,
                )
                for source_position, track in enumerate(playlist_tracks, start=1):
                    track_binding = source_track_binding(track)
                    started_release_proof = False
                    cached_match = None
                    if not refresh_match_cache:
                        cached_match = cached_track_match(track, match_cache, seen_at=timestamp)
                    album_decision = reusable_album_decision(
                        track, release_matches.decisions.get(track_binding),
                    )
                    cached_match_is_protected = (
                        cached_match is not None
                        and (
                            cached_match.is_manual
                            or track_binding in preexisting_matched_cache_keys
                            or cached_match.has_recording_conflict
                        )
                    )
                    if (
                        not cached_match_is_protected
                        and album_decision is None
                        and album_lookup_client is not None
                        and bool(track.release_id)
                        and track.release_id not in release_matches.attempted
                        and not new_search_budget_reached(search_count, max_new_searches_per_run)
                    ):
                        release_tracks = release_tracks_by_id.get(track.release_id)
                        if release_tracks and release_is_eligible_for_album_lookup(release_tracks):
                            started_release_proof, completed_attempt = release_matches.check(
                                release_tracks, album_lookup_client, access_token, search_limit,
                                discogs_tracklists.get(track.release_id) if discogs_tracklists else None,
                                match_cache, match_cache_path, refresh_match_cache, timestamp,
                                recording_observations, preexisting_matched_cache_keys,
                                completed_album_attempts, invocation, count_search,
                            )
                            resume_progress_made |= completed_attempt
                            album_decision = reusable_album_decision(track, release_matches.decisions.get(track_binding))
                    aligned_album_positions = release_matches.aligned.get(track_binding, ())
                    strict_spelling_positions = release_matches.spellings.get(track_binding, ())
                    release_proof = release_matches.proofs.get(track.release_id)
                    confirmed = release_proof.confirmed_rows.get(track_binding) if release_proof else None
                    if cached_match is None and not refresh_match_cache and aligned_album_positions:
                        cached_match = cached_track_match(
                            track, match_cache, seen_at=timestamp, aligned_album_positions=aligned_album_positions,
                        )
                    if confirmed is not None and not cached_match_is_protected:
                        album_decision = replace(confirmed, track=track)
                    elif strict_spelling_positions and not cached_match_is_protected and cached_match and cached_match.decision.status != MATCHED:
                        cached_match = None
                    cached_review_query = (
                        build_base_title_version_review_query(cached_match.decision)
                        if cached_match is not None and album_decision is None
                        else None
                    )
                    if (
                        not cached_match_is_protected
                        and album_decision is None
                        and (cached_match is None or cached_review_query is not None)
                        and not (started_release_proof or strict_spelling_positions)
                        and new_search_budget_reached(search_count, max_new_searches_per_run)
                    ):
                        if publisher_sync_mode == APPEND_SYNC_MODE:
                            final_items, playlist_contexts, spotify_playlists = finalize_append_playlist(
                                progress=progress,
                                request_control=request_control,
                                spotify_session=spotify_session,
                                invocation=invocation,
                                spotify_client=write_client,
                                access_token=access_token,
                                context_index=context_index,
                                playlist_contexts=playlist_contexts,
                                existing_items=existing_items,
                                append_candidates=append_candidates,
                                source_positions_by_identity=source_positions_by_identity,
                                source_tracks_by_identity=source_tracks_by_identity,
                                decisions=decisions,
                                final_items=final_items,
                                spotify_playlists=spotify_playlists,
                                current_user_id=current_user_id,
                                publish_state=publish_state,
                                publish_state_cache_path=resolved_publish_state_cache_path,
                                report_path=report_path,
                                match_cache_path=match_cache_path,
                                match_cache=match_cache,
                                apply=apply,
                                cache_hit_count=cache_hit_count,
                                search_count=search_count,
                                searched_row_count=searched_row_count,
                                timestamp=timestamp,
                                run_status=search_budget_run_status(search_count),
                            )
                        save_spotify_track_match_cache(match_cache_path, match_cache)
                        if apply and publisher_sync_mode == APPEND_SYNC_MODE:
                            save_spotify_publish_state(resolved_publish_state_cache_path, publish_state)
                        return write_publish_summary(
                            request_count=request_control.request_count if request_control is not None else None,
                            token_refresh_count=spotify_session.refresh_count if spotify_session is not None else None,
                            invocation=invocation,
                            decisions=tuple(decisions),
                            final_items=tuple(reindex_final_items(final_items)),
                            playlist_contexts=tuple(playlist_contexts),
                            report_path=report_path,
                            apply=apply,
                            publisher_sync_mode=publisher_sync_mode,
                            cache_hit_count=cache_hit_count,
                            search_count=search_count,
                            searched_row_count=searched_row_count,
                            run_status=search_budget_run_status(search_count),
                            stop_reason="search_budget",
                            resume_progress_made=resume_progress_made,
                        )
                    row_error: BaseException | None = None
                    try:
                        processed_track_count += 1
                        if cached_match:
                            if album_decision is not None and not cached_match_is_protected:
                                decision = album_decision
                                match_source = MATCH_SOURCE_ALBUM
                                track_search_count = 0
                            else:
                                decision = cached_match.decision
                                match_source = MATCH_SOURCE_CACHE
                                track_search_count = 0
                        elif album_decision is not None:
                            decision = album_decision
                            match_source = MATCH_SOURCE_ALBUM
                            track_search_count = 0
                        else:
                            searches_before_row = search_count
                            try:
                                search_result = search_spotify_track(
                                    track=track,
                                    spotify_client=spotify_client,
                                    access_token=access_token,
                                    search_limit=search_limit,
                                    fail_on_api_error=invocation is not None,
                                    aligned_album_positions=aligned_album_positions,
                                    strict_spelling_positions=strict_spelling_positions,
                                    on_search=count_search,
                                )
                            finally:
                                track_search_count = search_count - searches_before_row
                                if track_search_count:
                                    searched_row_count += 1
                            decision = search_result.decision
                            match_source = MATCH_SOURCE_SEARCH
                        if decision.match_strategy == ALBUM_JOINED_CREDIT_MATCH_STRATEGY and confirmed is None:
                            decision = confirm_joined_album_track(decision, spotify_client, access_token)
                        if release_proof is not None and confirmed is None and decision.status == MATCHED and (
                            decision.match_strategy == ALBUM_JOINED_CREDIT_MATCH_STRATEGY or decision.spelling_coverage == "scoped_album"
                        ):
                            release_proof.confirmed_rows[track_binding] = decision
                            resume_progress_made |= invocation is not None
                        if match_source == MATCH_SOURCE_SEARCH and (decision.status == UNMATCHED or (
                            decision.status == AMBIGUOUS and decision.match_strategy == CATALOGUE_SPELLING_STRATEGY
                        )):
                            album_lookup_diagnostic = release_matches.diagnostics.get(track.release_id, "")
                            if album_lookup_diagnostic:
                                decision = replace(
                                    decision,
                                    reason=f"{decision.reason}; album lookup: {album_lookup_diagnostic}",
                                )
                        review_query = (
                            build_base_title_version_review_query(decision)
                            if match_source == MATCH_SOURCE_SEARCH
                            else cached_review_query
                        )
                        if review_query is not None:
                            if match_source == MATCH_SOURCE_SEARCH:
                                # A stop during the next request can checkpoint the completed ordinary search.
                                if cache_track_match(
                                    match_cache, decision, matched_at=timestamp, refresh_match_cache=refresh_match_cache,
                                ):
                                    resume_progress_made = True
                            review_error: SpotifyApiError | None = None
                            try:
                                review_candidates = spotify_client.search_tracks(
                                    access_token=access_token,
                                    query=review_query,
                                    limit=search_limit,
                                )
                            except (
                                SpotifyAuthenticationError, SpotifyRateLimitPauseError,
                                SpotifyRateLimitDeferredError, SpotifyRateLimitRetriesExhaustedError,
                            ):
                                raise
                            except SpotifyApiError as error:
                                review_candidates = ()
                                if not is_query_specific_spotify_search_error(error):
                                    review_error = error
                            search_count += 1
                            if not track_search_count:
                                searched_row_count += 1
                            match_source = MATCH_SOURCE_SEARCH
                            if review_error is None:
                                decision = complete_version_title_review(decision, review_query, review_candidates)
                                _, record = track_match_cache_entry(track, match_cache)
                                if record is not None and record_cached_version_title_review(record, decision):
                                    resume_progress_made = True
                            elif invocation is not None:
                                raise review_error
                            else:
                                decision = track_match_error(
                                    track, str(review_error), search_queries=(*decision.search_queries, review_query),
                                )
                        if match_source == MATCH_SOURCE_CACHE:
                            cache_hit_count += 1
                        observed_candidates = recording_candidates_for_match(decision)
                        edition_proof = uses_recording_edition_proof(decision.match_strategy, observed_candidates)
                        recording_conflict = recording_observations.conflict(observed_candidates, edition_proof=edition_proof)
                        publish_decision = build_publish_decision(
                            playlist_name=playlist_name,
                            target_playlist_name=target_playlist_name,
                            decision=decision,
                            match_source=match_source,
                            publisher_sync_mode=publisher_sync_mode,
                            existing_items_by_identity=existing_items_by_identity,
                            existing_incomplete_spotify_uris=existing_incomplete_spotify_uris,
                            existing_items_by_uri=existing_items_by_uri,
                            source_matches=source_matches,
                            recording_conflict=recording_conflict,
                        )
                        if not recording_conflict:
                            recording_observations.remember(observed_candidates, edition_proof=edition_proof)
                        decision_index = len(decisions)
                        decisions.append(publish_decision)
                        identity_key = publish_decision_identity_key(publish_decision)
                        if identity_key:
                            actual_uri = source_matches.remember(
                                identity_key, decision, publish_decision, existing_items_by_identity.get(identity_key, ()),
                            )
                            source_positions_by_identity.setdefault(identity_key, source_position)
                            source_tracks_by_identity.setdefault(identity_key, track)
                            if actual_uri:
                                uri_key = spotify_uri_membership_key(target_playlist_name, actual_uri)
                                uri_position = source_positions_by_identity.get(uri_key)
                                if uri_position is not None and source_position < uri_position:
                                    source_positions_by_identity[uri_key] = source_position
                                    source_tracks_by_identity[uri_key] = track
                        if publish_decision.status in {WOULD_ADD, ADDED, WOULD_INCLUDE, INCLUDED}:
                            if publisher_sync_mode == APPEND_SYNC_MODE:
                                known_to_publisher = spotify_publish_state_has_track(
                                    publish_state,
                                    target_playlist_name,
                                    identity_key,
                                    track=track,
                                    spotify_uri=publish_decision.spotify_uri,
                                    legacy_identity_key=legacy_spotify_track_identity_key(
                                        target_playlist_name,
                                        decision.candidate.artists if decision.candidate else (track.artist_name,),
                                        decision.candidate.album_name if decision.candidate else track.album_name,
                                        decision.candidate.name if decision.candidate else track.track_name,
                                    ),
                                )
                                publish_decision = replace(
                                    publish_decision,
                                    reason=publish_reason_with_match_details(
                                        append_publish_reason(known_to_publisher, publish_decision.manual_uri_only),
                                        decision,
                                    ),
                                )
                                decisions[decision_index] = publish_decision
                                append_candidates.append(
                                    PendingAppendTrack(
                                        decision_index=decision_index,
                                        identity_key=identity_key,
                                        spotify_uri=publish_decision.spotify_uri,
                                        source_position=source_position,
                                        known_to_publisher=known_to_publisher,
                                        final_item=final_playlist_item_from_decision(source_position, publish_decision),
                                    )
                                )
                            elif not allow_partial:
                                planned_write_uris.append(publish_decision.spotify_uri)
                                final_items.append(final_playlist_item_from_decision(len(final_items) + 1, publish_decision))
                        if review_query is None and match_source in {MATCH_SOURCE_ALBUM, MATCH_SOURCE_SEARCH}:
                            cache_track_match(
                                match_cache, decision, matched_at=timestamp, refresh_match_cache=refresh_match_cache,
                            )
                            if cached_match is None and cached_track_match(
                                track, match_cache, aligned_album_positions=aligned_album_positions,
                            ) is not None:
                                resume_progress_made = True
                            if release_proof is not None and invocation is not None:
                                # Our own cache writes can replace old hints. Only alias the resulting observed state.
                                rows = release_tracks_by_id[track.release_id]
                                current_hints = cached_review_candidates_for_release(rows, match_cache, recording_observations)
                                lookup = discogs_tracklists.get(track.release_id) if discogs_tracklists else None
                                current_key = SpotifyAlbumAttemptKey(rows, current_hints, search_limit, MATCHER_VERSION, lookup)
                                if release_proof.recognizes_hints(current_hints):
                                    invocation.release_proofs[current_key] = release_proof
                        current_conflict = recording_conflict
                        if allow_partial and publish_decision.status == AMBIGUOUS and decision.status == MATCHED:
                            current_conflict = publish_decision.reason
                        if current_conflict:
                            _, record = track_match_cache_entry(track, match_cache)
                            if record is not None:
                                record_cached_recording_conflict(record, current_conflict)
                        if allow_partial and publish_decision.status == WOULD_INCLUDE:
                            proof_uris = {publish_decision.spotify_uri, *(candidate.uri for candidate in observed_candidates)}
                            if conflicting_recording_uris.isdisjoint(proof_uris):
                                for uri in proof_uris:
                                    replacement_rows_by_proof_uri.setdefault(uri, set()).add(decision_index)
                            else:
                                decisions[decision_index] = hold_conflicting_replacement(publish_decision, match_cache)
                        elif allow_partial and publish_decision.status == AMBIGUOUS:
                            conflicted_uris: set[str] = set()
                            if current_conflict:
                                conflicted_uris = {decision.spotify_uri, *(candidate.uri for candidate in observed_candidates)}
                            elif cached_match is not None and cached_match.has_recording_conflict:
                                conflicted_uris = {candidate.uri for candidate in decision.review_candidates}
                            conflicting_recording_uris.update(conflicted_uris)
                            # A later conflict can invalidate a match already planned in another target.
                            for uri in conflicted_uris:
                                for earlier_index in replacement_rows_by_proof_uri.pop(uri, ()):
                                    earlier = decisions[earlier_index]
                                    if earlier.status == WOULD_INCLUDE:
                                        decisions[earlier_index] = hold_conflicting_replacement(earlier, match_cache)
                        if len(decisions) % 25 == 0:
                            save_spotify_track_match_cache(match_cache_path, match_cache)
                        if publisher_sync_mode == APPEND_SYNC_MODE and apply and len(append_candidates) >= 100:
                            final_items, playlist_contexts, spotify_playlists = finalize_append_playlist(
                                progress=progress,
                                request_control=request_control,
                                spotify_session=spotify_session,
                                invocation=invocation,
                                spotify_client=write_client,
                                access_token=access_token,
                                context_index=context_index,
                                playlist_contexts=playlist_contexts,
                                existing_items=existing_items,
                                append_candidates=append_candidates,
                                source_positions_by_identity=source_positions_by_identity,
                                source_tracks_by_identity=source_tracks_by_identity,
                                decisions=decisions,
                                final_items=final_items,
                                spotify_playlists=spotify_playlists,
                                current_user_id=current_user_id,
                                publish_state=publish_state,
                                publish_state_cache_path=resolved_publish_state_cache_path,
                                report_path=report_path,
                                match_cache_path=match_cache_path,
                                match_cache=match_cache,
                                apply=apply,
                                cache_hit_count=cache_hit_count,
                                search_count=search_count,
                                searched_row_count=searched_row_count,
                                timestamp=timestamp,
                            )
                            context = playlist_contexts[context_index]
                            existing_items = spotify_playlist_items_from_final_items(
                                playlist_final_items(final_items, target_playlist_name)
                            )
                            existing_items_by_uri = playlist_items_by_uri(existing_items)
                            append_candidates = []
                        if debug_log:
                            debug_log(f"publish_track_done index={processed_track_count} status={publish_decision.status} source={match_source}")
                        continue_release = (release_proof is not None and source_position < len(playlist_tracks)
                                            and playlist_tracks[source_position].release_id == track.release_id)
                        if not continue_release and should_stop_for_new_search_budget(
                            search_count=search_count,
                            max_new_searches_per_run=max_new_searches_per_run,
                            processed_track_count=processed_track_count,
                            total_tracks=total_tracks,
                        ):
                            if publisher_sync_mode == APPEND_SYNC_MODE:
                                final_items, playlist_contexts, spotify_playlists = finalize_append_playlist(
                                    progress=progress,
                                    request_control=request_control,
                                    spotify_session=spotify_session,
                                    invocation=invocation,
                                    spotify_client=write_client,
                                    access_token=access_token,
                                    context_index=context_index,
                                    playlist_contexts=playlist_contexts,
                                    existing_items=existing_items,
                                    append_candidates=append_candidates,
                                    source_positions_by_identity=source_positions_by_identity,
                                    source_tracks_by_identity=source_tracks_by_identity,
                                    decisions=decisions,
                                    final_items=final_items,
                                    spotify_playlists=spotify_playlists,
                                    current_user_id=current_user_id,
                                    publish_state=publish_state,
                                    publish_state_cache_path=resolved_publish_state_cache_path,
                                    report_path=report_path,
                                    match_cache_path=match_cache_path,
                                    match_cache=match_cache,
                                    apply=apply,
                                    cache_hit_count=cache_hit_count,
                                    search_count=search_count,
                                    searched_row_count=searched_row_count,
                                    timestamp=timestamp,
                                    run_status=search_budget_run_status(search_count),
                                )
                            save_spotify_track_match_cache(match_cache_path, match_cache)
                            if apply and publisher_sync_mode == APPEND_SYNC_MODE:
                                save_spotify_publish_state(resolved_publish_state_cache_path, publish_state)
                            return write_publish_summary(
                                request_count=request_control.request_count if request_control is not None else None,
                                token_refresh_count=spotify_session.refresh_count if spotify_session is not None else None,
                                invocation=invocation,
                                decisions=tuple(decisions),
                                final_items=tuple(reindex_final_items(final_items)),
                                playlist_contexts=tuple(playlist_contexts),
                                report_path=report_path,
                                apply=apply,
                                publisher_sync_mode=publisher_sync_mode,
                                cache_hit_count=cache_hit_count,
                                search_count=search_count,
                                searched_row_count=searched_row_count,
                                run_status=search_budget_run_status(search_count),
                                stop_reason="search_budget",
                                resume_progress_made=resume_progress_made,
                            )
                    except (Exception, KeyboardInterrupt) as error:
                        row_error = error
                        raise
                    finally:
                        if progress:
                            try:
                                progress.update(processed_track_count)
                            except (Exception, KeyboardInterrupt) as cleanup_error:
                                if row_error is None:
                                    raise
                                if isinstance(cleanup_error, KeyboardInterrupt) and isinstance(row_error, SpotifyRateLimitPauseError):
                                    raise cleanup_error from row_error
                                row_error.args = (f"{row_error}; progress display update failed",)

                if publisher_sync_mode == APPEND_SYNC_MODE:
                    final_items, playlist_contexts, spotify_playlists = finalize_append_playlist(
                        progress=progress,
                        request_control=request_control,
                        spotify_session=spotify_session,
                        invocation=invocation,
                        spotify_client=write_client,
                        access_token=access_token,
                        context_index=context_index,
                        playlist_contexts=playlist_contexts,
                        existing_items=existing_items,
                        append_candidates=append_candidates,
                        source_positions_by_identity=source_positions_by_identity,
                        source_tracks_by_identity=source_tracks_by_identity,
                        decisions=decisions,
                        final_items=final_items,
                        spotify_playlists=spotify_playlists,
                        current_user_id=current_user_id,
                        publish_state=publish_state,
                        publish_state_cache_path=resolved_publish_state_cache_path,
                        report_path=report_path,
                        match_cache_path=match_cache_path,
                        match_cache=match_cache,
                        apply=apply,
                        cache_hit_count=cache_hit_count,
                        search_count=search_count,
                        searched_row_count=searched_row_count,
                        timestamp=timestamp,
                    )
                elif not allow_partial:
                    planned_write_uris_by_playlist[target_playlist_name] = tuple(planned_write_uris)

            save_spotify_track_match_cache(match_cache_path, match_cache)
            if apply and publisher_sync_mode == APPEND_SYNC_MODE:
                save_spotify_publish_state(resolved_publish_state_cache_path, publish_state)
            if publisher_sync_mode == REPLACE_SYNC_MODE and (apply or allow_partial):
                try:
                    validate_replace_apply_decisions(decisions, allow_partial=allow_partial)
                except ValueError as error:
                    replace_validation_error = error
            run_status = "complete"
            if replace_validation_error:
                run_status = str(replace_validation_error)
            elif allow_partial:
                planned_write_uris_by_playlist, final_items = plan_partial_replacements(
                    playlist_contexts, decisions, partial_inventory, info_log,
                )
                if any(decision.status in {AMBIGUOUS, UNMATCHED} for decision in decisions):
                    run_status = "partial - unmatched or ambiguous source rows omitted"
            summary = write_publish_summary(
                request_count=request_control.request_count if request_control is not None else None,
                token_refresh_count=spotify_session.refresh_count if spotify_session is not None else None,
                invocation=invocation,
                decisions=tuple(decisions),
                final_items=tuple(reindex_final_items(final_items)),
                playlist_contexts=tuple(playlist_contexts),
                report_path=report_path,
                apply=apply,
                publisher_sync_mode=publisher_sync_mode,
                cache_hit_count=cache_hit_count,
                search_count=search_count,
                searched_row_count=searched_row_count,
                run_status=run_status,
                run_state="complete" if invocation is None and not (apply and publisher_sync_mode == REPLACE_SYNC_MODE) else "processing",
                resume_progress_made=resume_progress_made,
            )
            if replace_validation_error is not None:
                raise replace_validation_error
            if apply and publisher_sync_mode == REPLACE_SYNC_MODE:
                applied_decisions, applied_final_items, applied_playlist_contexts, spotify_playlists = apply_planned_playlist_writes(
                    progress=progress,
                    request_control=request_control,
                    spotify_session=spotify_session,
                    invocation=invocation,
                    spotify_client=write_client,
                    access_token=access_token,
                    decisions=decisions,
                    final_items=final_items,
                    playlist_contexts=playlist_contexts,
                    planned_write_uris_by_playlist=planned_write_uris_by_playlist,
                    spotify_playlists=spotify_playlists,
                    report_path=report_path,
                    cache_path=match_cache_path,
                    match_cache=match_cache,
                    current_user_id=current_user_id,
                    cache_hit_count=cache_hit_count,
                    search_count=search_count,
                    searched_row_count=searched_row_count,
                    run_status=run_status,
                )
                summary = write_publish_summary(
                    request_count=request_control.request_count if request_control is not None else None,
                    token_refresh_count=spotify_session.refresh_count if spotify_session is not None else None,
                    invocation=invocation,
                    decisions=applied_decisions,
                    final_items=reindex_final_items(applied_final_items),
                    playlist_contexts=applied_playlist_contexts,
                    report_path=report_path,
                    apply=apply,
                    publisher_sync_mode=publisher_sync_mode,
                    cache_hit_count=cache_hit_count,
                    search_count=search_count,
                    searched_row_count=searched_row_count,
                    run_status=run_status,
                    run_state="complete",
                )
            return summary
        except (Exception, KeyboardInterrupt) as error:
            primary_error = error
            raise
        finally:
            if progress:
                try:
                    progress.finish()
                except (Exception, KeyboardInterrupt) as cleanup_error:
                    if primary_error is None:
                        raise
                    if isinstance(cleanup_error, KeyboardInterrupt) and isinstance(primary_error, SpotifyRateLimitPauseError):
                        raise cleanup_error from primary_error
                    primary_error.args = (f"{primary_error}; progress display cleanup failed",)
    except (Exception, KeyboardInterrupt) as error:
        checkpoint_failures: list[str] = []
        if match_cache is not None:
            try:
                save_spotify_track_match_cache(match_cache_path, match_cache)
            except (Exception, KeyboardInterrupt):
                checkpoint_failures.append("match cache checkpoint failed")
        if publish_state is not None and apply and publisher_sync_mode == APPEND_SYNC_MODE:
            try:
                save_spotify_publish_state(resolved_publish_state_cache_path, publish_state)
            except (Exception, KeyboardInterrupt):
                checkpoint_failures.append("publish state checkpoint failed")
        if isinstance(error, KeyboardInterrupt):
            run_status = f"interrupted - stopped after {len(decisions)} of {total_tracks} tracks"
            if isinstance(error.__cause__, SpotifyRateLimitPauseError) and request_control is not None:
                description = request_control.pause_description(error.__cause__.info)
                run_status += "; " + description
                try:
                    print("Interrupted: " + description, file=sys.stderr)
                except (Exception, KeyboardInterrupt):
                    pass  # A broken diagnostic stream must not replace Ctrl-C.
        elif isinstance(error, SpotifyRateLimitPauseError):
            run_status = "waiting - " + (request_control.pause_description(error.info) if request_control else str(error))
        elif isinstance(error, SpotifyAuthenticationError):
            run_status = f"needs action - Spotify authentication stopped the run after {len(decisions)} of {total_tracks} tracks"
        elif isinstance(error, (SpotifyRateLimitDeferredError, SpotifyRateLimitRetriesExhaustedError)):
            run_status = f"aborted - Spotify rate limit stopped the run after {len(decisions)} of {total_tracks} tracks"
            if any(decision.status == ADDED for decision in decisions):
                run_status += "; append checkpoints completed before the rate limit stop were written"
            elif not any("publishing failed" in context.info_message for context in playlist_contexts):
                run_status += "; no playlist writes were attempted"
        elif error is replace_validation_error:
            run_status = str(error)
        elif isinstance(error, SpotifyAlbumLookupError):
            run_status = f"aborted - Spotify API error after {len(decisions)} of {total_tracks} tracks"
        elif failed_contexts := [context for context in playlist_contexts if "publishing failed" in context.info_message]:
            run_status = f"failed - publishing stopped while writing {failed_contexts[-1].target_playlist_name}"
        else:
            cause = "Spotify API error" if isinstance(error, SpotifyApiError) else "publisher error"
            run_status = f"failed - {cause} after {len(decisions)} of {total_tracks} tracks"
        run_status += "; confirmed writes are recorded below; pending writes were not sent"
        if checkpoint_failures:
            run_status += "; " + "; ".join(checkpoint_failures)
        try:
            write_publish_summary(
                request_count=request_control.request_count if request_control is not None else None,
                token_refresh_count=spotify_session.refresh_count if spotify_session is not None else None,
                invocation=invocation,
                decisions=tuple(decisions),
                final_items=tuple(reindex_final_items(final_items)),
                playlist_contexts=tuple(playlist_contexts),
                report_path=report_path,
                apply=apply,
                publisher_sync_mode=publisher_sync_mode,
                cache_hit_count=cache_hit_count,
                search_count=search_count,
                searched_row_count=searched_row_count,
                run_status=run_status,
                resume_progress_made=resume_progress_made,
                run_state=("interrupted" if isinstance(error, KeyboardInterrupt) else
                           "failed" if checkpoint_failures else
                           "needs_action" if isinstance(error, SpotifyAuthenticationError) else
                           "waiting" if isinstance(error, SpotifyRateLimitPauseError) else "failed"),
            )
        except (Exception, KeyboardInterrupt):
            checkpoint_failures.append("publish report write failed")
        if checkpoint_failures:
            if isinstance(error, SpotifyRateLimitPauseError):
                error.checkpoint_failed = True
            error.args = (f"{error}; {'; '.join(checkpoint_failures)}",)
            # Structured OSError messages can ignore args; report secondary failures independently.
            try:
                print("Spotify publish persistence incomplete: " + "; ".join(checkpoint_failures), file=sys.stderr)
            except (Exception, KeyboardInterrupt):
                pass  # A broken diagnostic stream must not replace the primary stop.
        raise


def has_new_search_budget(max_new_searches_per_run: int) -> bool:
    return max_new_searches_per_run != UNLIMITED_NEW_SEARCHES_PER_RUN


def group_unique_tracks_by_release_id(
    tracks_by_master_path: Mapping[Path, Sequence[PlaylistTrack]],
) -> dict[str, tuple[PlaylistTrack, ...]]:
    grouped_tracks: dict[str, list[PlaylistTrack]] = {}
    seen_track_keys_by_release_id: dict[str, set[tuple[str, ...]]] = {}
    for playlist_tracks in tracks_by_master_path.values():
        for track in playlist_tracks:
            release_id = track.release_id.strip()
            if not release_id:
                continue
            track_key = source_track_binding(track)
            seen_track_keys = seen_track_keys_by_release_id.setdefault(release_id, set())
            if track_key in seen_track_keys:
                continue
            seen_track_keys.add(track_key)
            grouped_tracks.setdefault(release_id, []).append(track)
    return {
        release_id: order_release_tracks(tracks)
        for release_id, tracks in grouped_tracks.items()
    }


def reusable_album_decision(track: PlaylistTrack, decision: TrackMatchDecision | None) -> TrackMatchDecision | None:
    if decision is None or source_track_binding(track) != source_track_binding(decision.track):
        return None
    return replace(decision, track=track)


def cached_review_candidates_for_release(
    release_tracks: Sequence[PlaylistTrack],
    match_cache: dict[str, dict[str, object]],
    recording_observations: SourceRecordingObservations,
) -> tuple[SpotifyTrackCandidate, ...]:
    candidates_by_album_observation: dict[tuple[str, str, str], SpotifyTrackCandidate] = {}
    for track in release_tracks:
        _, record = track_match_cache_entry(track, match_cache)
        if record is None:
            continue
        candidates = album_lookup_candidates_from_cache_record(track, record)
        if clean_cell(record.get("match_status")) == MATCHED:
            conflict = recording_observations.conflict(
                candidates, edition_proof=uses_recording_edition_proof(clean_cell(record.get("match_strategy")), candidates),
            )
            if conflict:
                record_cached_recording_conflict(record, conflict)
                continue
        for candidate in candidates:
            observation = (candidate.uri, candidate.album_id, candidate.album_name)
            candidates_by_album_observation.setdefault(observation, candidate)
    return tuple(candidates_by_album_observation.values())


def album_recovery_candidate_ids(
    release_tracks: Sequence[PlaylistTrack],
    cached_candidates: Sequence[SpotifyTrackCandidate],
) -> tuple[str, ...]:
    return canonical_album_recovery_candidate_ids(
        tuple(
            candidate.album_id
            for candidate in album_candidates_from_track_candidates(
                source_tracks=release_tracks,
                track_candidates=cached_candidates,
            )
        )
    )


def release_has_current_album_recovery_attempt(
    release_tracks: Sequence[PlaylistTrack],
    match_cache: Mapping[str, Mapping[str, object]],
    album_ids: Sequence[str],
) -> bool:
    if not album_ids:
        return False
    return any(
        cache_record_has_current_album_recovery_attempt(track, record, album_ids)
        for track in release_tracks
        if (record := track_match_cache_entry(track, match_cache)[1]) is not None
    )


def record_album_recovery_attempt_for_release(
    release_tracks: Sequence[PlaylistTrack],
    match_cache: dict[str, dict[str, object]],
    album_ids: Sequence[str],
) -> None:
    for track in release_tracks:
        _, record = track_match_cache_entry(track, match_cache)
        if record is not None:
            record_album_recovery_attempt(track, record, album_ids)


def order_release_tracks(tracks: Sequence[PlaylistTrack]) -> tuple[PlaylistTrack, ...]:
    numbered_tracks: list[tuple[int, PlaylistTrack]] = []
    for track in tracks:
        try:
            track_number = int(track.track_number.strip())
        except ValueError:
            return tuple(tracks)
        numbered_tracks.append((track_number, track))
    if len({track_number for track_number, _ in numbered_tracks}) != len(numbered_tracks):
        return tuple(tracks)
    return tuple(track for _, track in sorted(numbered_tracks, key=lambda item: item[0]))


def existing_matched_cache_keys(
    release_tracks_by_id: Mapping[str, Sequence[PlaylistTrack]],
    match_cache: Mapping[str, Mapping[str, object]],
) -> set[tuple[str, ...]]:
    matched_keys: set[tuple[str, ...]] = set()
    for release_tracks in release_tracks_by_id.values():
        for track in release_tracks:
            cached_match = cached_track_match(track, match_cache)
            if cached_match and cached_match.decision.status == MATCHED:
                matched_keys.add(source_track_binding(track))
    return matched_keys


def release_has_uncached_track(
    release_tracks: Sequence[PlaylistTrack],
    match_cache: Mapping[str, Mapping[str, object]],
) -> bool:
    return any(
        cached_track_match(track, match_cache) is None
        for track in release_tracks
    )


def new_search_budget_reached(search_count: int, max_new_searches_per_run: int) -> bool:
    return has_new_search_budget(max_new_searches_per_run) and search_count >= max_new_searches_per_run


def should_stop_for_new_search_budget(
    search_count: int,
    max_new_searches_per_run: int,
    processed_track_count: int,
    total_tracks: int,
) -> bool:
    return new_search_budget_reached(search_count, max_new_searches_per_run) and processed_track_count < total_tracks


def search_budget_run_status(search_count: int) -> str:
    return f"partial - new Spotify search budget reached after {search_count} searches"


def append_checkpoint_run_status(search_count: int) -> str:
    return f"checkpoint - append progress saved after {search_count} searches; run still in progress"


def finalize_append_playlist(
    spotify_client: SpotifyPlaylistPublishClient,
    access_token: str,
    context_index: int,
    playlist_contexts: list[PlaylistPublishContext],
    existing_items: Sequence[SpotifyPlaylistItem],
    append_candidates: Sequence[PendingAppendTrack],
    source_positions_by_identity: Mapping[str, int],
    source_tracks_by_identity: Mapping[str, PlaylistTrack],
    spotify_playlists: Sequence[SpotifyPlaylist],
    current_user_id: str,
    decisions: list[PlaylistPublishDecision],
    final_items: list[FinalPlaylistItem],
    report_path: Path,
    match_cache_path: Path,
    match_cache: Mapping[str, Mapping[str, object]],
    publish_state: SpotifyPublishState,
    publish_state_cache_path: Path,
    apply: bool,
    cache_hit_count: int,
    search_count: int,
    searched_row_count: int = 0,
    timestamp: str = "",
    run_status: str | None = None,
    request_control: SpotifyRequestControl | None = None,
    spotify_session: SpotifySession | None = None,
    invocation: SpotifyPublishInvocation | None = None,
    progress: ProgressReporter | None = None,
) -> tuple[list[FinalPlaylistItem], list[PlaylistPublishContext], tuple[SpotifyPlaylist, ...]]:
    context = playlist_contexts[context_index]
    observe_existing_publish_state_tracks(
        publish_state=publish_state,
        target_playlist_name=context.target_playlist_name,
        existing_items=existing_items,
        source_positions_by_identity=source_positions_by_identity,
        source_tracks_by_identity=source_tracks_by_identity,
        timestamp=timestamp,
    )
    plan = build_append_playlist_plan(
        target_playlist_name=context.target_playlist_name,
        existing_items=existing_items,
        append_candidates=append_candidates,
        source_positions_by_identity=source_positions_by_identity,
        previous_final_items=playlist_final_items(final_items, context.target_playlist_name),
    )
    replace_final_items_for_playlist(final_items, context.target_playlist_name, plan.final_items)
    if not apply:
        return final_items, playlist_contexts, tuple(spotify_playlists)
    if not plan.write_operations:
        save_spotify_publish_state(publish_state_cache_path, publish_state)
        return final_items, playlist_contexts, tuple(spotify_playlists)
    if progress:
        progress.label = "Updating Spotify playlists"
        progress.update(len(decisions))
    applied_context = context
    operation = "playlist creation" if not context.playlist_id else "playlist append"
    try:
        applied_context = ensure_spotify_playlist_for_writes(
            spotify_client=spotify_client,
            access_token=access_token,
            context=context,
            has_writes=bool(plan.write_operations),
        )
        playlist_contexts[context_index] = applied_context
        operation = "playlist append"
        apply_append_write_operations(
            spotify_client=spotify_client,
            access_token=access_token,
            context=applied_context,
            operations=plan.write_operations,
            decisions=decisions,
            final_items=final_items,
            publish_state=publish_state,
            timestamp=timestamp,
        )
    except (Exception, KeyboardInterrupt):
        playlist_contexts[context_index] = replace(
            applied_context,
            info_message=(
                f"{applied_context.info_message}; publishing failed: {operation} stopped; "
                "the last request's remote outcome may be uncertain; reread the playlist before restarting"
            ),
        )
        raise
    updated_playlists = update_spotify_playlist_inventory(spotify_playlists, applied_context, current_user_id)
    save_spotify_track_match_cache(match_cache_path, match_cache)
    save_spotify_publish_state(publish_state_cache_path, publish_state)
    write_publish_summary(
        request_count=request_control.request_count if request_control is not None else None,
        token_refresh_count=spotify_session.refresh_count if spotify_session is not None else None,
        invocation=invocation,
        decisions=tuple(decisions),
        final_items=tuple(reindex_final_items(final_items)),
        playlist_contexts=tuple(playlist_contexts),
        report_path=report_path,
        apply=True,
        publisher_sync_mode=APPEND_SYNC_MODE,
        cache_hit_count=cache_hit_count,
        search_count=search_count,
        searched_row_count=searched_row_count,
        run_status=run_status or append_checkpoint_run_status(search_count),
    )
    if progress:
        progress.label = "Reconciling Spotify playlists"
        progress.update(len(decisions))
    return final_items, playlist_contexts, tuple(updated_playlists)


def build_append_playlist_plan(
    target_playlist_name: str,
    existing_items: Sequence[SpotifyPlaylistItem],
    append_candidates: Sequence[PendingAppendTrack],
    source_positions_by_identity: Mapping[str, int],
    previous_final_items: Sequence[FinalPlaylistItem] = (),
) -> AppendPlaylistPlan:
    previous_final_items_by_identity = {
        final_playlist_item_identity_key(item): item
        for item in previous_final_items
    }
    planned_items = [
        append_plan_item_from_existing(
            target_playlist_name,
            item,
            source_positions_by_identity,
            previous_final_items_by_identity,
        )
        for item in existing_items
    ]
    operations_by_identity: dict[str, AppendWriteOperation] = {}
    for candidate in sorted(append_candidates, key=lambda item: item.source_position):
        final_item = replace(candidate.final_item, status=WOULD_ADD)
        if candidate.known_to_publisher:
            insert_index = append_restore_insert_index(planned_items, candidate.source_position)
            planned_items.insert(
                insert_index,
                AppendPlanItem(
                    source_position=candidate.source_position,
                    final_item=final_item,
                    pending_candidate=candidate,
                ),
            )
        else:
            planned_items.append(
                AppendPlanItem(
                    source_position=None,
                    final_item=final_item,
                    pending_candidate=candidate,
                ),
            )
    final_items = tuple(item.final_item for item in planned_items)
    for index, item in enumerate(planned_items):
        candidate = item.pending_candidate
        if not candidate:
            continue
        operations_by_identity[candidate.identity_key] = AppendWriteOperation(
            decision_index=candidate.decision_index,
            identity_key=candidate.identity_key,
            spotify_uri=candidate.spotify_uri,
            source_position=candidate.source_position,
            position=index if candidate.known_to_publisher else None,
            known_to_publisher=candidate.known_to_publisher,
            final_item=item.final_item,
        )
    return AppendPlaylistPlan(
        final_items=final_items,
        write_operations=tuple(operations_by_identity.values()),
    )


@dataclass(frozen=True)
class AppendPlanItem:
    source_position: int | None
    final_item: FinalPlaylistItem
    pending_candidate: PendingAppendTrack | None = None


def append_plan_item_from_existing(
    target_playlist_name: str,
    item: SpotifyPlaylistItem,
    source_positions_by_identity: Mapping[str, int],
    previous_final_items_by_identity: Mapping[str, FinalPlaylistItem],
) -> AppendPlanItem:
    identity_keys = spotify_playlist_item_membership_keys(target_playlist_name, item)
    previous_final_item = next((
        previous
        for key in identity_keys
        if (previous := previous_final_items_by_identity.get(key)) is not None and previous.spotify_uri == item.uri
    ), None)
    return AppendPlanItem(
        source_position=next(
            (source_positions_by_identity[key] for key in identity_keys if key in source_positions_by_identity),
            None,
        ),
        final_item=previous_final_item or final_playlist_item_from_existing(target_playlist_name, item),
    )


def append_restore_insert_index(planned_items: Sequence[AppendPlanItem], source_position: int) -> int:
    for index, item in enumerate(planned_items):
        if item.source_position is not None and item.source_position > source_position:
            return index
    return len(planned_items)


def ensure_spotify_playlist_for_writes(
    spotify_client: SpotifyPlaylistPublishClient,
    access_token: str,
    context: PlaylistPublishContext,
    has_writes: bool,
) -> PlaylistPublishContext:
    if context.playlist_id or not has_writes:
        return context
    playlist = spotify_client.create_playlist(
        access_token=access_token,
        name=context.target_playlist_name,
        public=False,
        description=PLAYLIST_DESCRIPTION,
    )
    return replace(context, playlist_id=playlist.playlist_id)


def apply_append_write_operations(
    spotify_client: SpotifyPlaylistPublishClient,
    access_token: str,
    context: PlaylistPublishContext,
    operations: Sequence[AppendWriteOperation],
    decisions: list[PlaylistPublishDecision],
    final_items: list[FinalPlaylistItem],
    publish_state: SpotifyPublishState,
    timestamp: str,
) -> None:
    for operation_group in grouped_append_write_operations(operations):
        first_operation = operation_group[0]
        spotify_client.add_playlist_items(
            access_token=access_token,
            playlist_id=context.playlist_id,
            uris=tuple(operation.spotify_uri for operation in operation_group),
            position=first_operation.position,
        )
        for operation in operation_group:
            decisions[operation.decision_index] = replace(decisions[operation.decision_index], status=ADDED)
            mark_final_item_applied(final_items, operation)
            record_spotify_publish_state_track(
                state=publish_state,
                playlist_name=context.target_playlist_name,
                identity_key=operation.identity_key,
                spotify_uri=operation.spotify_uri,
                source_position=operation.source_position,
                track=decisions[operation.decision_index].track,
                timestamp=timestamp,
                event="published",
            )


def grouped_append_write_operations(operations: Sequence[AppendWriteOperation]) -> tuple[tuple[AppendWriteOperation, ...], ...]:
    groups: list[tuple[AppendWriteOperation, ...]] = []
    index = 0
    while index < len(operations):
        operation = operations[index]
        if operation.position is not None:
            groups.append((operation,))
            index += 1
            continue
        append_group = tuple(operations[index:index + 100])
        groups.append(append_group)
        index += len(append_group)
    return tuple(groups)


def mark_final_item_applied(final_items: list[FinalPlaylistItem], operation: AppendWriteOperation) -> None:
    for index, item in enumerate(final_items):
        if item.status != WOULD_ADD or item.spotify_uri != operation.spotify_uri:
            continue
        if final_playlist_item_identity_key(item) != operation.identity_key:
            continue
        final_items[index] = replace(item, status=ADDED)
        return


def final_playlist_item_identity_key(item: FinalPlaylistItem) -> str:
    if item.manual_uri_only:
        return spotify_uri_membership_key(item.playlist_name, item.spotify_uri)
    return spotify_track_identity_key(
        target_playlist_name=item.playlist_name,
        artist_names=item.artist_names,
        album_name=item.album_name,
        track_name=item.track_name,
    )


def observe_existing_publish_state_tracks(
    publish_state: SpotifyPublishState,
    target_playlist_name: str,
    existing_items: Sequence[SpotifyPlaylistItem],
    source_positions_by_identity: Mapping[str, int],
    source_tracks_by_identity: Mapping[str, PlaylistTrack],
    timestamp: str,
) -> None:
    if not timestamp:
        return
    for item in existing_items:
        for identity_key in spotify_playlist_item_membership_keys(target_playlist_name, item):
            source_position = source_positions_by_identity.get(identity_key)
            if source_position is None:
                continue
            record_spotify_publish_state_track(
                state=publish_state,
                playlist_name=target_playlist_name,
                identity_key=identity_key,
                spotify_uri=item.uri,
                source_position=source_position,
                track=source_tracks_by_identity.get(identity_key),
                timestamp=timestamp,
                event="observed",
            )


def append_publish_reason(known_to_publisher: bool, manual_uri_only: bool) -> str:
    subject = "Selected Spotify URI" if manual_uri_only else "Spotify artist, album, and track"
    if known_to_publisher:
        return f"{subject} will be restored at its source-order position"
    return f"{subject} is newly seen and will be appended to playlist"


def build_publish_decision(
    playlist_name: str,
    target_playlist_name: str,
    decision: TrackMatchDecision,
    match_source: str,
    publisher_sync_mode: str,
    existing_items_by_identity: Mapping[str, Sequence[SpotifyPlaylistItem]],
    existing_incomplete_spotify_uris: set[str],
    existing_items_by_uri: Mapping[str, Sequence[SpotifyPlaylistItem]],
    source_matches: PlaylistSourceMatches,
    recording_conflict: str,
) -> PlaylistPublishDecision:
    if decision.status != MATCHED:
        return PlaylistPublishDecision(
            playlist_name=playlist_name,
            target_playlist_name=target_playlist_name,
            track=decision.track,
            status=decision.status,
            spotify_uri=decision.spotify_uri,
            reason=decision.reason,
            match_source=match_source,
            candidate=decision.candidate,
            review_candidates=decision.review_candidates,
            search_queries=decision.search_queries,
        )
    spotify_uri = decision.spotify_uri
    candidate = decision.candidate
    manual_uri_only = decision.match_strategy == MANUAL_URI_ONLY_MATCH_STRATEGY
    identity_key = track_match_decision_identity_key(target_playlist_name, decision)
    if recording_conflict or source_matches.has_conflicting_uri(
        decision, identity_key, check_cohort=publisher_sync_mode == APPEND_SYNC_MODE,
    ):
        status = AMBIGUOUS
        spotify_uri = ""
        reason = recording_conflict or (
            "pending review because an earlier source row has conflicting metadata for the same Spotify URI"
        )
    elif publisher_sync_mode != APPEND_SYNC_MODE:
        status = WOULD_INCLUDE
        subject = "Selected Spotify URI" if manual_uri_only else "Spotify artist, album, and track"
        reason = f"{subject} will be included in replacement playlist"
    elif manual_uri_only:
        if spotify_uri in source_matches.starting_uris:
            status, reason = ALREADY_PRESENT, "Selected Spotify URI already exists in playlist"
        else:
            status, reason = WOULD_ADD, "Selected Spotify URI will be appended to playlist"
    else:
        earlier_match = source_matches.earlier_append_match(identity_key, decision, target_playlist_name)
        status, spotify_uri, reason = append_track_disposition(
            decision,
            target_playlist_name,
            existing_items_by_identity.get(identity_key, ()),
            existing_incomplete_spotify_uris,
            existing_items_by_uri,
            earlier_match.match if earlier_match else None,
        )
    if status == WOULD_ADD:
        planned_as_uri_only = source_matches.planned_uri_only_by_uri.get(spotify_uri)
        if planned_as_uri_only is not None and (manual_uri_only or planned_as_uri_only):
            status, reason = DUPLICATE_IN_SOURCE, "Selected Spotify URI already planned from an earlier local row"
    if status == AMBIGUOUS:
        candidate = None
    elif spotify_uri != decision.spotify_uri:
        candidate = next(candidate for candidate in decision.review_candidates if candidate.uri == spotify_uri)
    reason = publish_reason_with_match_details(reason, decision)
    return PlaylistPublishDecision(
        playlist_name=playlist_name,
        target_playlist_name=target_playlist_name,
        track=decision.track,
        status=status,
        spotify_uri=spotify_uri,
        reason=reason,
        match_source=match_source,
        candidate=candidate,
        review_candidates=decision.review_candidates,
        search_queries=decision.search_queries,
        manual_uri_only=manual_uri_only,
    )


def uses_recording_edition_proof(strategy: str, candidates: Sequence[SpotifyTrackCandidate]) -> bool:
    return strategy in CATALOGUE_RECORDING_STRATEGIES or strategy in {SAME_RECORDING_EDITION_MATCH_STRATEGY, ALBUM_JOINED_CREDIT_MATCH_STRATEGY} or (
        strategy == REPEATED_PERFORMER_CREDIT_STRATEGY and len(candidates) > 1
    )


def recording_candidates_for_match(decision: TrackMatchDecision) -> tuple[SpotifyTrackCandidate, ...]:
    if decision.status != MATCHED:
        return ()
    if uses_recording_edition_proof(decision.match_strategy, decision.review_candidates):
        return decision.review_candidates
    return (decision.candidate,) if decision.candidate else ()


def edition_cohort_uris(decision: TrackMatchDecision) -> set[str]:
    if decision.match_strategy == SAME_RECORDING_EDITION_MATCH_STRATEGY:
        return {candidate.uri for candidate in decision.review_candidates}
    return set()


def append_equivalent_uris(decision: TrackMatchDecision) -> set[str]:
    if decision.match_strategy == EXACT_TITLE_RECORDING_STRATEGY:
        return {candidate.uri for candidate in decision.review_candidates}
    if decision.match_strategy in CATALOGUE_RECORDING_STRATEGIES | {ALBUM_JOINED_CREDIT_MATCH_STRATEGY} and decision.spotify_uri:
        return {decision.spotify_uri}
    return edition_cohort_uris(decision)


def playlist_recording_metadata_conflicts(
    target_playlist_name: str,
    candidates: Sequence[SpotifyTrackCandidate],
    existing_items_by_uri: Mapping[str, Sequence[SpotifyPlaylistItem]],
) -> bool:
    for candidate in candidates:
        expected = candidate.recording_metadata()
        for item in existing_items_by_uri.get(candidate.uri, ()):
            if (spotify_playlist_item_has_identity_metadata(item)
                    and spotify_playlist_item_identity_key(target_playlist_name, item)
                    != spotify_candidate_identity_key(target_playlist_name, candidate)):
                return True
            observed = spotify_recording_metadata_from_values(
                title=item.name, artist_names=item.artists, album_name=item.album_name, album_id="",
            )
            if not item.artist_credits_complete:
                if expected.artist_names and not set(observed.artist_names).issubset(expected.artist_names):
                    return True
                observed = replace(observed, artist_names=())
            if expected.conflicts_with(observed):
                return True
    return False


def append_track_disposition(
    decision: TrackMatchDecision,
    target_playlist_name: str,
    existing_identity_items: Sequence[SpotifyPlaylistItem],
    existing_incomplete_spotify_uris: set[str],
    existing_items_by_uri: Mapping[str, Sequence[SpotifyPlaylistItem]],
    earlier_source_match: TrackMatchDecision | None,
) -> tuple[str, str, str]:
    cohort_uris = append_equivalent_uris(decision)
    if cohort_uris:
        if playlist_recording_metadata_conflicts(
            target_playlist_name, tuple(candidate for candidate in decision.review_candidates if candidate.uri in cohort_uris),
            existing_items_by_uri,
        ):
            return (
                AMBIGUOUS,
                "",
                "append pending review because the playlist has conflicting metadata for a proven Spotify URI",
            )
        complete_identity_uris = [
            item.uri for item in existing_identity_items if spotify_playlist_item_has_identity_metadata(item)
        ]
        existing_uri = next((uri for uri, items in existing_items_by_uri.items()
                             if uri in cohort_uris and any(spotify_playlist_item_has_identity_metadata(item) for item in items)), None)
        incomplete_uri = min(cohort_uris & existing_incomplete_spotify_uris, default="")
        if existing_uri is None and not incomplete_uri and complete_identity_uris:
            return (
                AMBIGUOUS,
                "",
                "append pending review because an existing Spotify item shares the playlist identity "
                "with a URI outside the proven recording copies",
            )
    else:
        existing_uri = decision.spotify_uri if existing_identity_items or any(
            spotify_playlist_item_has_identity_metadata(item) for item in existing_items_by_uri.get(decision.spotify_uri, ())
        ) else None
        incomplete_uri = decision.spotify_uri if decision.spotify_uri in existing_incomplete_spotify_uris else ""

    if earlier_source_match is not None:
        earlier_cohort_uris = append_equivalent_uris(earlier_source_match)
        if cohort_uris or earlier_cohort_uris:
            current_uris = cohort_uris or {decision.spotify_uri}
            earlier_uris = earlier_cohort_uris or {earlier_source_match.spotify_uri}
            if current_uris.isdisjoint(earlier_uris):
                return (
                    AMBIGUOUS,
                    "",
                    "append pending review because an earlier source row shares the playlist identity "
                    "without a shared Spotify URI",
                )
        if not cohort_uris or (existing_uri is None and not incomplete_uri):
            return (
                DUPLICATE_IN_SOURCE,
                decision.spotify_uri,
                "Spotify artist, album, and track already planned from an earlier local row",
            )

    if existing_uri is not None:
        return ALREADY_PRESENT, existing_uri, "Spotify artist, album, and track already exist in playlist"
    if incomplete_uri:
        return ALREADY_PRESENT, incomplete_uri, "Spotify URI already exists in playlist with incomplete metadata"
    return WOULD_ADD, decision.spotify_uri, "Spotify artist, album, and track will be appended to playlist"


def publish_reason_with_match_details(
    publish_reason: str,
    decision: TrackMatchDecision,
) -> str:
    if decision.match_strategy in CATALOGUE_RECORDING_STRATEGIES | {
        ALPHANUMERIC_SPACING_MATCH_STRATEGY,
        ALBUM_JOINED_CREDIT_MATCH_STRATEGY,
        REPEATED_PERFORMER_CREDIT_STRATEGY,
        SAME_RECORDING_EDITION_MATCH_STRATEGY,
        SPOTIFY_ORIGINAL_ANNOTATION_MATCH_STRATEGY,
        VERSION_SUBSTITUTE_MATCH_STRATEGY,
    } or decision.reason.startswith(
        (
            FEATURED_ARTIST_MATCH_REASON_PREFIX,
            SPOTIFY_FEATURED_ARTIST_MATCH_REASON_PREFIX,
            LEADING_IN_TITLE_MATCH_REASON_PREFIX,
            CONSTRAINED_TYPO_MATCH_REASON_PREFIX,
            ALBUM_EXACT_TRACK_MATCH_REASON,
            ALBUM_POSITION_MATCH_REASON,
        )
    ):
        return "; ".join((publish_reason, decision.reason))
    return publish_reason_with_original_mix_match_details(publish_reason, decision)


def publish_reason_with_original_mix_match_details(
    publish_reason: str,
    decision: TrackMatchDecision,
) -> str:
    if not decision.reason.startswith(ORIGINAL_MIX_MATCH_REASON_PREFIX):
        return publish_reason
    details = [decision.reason]
    if decision.search_queries:
        details.append(f"search query: {decision.search_queries[-1]}")
    return "; ".join((publish_reason, *details))


def validate_replace_apply_decisions(
    decisions: Sequence[PlaylistPublishDecision],
    *,
    allow_partial: bool = False,
) -> None:
    permitted_statuses = {WOULD_INCLUDE, AMBIGUOUS, UNMATCHED} if allow_partial else {WOULD_INCLUDE}
    blocking_counts = Counter(decision.status for decision in decisions if decision.status not in permitted_statuses)
    if not blocking_counts:
        return
    counts = ", ".join(f"{status}={count}" for status, count in blocking_counts.items())
    raise ValueError(
        "replace mode aborted before writing because not every source row resolved "
        f"to a publishable Spotify URI ({counts})"
    )


def hold_conflicting_replacement(
    decision: PlaylistPublishDecision,
    match_cache: dict[str, dict[str, object]],
) -> PlaylistPublishDecision:
    reason = "pending review because another source row reported conflicting evidence for this recording"
    _, record = track_match_cache_entry(decision.track, match_cache)
    if record is not None:
        record_cached_recording_conflict(record, reason)
    review_candidates = decision.review_candidates or ((decision.candidate,) if decision.candidate else ())
    return replace(decision, status=AMBIGUOUS, spotify_uri="", candidate=None, review_candidates=review_candidates, reason=reason)


def plan_partial_replacements(
    contexts: list[PlaylistPublishContext],
    decisions: Sequence[PlaylistPublishDecision],
    inventory: Mapping[str, tuple[SpotifyPlaylistItem, ...]],
    info_log: InfoLog | None,
) -> tuple[dict[str, tuple[str, ...]], list[FinalPlaylistItem]]:
    by_target: dict[str, list[PlaylistPublishDecision]] = {}
    for decision in decisions:
        by_target.setdefault(decision.target_playlist_name, []).append(decision)
    replacement_uris: dict[str, tuple[str, ...]] = {}
    final_items: list[FinalPlaylistItem] = []
    for index, context in enumerate(contexts):
        target = context.target_playlist_name
        source_rows = by_target.get(target, [])
        matched_rows = [decision for decision in source_rows if decision.status == WOULD_INCLUDE]
        existing_items = inventory[target]
        if source_rows and not matched_rows:
            planned_uris = None
            final_items.extend(final_playlist_item_from_existing(target, item) for item in existing_items)
        else:
            planned_uris = tuple(decision.spotify_uri for decision in matched_rows)
            replacement_uris[target] = planned_uris
            final_items.extend(final_playlist_item_from_decision(0, decision) for decision in matched_rows)
        context = partial_replacement_context(context, existing_items, source_rows, planned_uris)
        contexts[index] = context
        emit_info(info_log, context.info_message)
    return replacement_uris, final_items


def partial_replacement_context(
    context: PlaylistPublishContext,
    existing_items: Sequence[SpotifyPlaylistItem],
    decisions: Sequence[PlaylistPublishDecision],
    planned_uris: tuple[str, ...] | None,
) -> PlaylistPublishContext:
    counts = Counter(decision.status for decision in decisions)
    message = (
        f"Playlist {context.target_playlist_name} has {counts[WOULD_INCLUDE]} matched, "
        f"{counts[UNMATCHED]} unmatched, {counts[AMBIGUOUS]} ambiguous and {counts[ERROR]} errored source rows."
    )
    if planned_uris is None:
        return replace(context, info_message=(
            f"{message} Skipping this target and keeping its {len(existing_items)} existing tracks."
        ))
    if not context.existed and not planned_uris:
        return replace(context, info_message=f"{message} Skipping creation for the empty definition.")

    remaining = Counter(planned_uris)
    removed_items: list[SpotifyPlaylistItem] = []
    for item in existing_items:
        if remaining[item.uri]:
            remaining[item.uri] -= 1
        else:
            removed_items.append(item)
    action = "replace" if context.existed else "create"
    message += f" Plan to {action} with {len(planned_uris)} tracks."
    if context.existed:
        message += f" The plan would remove {len(removed_items)} of {len(existing_items)} existing track occurrences."
    return replace(context, info_message=message, removed_items=tuple(removed_items))


def resolve_playlist_context(
    spotify_client: SpotifyPlaylistPlanningClient,
    access_token: str,
    spotify_playlists: Sequence[SpotifyPlaylist],
    current_user_id: str,
    playlist_name: str,
    target_playlist_name: str,
    apply: bool,
    info_log: InfoLog | None,
) -> tuple[PlaylistPublishContext, tuple[SpotifyPlaylistItem, ...], tuple[SpotifyPlaylist, ...]]:
    playlist = find_owned_private_spotify_playlist_by_name(
        spotify_playlists,
        target_playlist_name,
        current_user_id=current_user_id,
    )
    if playlist:
        existing_items = spotify_client.get_playlist_items(access_token=access_token, playlist_id=playlist.playlist_id)
        info_message = f"Playlist {target_playlist_name} already exists with {len(existing_items)} songs, updating"
        emit_info(info_log, info_message)
        return (
            PlaylistPublishContext(
                playlist_name=playlist_name,
                target_playlist_name=target_playlist_name,
                playlist_id=playlist.playlist_id,
                existed=True,
                current_item_count=len(existing_items),
                info_message=info_message,
            ),
            existing_items,
            tuple(spotify_playlists),
        )
    action = "creating" if apply else "would create"
    info_message = f"Playlist {target_playlist_name} does not exist, {action}"
    emit_info(info_log, info_message)
    return (
        PlaylistPublishContext(
            playlist_name=playlist_name,
            target_playlist_name=target_playlist_name,
            playlist_id="",
            existed=False,
            current_item_count=0,
            info_message=info_message,
        ),
        (),
        tuple(spotify_playlists),
    )


def apply_playlist_writes(
    spotify_client: SpotifyPlaylistPublishClient,
    access_token: str,
    context: PlaylistPublishContext,
    planned_write_uris: tuple[str, ...],
) -> PlaylistPublishContext:
    playlist_id = context.playlist_id
    if not playlist_id and planned_write_uris:
        playlist = spotify_client.create_playlist(
            access_token=access_token,
            name=context.target_playlist_name,
            public=False,
            description=PLAYLIST_DESCRIPTION,
        )
        playlist_id = playlist.playlist_id
    if not playlist_id:
        return context
    first_batch = planned_write_uris[:100]
    remaining_batches = planned_write_uris[100:]
    spotify_client.replace_playlist_items(
        access_token=access_token,
        playlist_id=playlist_id,
        uris=first_batch,
    )
    try:
        spotify_client.add_playlist_items(
            access_token=access_token,
            playlist_id=playlist_id,
            uris=remaining_batches,
        )
    except (Exception, KeyboardInterrupt) as error:
        message = (
            f"replace mode partially replaced {context.target_playlist_name}; "
            f"sent first {len(first_batch)} URI(s), but appending remaining "
            f"{len(remaining_batches)} URI(s) failed: {error}"
        )
        if isinstance(error, (SpotifyAuthenticationError, KeyboardInterrupt)):
            error.args = (message,)
            raise
        raise ValueError(message) from error
    return replace(context, playlist_id=playlist_id)


def find_owned_private_spotify_playlist_by_name(
    playlists: Sequence[SpotifyPlaylist],
    name: str,
    current_user_id: str,
) -> SpotifyPlaylist | None:
    matches = [
        playlist
        for playlist in playlists
        if playlist.name == name and playlist.owner_id == current_user_id
    ]
    if len(matches) > 1:
        raise ValueError(f"multiple Spotify playlists named {name}; rename duplicates before publishing")
    if not matches:
        return None
    playlist = matches[0]
    validate_existing_spotify_playlist_target(playlist)
    return playlist


def validate_existing_spotify_playlist_target(playlist: SpotifyPlaylist) -> None:
    if playlist.public is True:
        raise ValueError(
            f"{playlist.name}: public Spotify playlist publishing is not supported; "
            "make the playlist private or choose a different publisher target"
        )
    if playlist.collaborative:
        raise ValueError(
            f"{playlist.name}: collaborative Spotify playlist publishing is not supported; "
            "choose an owned private publisher target"
        )


def emit_info(info_log: InfoLog | None, message: str) -> None:
    if info_log:
        info_log(message)


def read_playlist_tracks(playlist_output_directory: Path, playlist_selectors: Sequence[str] | None = None) -> tuple[PlaylistTrack, ...]:
    playlist_master_paths = resolve_playlist_master_paths(
        playlist_output_directory,
        playlist_selectors,
        allow_all_selector=False,
    )
    return read_playlist_tracks_from_master_paths(playlist_master_paths)


def read_playlist_tracks_from_master_paths(
    playlist_master_paths: Sequence[Path],
    playlist_names_by_master_path: Mapping[Path, str] | None = None,
) -> tuple[PlaylistTrack, ...]:
    playlist_name_overrides = normalize_playlist_names_by_master_path(playlist_names_by_master_path)
    tracks: list[PlaylistTrack] = []
    for playlist_path in playlist_master_paths:
        playlist_name = playlist_name_for_master_path(playlist_path, playlist_name_overrides)
        rows, fieldnames = read_csv_file(playlist_path)
        validate_playlist_fieldnames(playlist_path, fieldnames)
        for row in rows:
            tracks.append(
                PlaylistTrack(
                    playlist_name=playlist_name,
                    release_id=clean_cell(row.get("Release Id")),
                    album_name=clean_cell(row.get("Album Name")),
                    track_number=clean_cell(row.get("Track Number")),
                    track_name=clean_cell(row.get("Track Name")),
                    artist_name=clean_cell(row.get("Artist Name")),
                    spotify_search_query=clean_cell(row.get("Spotify Search Query")),
                )
            )
    return tuple(tracks)


def normalize_playlist_names_by_master_path(
    playlist_names_by_master_path: Mapping[Path, str] | None,
) -> dict[Path, str]:
    if not playlist_names_by_master_path:
        return {}
    names_by_path: dict[Path, str] = {}
    for path, playlist_name in playlist_names_by_master_path.items():
        clean_playlist_name = clean_cell(playlist_name)
        if clean_playlist_name:
            names_by_path[Path(path).resolve()] = clean_playlist_name
    return names_by_path


def playlist_name_for_master_path(
    playlist_master_path: Path,
    playlist_names_by_master_path: Mapping[Path, str],
) -> str:
    return playlist_names_by_master_path.get(playlist_master_path.resolve(), playlist_master_path.parent.name)


def validate_playlist_fieldnames(path: Path, fieldnames: Sequence[str]) -> None:
    missing_columns = missing_tunemymusic_columns(fieldnames)
    if missing_columns:
        raise ValueError(f"{path}: missing playlist CSV columns: {', '.join(missing_columns)}")


def replace_final_items_for_playlist(
    final_items: list[FinalPlaylistItem],
    playlist_name: str,
    playlist_items: Sequence[FinalPlaylistItem],
) -> None:
    final_items[:] = [
        item
        for item in final_items
        if item.playlist_name != playlist_name
    ] + list(playlist_items)


def playlist_final_items(
    final_items: Sequence[FinalPlaylistItem],
    playlist_name: str,
) -> tuple[FinalPlaylistItem, ...]:
    return tuple(item for item in final_items if item.playlist_name == playlist_name)


def spotify_playlist_items_from_final_items(final_items: Sequence[FinalPlaylistItem]) -> tuple[SpotifyPlaylistItem, ...]:
    return tuple(
        SpotifyPlaylistItem(
            uri=item.spotify_uri,
            name=item.track_name,
            artists=item.artist_names,
            album_name=item.album_name,
            position=index,
            artist_credits_complete=item.artist_credits_complete,
        )
        for index, item in enumerate(final_items)
    )


def spotify_playlist_item_identity_key(target_playlist_name: str, item: SpotifyPlaylistItem) -> str:
    return spotify_track_identity_key(
        target_playlist_name=target_playlist_name,
        artist_names=item.artists,
        album_name=item.album_name,
        track_name=item.name,
    )


def spotify_uri_membership_key(target_playlist_name: str, uri: str) -> str:
    return f"uri:{target_playlist_name}|{uri}"


def spotify_playlist_item_membership_keys(target_playlist_name: str, item: SpotifyPlaylistItem) -> tuple[str, ...]:
    label_key = spotify_playlist_item_identity_key(target_playlist_name, item)
    if item.uri:
        return (spotify_uri_membership_key(target_playlist_name, item.uri), label_key)
    return (label_key,)


def source_order_anchors(
    target_playlist_name: str,
    tracks: Sequence[PlaylistTrack],
    match_cache: Mapping[str, Mapping[str, object]],
    existing_incomplete_spotify_uris: set[str],
    existing_items_by_uri: Mapping[str, Sequence[SpotifyPlaylistItem]],
) -> tuple[dict[str, int], dict[str, PlaylistTrack]]:
    positions: dict[str, int] = {}
    sources: dict[str, PlaylistTrack] = {}
    recovery_strategies = CATALOGUE_RECORDING_STRATEGIES | {REPEATED_PERFORMER_CREDIT_STRATEGY}
    anchor_strategies = recovery_strategies | {MANUAL_URI_ONLY_MATCH_STRATEGY}
    for position, track in enumerate(tracks, start=1):
        identity_keys = [source_track_identity_key(target_playlist_name, track)]
        _, record = track_match_cache_entry(track, match_cache)
        strategy = clean_cell(record.get("match_strategy")) if record is not None else ""
        # A capped pass can restore an earlier track before reaching a later cached match.
        cached = cached_track_match(track, match_cache) if strategy in anchor_strategies else None
        if cached is not None:
            decision = cached.decision
            if cached.is_manual and strategy == MANUAL_URI_ONLY_MATCH_STRATEGY:
                if decision.status != MATCHED:
                    continue
                identity_keys = [spotify_uri_membership_key(target_playlist_name, decision.spotify_uri)]
            elif strategy in recovery_strategies and not cached.is_manual and decision.status == MATCHED:
                uris = append_equivalent_uris(decision) or {decision.spotify_uri}
                candidates = tuple(candidate for candidate in decision.review_candidates if candidate.uri in uris)
                if not playlist_recording_metadata_conflicts(
                    target_playlist_name, candidates, existing_items_by_uri,
                ):
                    identity_keys.extend(
                        spotify_uri_membership_key(target_playlist_name, candidate.uri)
                        for candidate in candidates
                        if candidate.uri in existing_items_by_uri or candidate.uri in existing_incomplete_spotify_uris
                    )
        for identity_key in identity_keys:
            positions.setdefault(identity_key, position)
            sources.setdefault(identity_key, track)
    return positions, sources


def source_track_identity_key(target_playlist_name: str, track: PlaylistTrack) -> str:
    return spotify_track_identity_key(
        target_playlist_name=target_playlist_name,
        artist_names=source_credit_names(track.artist_name),
        album_name=track.album_name,
        track_name=track.track_name,
    )


def incomplete_spotify_playlist_item_uris(existing_items: Sequence[SpotifyPlaylistItem]) -> set[str]:
    return {
        item.uri
        for item in existing_items
        if item.uri and not spotify_playlist_item_has_identity_metadata(item)
    }


def playlist_items_by_uri(
    existing_items: Sequence[SpotifyPlaylistItem],
) -> dict[str, list[SpotifyPlaylistItem]]:
    items_by_uri: dict[str, list[SpotifyPlaylistItem]] = {}
    for item in existing_items:
        if item.uri:
            items_by_uri.setdefault(item.uri, []).append(item)
    return items_by_uri


def spotify_playlist_item_has_identity_metadata(item: SpotifyPlaylistItem) -> bool:
    return bool(
        clean_cell(item.name)
        and clean_cell(item.album_name)
        and item.artist_credits_complete
        and normalized_identity_artists(item.artists)
    )


def track_match_decision_identity_key(target_playlist_name: str, decision: TrackMatchDecision) -> str:
    if decision.match_strategy == MANUAL_URI_ONLY_MATCH_STRATEGY:
        return spotify_uri_membership_key(target_playlist_name, decision.spotify_uri)
    candidate = decision.candidate
    if candidate:
        return spotify_candidate_identity_key(target_playlist_name, candidate)
    return spotify_track_identity_key(
        target_playlist_name=target_playlist_name,
        artist_names=(decision.track.artist_name,),
        album_name=decision.track.album_name,
        track_name=decision.track.track_name,
    )


def publish_decision_identity_key(decision: PlaylistPublishDecision) -> str:
    if decision.manual_uri_only:
        return spotify_uri_membership_key(decision.target_playlist_name, decision.spotify_uri) if decision.spotify_uri else ""
    candidate = decision.candidate
    if candidate:
        return spotify_candidate_identity_key(decision.target_playlist_name, candidate)
    return spotify_track_identity_key(
        target_playlist_name=decision.target_playlist_name,
        artist_names=(decision.track.artist_name,),
        album_name=decision.track.album_name,
        track_name=decision.track.track_name,
    )


def final_playlist_item_from_existing(target_playlist_name: str, item: SpotifyPlaylistItem) -> FinalPlaylistItem:
    return FinalPlaylistItem(
        playlist_name=target_playlist_name,
        position=0,
        status="existing",
        spotify_uri=item.uri,
        track_name=item.name,
        artist_names=item.artists,
        album_name=item.album_name,
        artist_credits_complete=item.artist_credits_complete,
    )


def final_playlist_item_from_decision(position: int, decision: PlaylistPublishDecision) -> FinalPlaylistItem:
    candidate = decision.candidate
    return FinalPlaylistItem(
        playlist_name=decision.target_playlist_name,
        position=position,
        status=decision.status,
        spotify_uri=decision.spotify_uri,
        track_name=candidate.name if candidate else decision.track.track_name,
        artist_names=candidate.artists if candidate else (decision.track.artist_name,),
        album_name=candidate.album_name if candidate else decision.track.album_name,
        source_track=decision.track,
        manual_uri_only=decision.manual_uri_only,
    )


def reindex_final_items(final_items: Sequence[FinalPlaylistItem]) -> tuple[FinalPlaylistItem, ...]:
    positions_by_playlist: dict[str, int] = {}
    reindexed_items: list[FinalPlaylistItem] = []
    for item in final_items:
        next_position = positions_by_playlist.get(item.playlist_name, 0) + 1
        positions_by_playlist[item.playlist_name] = next_position
        reindexed_items.append(replace(item, position=next_position))
    return tuple(reindexed_items)


def write_publish_summary(
    decisions: tuple[PlaylistPublishDecision, ...],
    final_items: tuple[FinalPlaylistItem, ...],
    playlist_contexts: tuple[PlaylistPublishContext, ...],
    report_path: Path,
    apply: bool,
    publisher_sync_mode: str,
    cache_hit_count: int,
    search_count: int,
    searched_row_count: int = 0,
    run_status: str = "complete",
    request_count: int | None = None,
    token_refresh_count: int | None = None,
    stop_reason: Literal["complete", "search_budget"] = "complete",
    resume_progress_made: bool = False,
    run_state: Literal["processing", "waiting", "complete", "needs_action", "interrupted", "failed"] = "processing",
    invocation: SpotifyPublishInvocation | None = None,
) -> SpotifyPublishSummary:
    summary = build_publish_summary(
        decisions=decisions,
        final_items=final_items,
        playlist_contexts=playlist_contexts,
        report_path=report_path,
        apply=apply,
        publisher_sync_mode=publisher_sync_mode,
        cache_hit_count=cache_hit_count,
        search_count=search_count,
        searched_row_count=searched_row_count,
        run_status=run_status,
        request_count=request_count,
        token_refresh_count=token_refresh_count,
        stop_reason=stop_reason,
        resume_progress_made=resume_progress_made,
    )
    summary = replace(summary, run_state=run_state)
    if invocation is not None:
        summary = invocation_summary(summary, invocation)
    write_publish_report(report_path, summary)
    return summary


def invocation_summary(summary: SpotifyPublishSummary, invocation: SpotifyPublishInvocation) -> SpotifyPublishSummary:
    control = invocation.request_control
    summary = replace(summary, request_count=control.request_count if summary.request_count is not None else None,
                      token_refresh_count=invocation.session.refresh_count if invocation.session else None,
                      rate_limit_count=control.rate_limit_count if summary.request_count is not None else None,
                      quota_count=control.quota_count if summary.request_count is not None else None,
                      completed_pass_count=invocation.completed_pass_count, wait_seconds=control.wait_seconds)
    invocation.latest_summary = summary
    return summary


def apply_planned_playlist_writes(
    spotify_client: SpotifyPlaylistPublishClient,
    access_token: str,
    decisions: list[PlaylistPublishDecision],
    final_items: list[FinalPlaylistItem],
    playlist_contexts: list[PlaylistPublishContext],
    planned_write_uris_by_playlist: Mapping[str, tuple[str, ...]],
    spotify_playlists: Sequence[SpotifyPlaylist],
    report_path: Path,
    cache_path: Path,
    match_cache: Mapping[str, Mapping[str, object]],
    current_user_id: str,
    cache_hit_count: int,
    search_count: int,
    searched_row_count: int = 0,
    request_control: SpotifyRequestControl | None = None,
    spotify_session: SpotifySession | None = None,
    invocation: SpotifyPublishInvocation | None = None,
    progress: ProgressReporter | None = None,
    run_status: str = "complete",
) -> tuple[
    tuple[PlaylistPublishDecision, ...],
    tuple[FinalPlaylistItem, ...],
    tuple[PlaylistPublishContext, ...],
    tuple[SpotifyPlaylist, ...],
]:
    current_decisions = decisions
    current_final_items = final_items
    current_contexts = playlist_contexts
    current_playlists = tuple(spotify_playlists)
    for index, context in enumerate(current_contexts):
        planned_write_uris = planned_write_uris_by_playlist.get(context.target_playlist_name)
        if planned_write_uris is None:
            continue
        if progress and (context.playlist_id or planned_write_uris):
            progress.label = "Updating Spotify playlists"
            progress.update(len(current_decisions))
        try:
            applied_context = apply_playlist_writes(
                spotify_client=spotify_client,
                access_token=access_token,
                context=context,
                planned_write_uris=planned_write_uris,
            )
        except (Exception, KeyboardInterrupt) as error:
            current_contexts[index] = replace(
                context,
                info_message=f"{context.info_message}; publishing failed: {display_report_value(error)}; remote outcome may be uncertain",
            )
            raise
        current_contexts[index] = applied_context
        current_decisions[:] = mark_playlist_decisions_applied(current_decisions, context.target_playlist_name)
        current_final_items[:] = mark_final_items_applied(current_final_items, context.target_playlist_name)
        current_playlists = update_spotify_playlist_inventory(current_playlists, applied_context, current_user_id)
        save_spotify_track_match_cache(cache_path, match_cache)
        write_publish_summary(
            request_count=request_control.request_count if request_control is not None else None,
            token_refresh_count=spotify_session.refresh_count if spotify_session is not None else None,
            invocation=invocation,
            decisions=tuple(current_decisions),
            final_items=tuple(reindex_final_items(current_final_items)),
            playlist_contexts=tuple(current_contexts),
            report_path=report_path,
            apply=True,
            publisher_sync_mode=REPLACE_SYNC_MODE,
            cache_hit_count=cache_hit_count,
            search_count=search_count,
            searched_row_count=searched_row_count,
            run_status=run_status,
        )
    if progress:
        progress.label = "Reconciling Spotify playlists"
        progress.update(len(current_decisions))
    return tuple(current_decisions), tuple(current_final_items), tuple(current_contexts), current_playlists


def mark_playlist_decisions_applied(
    decisions: Sequence[PlaylistPublishDecision],
    target_playlist_name: str,
) -> tuple[PlaylistPublishDecision, ...]:
    return tuple(
        replace(decision, status=applied_publish_status(decision.status))
        if decision.target_playlist_name == target_playlist_name
        else decision
        for decision in decisions
    )


def mark_final_items_applied(
    final_items: Sequence[FinalPlaylistItem],
    target_playlist_name: str,
) -> tuple[FinalPlaylistItem, ...]:
    return tuple(
        replace(item, status=applied_publish_status(item.status))
        if item.playlist_name == target_playlist_name
        else item
        for item in final_items
    )


def applied_publish_status(status: str) -> str:
    if status == WOULD_ADD:
        return ADDED
    if status == WOULD_INCLUDE:
        return INCLUDED
    return status


def update_spotify_playlist_inventory(
    spotify_playlists: Sequence[SpotifyPlaylist],
    context: PlaylistPublishContext,
    current_user_id: str,
) -> tuple[SpotifyPlaylist, ...]:
    if not context.playlist_id:
        return tuple(spotify_playlists)
    return tuple(
        playlist
        for playlist in spotify_playlists
        if playlist.name != context.target_playlist_name
    ) + (
        SpotifyPlaylist(
            playlist_id=context.playlist_id,
            name=context.target_playlist_name,
            url="",
            owner_id=current_user_id,
            public=False,
            collaborative=False,
        ),
    )


def default_report_path() -> Path:
    return script_report_path(__file__)


def default_publish_state_cache_path(match_cache_path: Path) -> Path:
    if match_cache_path == DEFAULT_MATCH_CACHE_PATH:
        return DEFAULT_PUBLISH_STATE_CACHE_PATH
    return match_cache_path.with_name(DEFAULT_PUBLISH_STATE_CACHE_PATH.name)


def build_spotify_publisher_argv(
    *,
    env_file: Path | None = None,
    playlist_output_dir: Path | None = None,
    report: Path | None = None,
    token_cache: Path | None = None,
    match_cache: Path | None = None,
    tracklist_cache: Path | None = None,
    publish_state_cache: Path | None = None,
    publisher_config: Path | None = None,
    debug_log: Path | None = None,
    reauthorize: bool = False,
    playlists: Sequence[str] | None = None,
    search_limit: int | None = None,
    max_new_searches_per_run: int | None = None,
    publisher_sync_mode: str | None = None,
    refresh_match_cache: bool = False,
    dry_run: bool = False,
    no_progress: bool = False,
    request_interval_seconds: float | None = None,
    continuous: bool = False,
) -> list[str]:
    arguments: list[str] = []
    if continuous:
        arguments.append("--continuous")
    append_cli_option(arguments, "--env-file", env_file)
    append_cli_option(arguments, "--playlist-output-dir", playlist_output_dir)
    append_cli_option(arguments, "--report", report)
    append_cli_option(arguments, "--token-cache", token_cache)
    append_cli_option(arguments, "--match-cache", match_cache)
    append_cli_option(arguments, "--tracklist-cache", tracklist_cache)
    append_cli_option(arguments, "--publish-state-cache", publish_state_cache)
    append_cli_option(arguments, "--publisher-config", publisher_config)
    append_cli_option(arguments, "--debug-log", debug_log)
    if reauthorize:
        arguments.append("--reauthorize")
    if playlists:
        arguments.append("--playlists")
        arguments.extend(str(playlist) for playlist in playlists)
    if no_progress:
        arguments.append("--no-progress")
    if dry_run:
        arguments.append("--publishing-dry-run")
    append_cli_option(arguments, "--search-limit", search_limit)
    append_cli_option(arguments, "--max-new-searches-per-run", max_new_searches_per_run)
    append_cli_option(arguments, "--publisher-sync-mode", publisher_sync_mode)
    append_cli_option(arguments, "--request-interval-seconds", request_interval_seconds)
    if refresh_match_cache:
        arguments.append("--refresh-match-cache")
    return arguments


def build_spotify_publisher_namespace(
    *,
    env_file: Path = DEFAULT_ENV_PATH,
    playlist_output_dir: Path = DEFAULT_PLAYLIST_OUTPUT_DIRECTORY,
    report: Path | None = None,
    token_cache: Path = DEFAULT_TOKEN_CACHE_PATH,
    match_cache: Path = DEFAULT_MATCH_CACHE_PATH,
    tracklist_cache: Path = DEFAULT_TRACKLIST_CACHE_PATH,
    publish_state_cache: Path = DEFAULT_PUBLISH_STATE_CACHE_PATH,
    publisher_config: Path = DEFAULT_PUBLISHER_CONFIG_PATH,
    debug_log: Path | None = None,
    reauthorize: bool = False,
    access_token: str | None = None,
    playlists: Sequence[str] | None = None,
    search_limit: int = 10,
    max_new_searches_per_run: int = DEFAULT_MAX_NEW_SEARCHES_PER_RUN,
    publisher_sync_mode: str = APPEND_SYNC_MODE,
    refresh_match_cache: bool = False,
    dry_run: bool = False,
    progress: bool = True,
    request_interval_seconds: float | None = None,
    continuous: bool = False,
) -> argparse.Namespace:
    return argparse.Namespace(
        env_file=env_file,
        playlist_output_dir=playlist_output_dir,
        report=report or default_report_path(),
        token_cache=token_cache,
        match_cache=match_cache,
        tracklist_cache=tracklist_cache,
        publish_state_cache=publish_state_cache,
        publisher_config=publisher_config,
        debug_log=debug_log,
        reauthorize=reauthorize,
        access_token=access_token,
        playlists=list(playlists) if playlists is not None else None,
        search_limit=search_limit,
        max_new_searches_per_run=max_new_searches_per_run,
        continuous=continuous,
        request_interval_seconds=normalize_request_interval_seconds(1.0 if continuous and request_interval_seconds is None else request_interval_seconds),
        publisher_sync_mode=publisher_sync_mode,
        refresh_match_cache=refresh_match_cache,
        dry_run=dry_run,
        progress=progress,
        apply=not dry_run,
    )


def validate_continuous_publisher_args(args: argparse.Namespace) -> float:
    continuous = getattr(args, "continuous", False)
    value = getattr(args, "request_interval_seconds", None)
    interval = normalize_request_interval_seconds(1.0 if continuous and value is None else value)
    if continuous:
        if args.publisher_sync_mode != APPEND_SYNC_MODE:
            raise ValueError("--continuous requires append mode")
        if args.refresh_match_cache:
            raise ValueError("--continuous cannot be combined with --refresh-match-cache")
        if args.access_token:
            raise ValueError("--continuous requires renewable cached authorization, not --access-token")
        if interval <= 0:
            raise ValueError("--continuous requires a positive --request-interval-seconds")
    return interval


def validate_spotify_publisher_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    try:
        args.request_interval_seconds = validate_continuous_publisher_args(args)
    except ValueError as error:
        parser.error(str(error))
    if args.search_limit < 1 or args.search_limit > 10:
        parser.error("--search-limit must be between 1 and 10")
    if args.max_new_searches_per_run < 0:
        parser.error("--max-new-searches-per-run must be non-negative")


def apply_spotify_publisher_arg_defaults(args: argparse.Namespace) -> None:
    args.apply = not args.dry_run
    args.report = args.report or default_report_path()


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH, help="Local env file containing Spotify app settings. Defaults to .env.")
    parser.add_argument("--playlist-output-dir", type=Path, default=DEFAULT_PLAYLIST_OUTPUT_DIRECTORY, help="Directory containing per-playlist CSV folders.")
    parser.add_argument("--report", type=Path, help="Publish report path. Defaults to reports/<timestamp>_publish_playlist.txt.")
    parser.add_argument("--token-cache", type=Path, default=DEFAULT_TOKEN_CACHE_PATH, help="Spotify token cache path.")
    parser.add_argument("--match-cache", type=Path, default=DEFAULT_MATCH_CACHE_PATH, help="Spotify track match cache path.")
    parser.add_argument("--tracklist-cache", type=Path, default=DEFAULT_TRACKLIST_CACHE_PATH,
                        help="Existing Discogs tracklist cache used to verify complete releases.")
    parser.add_argument("--publish-state-cache", type=Path, default=DEFAULT_PUBLISH_STATE_CACHE_PATH, help="Spotify publish state cache path.")
    parser.add_argument("--publisher-config", type=Path, default=DEFAULT_PUBLISHER_CONFIG_PATH, help="Publisher JSON config. Defaults to config/publisher.json.")
    parser.add_argument("--debug-log", type=Path, help="Write sanitized Spotify publisher debug logs to this path.")
    parser.add_argument("--reauthorize", action="store_true", help="Force a fresh Spotify login before running the publisher.")
    parser.add_argument("--access-token", help=argparse.SUPPRESS)
    parser.add_argument("--playlists", nargs="+", help="Playlist names, folder names, folder paths, or master CSV paths to publish. Omit to process every playlist.")
    parser.add_argument("--search-limit", type=int, default=10, help="Spotify search result limit per album or track query. Defaults to 10.")
    parser.add_argument("--continuous", action="store_true", help="Continue append passes and resumable cooldowns until processing completes.")
    parser.add_argument("--request-interval-seconds", type=float, help="Minimum seconds between Web API request starts. Must be finite and non-negative. Defaults to 1 in continuous mode, otherwise 0 (no pacing delay).")
    parser.add_argument(
        "--max-new-searches-per-run",
        type=int,
        default=DEFAULT_MAX_NEW_SEARCHES_PER_RUN,
        help=(
            "Maximum uncached Spotify searches per run. "
            "With --continuous, the limit applies to each pass. "
            "Defaults to 500. Use 0 to remove the cap."
        ),
    )
    parser.add_argument("--publisher-sync-mode", choices=PUBLISHER_SYNC_MODES, default=APPEND_SYNC_MODE, help="Publisher sync mode. append adds missing tracks; replace replaces playlist contents. Defaults to append.")
    parser.add_argument("--refresh-match-cache", action="store_true", help="Recheck every playlist row with Spotify and update the local track match cache.")
    parser.add_argument("--publishing-dry-run", action="store_true", dest="dry_run", help="Preview Spotify playlist changes without creating or updating playlists.")
    parser.add_argument("--no-progress", action="store_false", dest="progress", help="Disable terminal progress output.")
    args = parser.parse_args(argv)
    validate_spotify_publisher_args(parser, args)
    apply_spotify_publisher_arg_defaults(args)
    return args


def run_spotify_publish_from_args(
    args: argparse.Namespace,
    playlist_master_paths: Sequence[Path] | None = None,
    playlist_names_by_master_path: Mapping[Path, str] | None = None,
    publisher_config: PublisherConfig | None = None,
    debug_log: DebugLog | None = None,
    spotify_client: SpotifyPlaylistPlanningClient | None = None,
    *,
    allow_partial: bool = False,
) -> SpotifyPublishSummary:
    continuous = getattr(args, "continuous", False)
    request_interval_seconds = validate_continuous_publisher_args(args)
    if playlist_master_paths is not None:
        selected_master_paths: tuple[Path, ...] | None = tuple(playlist_master_paths)
    elif args.playlists:
        selected_master_paths = resolve_playlist_master_paths(
            args.playlist_output_dir,
            args.playlists,
            allow_all_selector=False,
        )
    else:
        selected_master_paths = None
    if continuous:
        selected_master_paths = tuple(path.resolve() for path in (
            selected_master_paths if selected_master_paths is not None else resolve_playlist_master_paths(args.playlist_output_dir, None, allow_all_selector=False)
        ))
    if debug_log:
        if selected_master_paths is not None:
            debug_log(f"resolved_playlist_masters count={len(selected_master_paths)}")
        debug_log("loading_spotify_settings")
    settings = load_spotify_settings(args.env_file, token_cache_path=args.token_cache)
    resolved_publisher_config = publisher_config or load_or_create_publisher_config(args.publisher_config)
    if debug_log:
        debug_log("spotify_settings_loaded")
        debug_log("publisher_config_loaded")
        debug_log("getting_spotify_access_token")
    startup_refresh_count = 0
    def count_startup_refresh() -> None:
        nonlocal startup_refresh_count
        startup_refresh_count += 1
    access_token = (get_access_token_for_run(settings, force_reauthorize=args.reauthorize, on_refresh=count_startup_refresh)
                    if continuous else args.access_token or get_access_token_for_run(settings, force_reauthorize=args.reauthorize))
    if debug_log:
        debug_log("spotify_access_token_ready")
    progress_label = "Reconciling Spotify playlists" if args.apply else "Planning Spotify playlists"
    progress = ProgressReporter(label=progress_label, unit="rows") if getattr(args, "progress", False) else None
    client = spotify_client if spotify_client is not None else SpotifyClient(debug_log=debug_log)
    spotify_session: SpotifySession | None = None
    if isinstance(client, SpotifyClient) and args.access_token:
        client.token_provider = None
    if isinstance(client, SpotifyClient) and not args.access_token:
        token = load_existing_token(settings)
        if token is None or token.access_token != access_token:
            raise SpotifyAuthenticationError("Authorized Spotify token was not saved; reauthorize before restarting.")
        spotify_session = SpotifySession(settings, token, DEFAULT_AUTHORIZE_SCOPES)
        spotify_session.refresh_count = startup_refresh_count
        client.token_provider = spotify_session
    request_control = client.request_control if isinstance(client, SpotifyClient) else None
    if continuous and request_control is None:
        request_control = SpotifyRequestControl(request_interval_seconds, continuous=True)
    if request_control is not None:
        request_control.minimum_interval_seconds = request_interval_seconds
        request_control.base_interval_seconds = request_interval_seconds
        request_control.continuous = continuous
        request_control.request_count = 0
        request_control.rate_limit_count = 0
        request_control.quota_count = 0
        request_control.wait_seconds = 0.0
        request_control.reset_fallback_after_progress()
    invocation = SpotifyPublishInvocation(request_control, spotify_session) if continuous and request_control else None
    completed_album_attempts: set[SpotifyAlbumAttemptKey] | None = set() if continuous else None
    try:
        discogs_tracklists = load_tracklist_cache(getattr(args, "tracklist_cache", DEFAULT_TRACKLIST_CACHE_PATH))
    except (OSError, ValueError) as error:
        emit_info(print, f"Discogs tracklist evidence unavailable for spelling recovery: {error}")
        discogs_tracklists = {}
    while True:
        try:
            summary = publish_spotify_playlists(
                playlist_output_directory=args.playlist_output_dir,
                report_path=args.report,
                spotify_client=client,
                request_control=request_control if isinstance(client, SpotifyClient) else None,
                spotify_session=spotify_session,
                invocation=invocation,
                completed_album_attempts=completed_album_attempts,
                discogs_tracklists=discogs_tracklists,
                access_token=access_token,
                search_limit=args.search_limit,
                progress=progress,
                playlist_master_paths=selected_master_paths,
                playlist_names_by_master_path=playlist_names_by_master_path,
                debug_log=debug_log,
                match_cache_path=args.match_cache,
                publish_state_cache_path=args.publish_state_cache,
                publisher_config=resolved_publisher_config,
                apply=args.apply,
                publisher_sync_mode=args.publisher_sync_mode,
                info_log=None if continuous else print,
                refresh_match_cache=args.refresh_match_cache,
                max_new_searches_per_run=args.max_new_searches_per_run,
                allow_partial=allow_partial,
            )
        except SpotifyRateLimitPauseError as pause:
            if invocation is None or request_control is None:
                raise
            paused_summary = invocation.latest_summary
            if paused_summary is None:
                raise SpotifyApiError("Spotify pause had no saved report; restart after resolving persistence") from None
            description = request_control.pause_description(pause.info)
            resumable = request_control.pause_delay_seconds(pause.info) is not None
            paused_summary = invocation_summary(replace(
                paused_summary, run_state="failed" if pause.checkpoint_failed else "waiting" if resumable else "needs_action",
                pause_reason=description, resume_at=request_control.resume_at(pause.info),
            ), invocation)
            try:
                write_publish_report(args.report, paused_summary)
            except (Exception, KeyboardInterrupt) as error:
                try:
                    print(description + "; pause report write failed", file=sys.stderr)
                except (Exception, KeyboardInterrupt):
                    pass
                if isinstance(error, KeyboardInterrupt):
                    raise
                raise SpotifyApiError("Spotify pause report could not be saved; " + description) from None
            if pause.checkpoint_failed or not resumable:
                print(description, file=sys.stderr)
                raise SpotifyApiError("Spotify pause checkpoint failed; restart after repairing persistence" if pause.checkpoint_failed else description) from None
            try:
                request_control.wait_for_pause(pause.info)
            except KeyboardInterrupt as error:
                interrupted = invocation_summary(replace(paused_summary, run_state="interrupted", run_status="interrupted during Spotify cooldown"), invocation)
                diagnostic = "Interrupted: " + description
                try:
                    write_publish_report(args.report, interrupted)
                except (Exception, KeyboardInterrupt):
                    error.args = (f"{error}; interrupted report write failed",)
                    diagnostic += "; interrupted report write failed; prior waiting report retains cooldown"
                try:
                    print(diagnostic, file=sys.stderr)
                except (Exception, KeyboardInterrupt):
                    pass  # A broken diagnostic stream must not replace Ctrl-C.
                raise
            if paused_summary.resume_progress_made:
                request_control.reset_fallback_after_progress()
            continue
        except SpotifyAuthenticationError:
            if spotify_session is not None:
                print(f"Token refresh attempts: {spotify_session.refresh_count}", file=sys.stderr)
            raise
        if invocation is None:
            return summary
        invocation.completed_pass_count += 1
        summary = invocation_summary(summary, invocation)
        if summary.error_count or (summary.stop_reason == "search_budget" and not summary.resume_progress_made):
            reason = "Spotify processing encountered search errors" if summary.error_count else "Spotify search budget made no retained progress; review inputs and cache before restarting"
            summary = invocation_summary(replace(summary, run_state="failed", run_status=reason), invocation)
            write_publish_report(args.report, summary)
            raise SpotifyApiError(reason)
        if summary.stop_reason == "complete":
            status = "processing complete; matches need review" if summary.ambiguous_count or summary.unmatched_count else "complete"
            summary = invocation_summary(replace(summary, run_state="complete", run_status=status), invocation)
            write_publish_report(args.report, summary)
            return summary
        write_publish_report(args.report, summary)
        invocation.request_control.reset_fallback_after_progress()


def print_summary(summary: SpotifyPublishSummary) -> None:
    request_count = getattr(summary, "request_count", None)
    token_refresh_count = getattr(summary, "token_refresh_count", None)
    print_cli_summary(
        files=[
            f"Report: {summary.report_path}",
            f"Run state: {getattr(summary, 'run_state', 'complete')}",
            f"Run status: {getattr(summary, 'run_status', 'complete')}",
            *([f"Invocation 429 responses: {summary.rate_limit_count if summary.rate_limit_count is not None else 'unavailable'}",
               f"Invocation quota responses: {summary.quota_count if summary.quota_count is not None else 'unavailable'}",
               f"Invocation completed passes: {summary.completed_pass_count}",
               f"Invocation cooldown wait seconds: {summary.wait_seconds:g}"] if getattr(summary, "wait_seconds", None) is not None else []),
        ],
        processed=[
            f"Tracks: {summary.track_count}",
            f"Cache hits: {summary.cache_hit_count}",
            f"Spotify searches: {summary.search_count}",
            f"Web API attempts: {request_count if request_count is not None else 'unavailable'}",
            f"Token refresh attempts: {token_refresh_count if token_refresh_count is not None else 'unavailable'}",
            f"Rows searched with ladder: {summary.searched_row_count}",
            f"Matched: {summary.matched_count}",
            f"Already present: {summary.already_present_count}",
            f"Would add: {summary.would_add_count}",
            f"Added: {summary.added_count}",
            f"Would include in replacement: {summary.would_include_count}",
            f"Included in replacement: {summary.included_count}",
            f"Duplicate source tracks skipped: {summary.duplicate_in_source_count}",
            f"Ambiguous: {summary.ambiguous_count}",
            f"Unmatched: {summary.unmatched_count}",
            f"Search errors: {summary.error_count}",
        ],
    )


def main(argv: Sequence[str] | None = None) -> int:
    args: argparse.Namespace | None = None
    try:
        args = parse_args(argv)
        debug_log = build_debug_logger(args.debug_log)
        if debug_log:
            debug_log("start spotify_publish")
            debug_log(
                f"parsed_args playlist_selectors={len(args.playlists or ())} search_limit={args.search_limit} "
                f"max_new_searches_per_run={args.max_new_searches_per_run} "
                f"progress={args.progress} apply={args.apply} sync_mode={args.publisher_sync_mode} "
                f"refresh_match_cache={args.refresh_match_cache}"
            )
        summary = run_spotify_publish_from_args(args, debug_log=debug_log)
        if debug_log:
            debug_log(
                "completed "
                f"track_count={summary.track_count} matched={summary.matched_count} cache_hits={summary.cache_hit_count} "
                f"searches={summary.search_count} already_present={summary.already_present_count} "
                f"would_add={summary.would_add_count} added={summary.added_count} "
                f"ambiguous={summary.ambiguous_count} unmatched={summary.unmatched_count} errors={summary.error_count}"
            )
    except KeyboardInterrupt as error:
        print("Spotify publishing interrupted; local progress was saved where possible.", file=sys.stderr)
        if error.args:
            print("Local persistence or cleanup may be incomplete; inspect the retained report and caches.", file=sys.stderr)
        if args is not None and args.report.exists():
            print(f"Spotify publish report: {args.report}", file=sys.stderr)
        return 130
    except (*EXPECTED_CLI_ERRORS, SpotifyApiError) as error:
        print_cli_error(error)
        rate_limit_stop = isinstance(error, (SpotifyAuthenticationError, SpotifyRateLimitDeferredError, SpotifyRateLimitRetriesExhaustedError)) or (args is not None and getattr(args, "continuous", False))
        if rate_limit_stop and args is not None and args.report.exists():
            print(f"Spotify publish report: {args.report}", file=sys.stderr)
        return 1
    print_summary(summary)
    return 0


def get_access_token_for_run(settings, force_reauthorize: bool = False, on_refresh: Callable[[], None] | None = None) -> str:
    if force_reauthorize:
        return authorize_spotify_interactively(settings).access_token
    if on_refresh is not None:
        return get_spotify_access_token(settings=settings, required_scopes=DEFAULT_AUTHORIZE_SCOPES, on_refresh=on_refresh)
    return get_spotify_access_token(
        settings=settings,
        required_scopes=DEFAULT_AUTHORIZE_SCOPES,
    )


if __name__ == "__main__":
    raise SystemExit(main())
