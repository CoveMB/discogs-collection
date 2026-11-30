"""Validated Spotify album matching for Discogs release track groups."""

from __future__ import annotations

import re

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

from discogs_tracklists import ReleaseTracklistLookup

from publishers.spotify.matching import (
    CATALOGUE_SPELLING_STRATEGY,
    catalogue_spelling_strategy,
    complete_credit_keys,
    composer_prefix_candidates,
    credited_composer,
    exact_title_and_full_credits,
    has_legacy_loss,
    normalized_nonempty_music_values_match,
    MATCHED,
    SPOTIFY_TRACK_SEARCH_QUERY_CHARACTER_LIMIT,
    PlaylistTrack,
    SpotifyTrackCandidate,
    TrackMatchDecision,
    deduplicate_spotify_track_candidates,
    music_values_match_only_after_alphanumeric_spacing,
    normalize_alphanumeric_spacing,
    normalize_music_text,
    normalize_recording_evidence_text,
    normalized_candidate_artist_set,
    normalized_source_artist_set,
    quote_search_filter_value,
    split_source_artist_names,
    spotify_track_uri_is_structurally_valid,
    source_credit_names,
    trailing_performer_credit,
)
from publishers.spotify.spelling import conjunction_difference, spelling_difference


MINIMUM_RELEASE_TRACKS_FOR_ALBUM_LOOKUP = 3
MAXIMUM_EXACT_ALBUM_CANDIDATES_TO_FETCH = 5
MAXIMUM_POSITIONAL_GAP_TRACKS = 3
ALBUM_EXACT_TRACK_MATCH_STRATEGY = "exact_track_in_validated_album"
ALBUM_ALPHANUMERIC_SPACING_MATCH_STRATEGY = (
    "exact_track_in_alphanumeric_spacing_validated_album"
)
ALBUM_POSITION_MATCH_STRATEGY = "validated_album_position"
ALBUM_JOINED_CREDIT_MATCH_STRATEGY = "album_joined_credit"
ALBUM_EXACT_TRACK_MATCH_REASON = "track matched exactly within a validated Spotify album"
ALBUM_ALPHANUMERIC_SPACING_MATCH_REASON = (
    f"{ALBUM_EXACT_TRACK_MATCH_REASON} after normalizing letter-number spacing"
)
ALBUM_POSITION_MATCH_REASON = "track matched by position within a validated Spotify album sequence"
TRACK_CANDIDATE_ALBUM_EXACT_MATCH_STRATEGY = "exact_track_in_track_candidate_album"
TRACK_CANDIDATE_ALBUM_ALPHANUMERIC_MATCH_STRATEGY = (
    "exact_track_in_alphanumeric_spacing_track_candidate_album"
)
TRACK_CANDIDATE_ALBUM_POSITION_MATCH_STRATEGY = "position_in_track_candidate_album"
TRACK_CANDIDATE_ALBUM_REASON_SUFFIX = "album recovered from cached track-search candidates"


@dataclass(frozen=True)
class SpotifyAlbumCandidate:
    album_id: str
    uri: str
    name: str
    artists: tuple[str, ...]
    total_tracks: int
    artist_credits_complete: bool = True
    has_complete_album_metadata: bool = True


@dataclass(frozen=True)
class SpotifyAlbumTrack:
    uri: str
    name: str
    artists: tuple[str, ...]
    disc_number: int
    track_number: int
    is_playable: bool | None = None
    artist_credits_complete: bool = True


@dataclass(frozen=True)
class SpotifyAlbumValidationDiagnostic:
    album_id: str
    album_name: str
    source_track_count: int
    spotify_track_count: int
    exact_anchor_count: int
    title_anchor_count: int
    artist_only_source_track_count: int
    anchor_order_is_valid: bool
    unequal_gap_count: int
    oversized_gap_count: int
    positional_artist_mismatch_count: int
    unusable_spotify_track_count: int
    incomplete_artist_credit_track_count: int = 0


@dataclass(frozen=True)
class _AlbumAssessment:
    album: SpotifyAlbumCandidate
    spotify_tracks: tuple[SpotifyAlbumTrack, ...]
    diagnostic: SpotifyAlbumValidationDiagnostic
    decisions: tuple[TrackMatchDecision, ...]


SpotifyAlbumPosition = tuple[PlaylistTrack, SpotifyTrackCandidate]


@dataclass(frozen=True)
class SpotifyReleaseAlbumMatchResult:
    decisions: tuple[TrackMatchDecision, ...]
    search_count: int
    diagnostic: str = ""
    validation_diagnostics: tuple[SpotifyAlbumValidationDiagnostic, ...] = ()
    used_fallback_track_candidates: bool = False
    aligned_album_positions: tuple[SpotifyAlbumPosition, ...] = ()
    strict_spelling_positions: tuple[SpotifyAlbumPosition, ...] = ()
    confirmed_listing: tuple[SpotifyTrackCandidate, ...] = ()


@dataclass(frozen=True)
class _PressingProof:
    decisions: tuple[TrackMatchDecision, ...] = ()
    spelling_positions: tuple[SpotifyAlbumPosition, ...] = ()
    diagnostic: str = ""
    confirmed_listing: tuple[SpotifyTrackCandidate, ...] = ()


@runtime_checkable
class SpotifyAlbumLookupClient(Protocol):
    def search_albums(
        self,
        access_token: str,
        query: str,
        limit: int = 10,
    ) -> tuple[SpotifyAlbumCandidate, ...]: ...

    def get_album_tracks(
        self,
        access_token: str,
        album_id: str,
    ) -> tuple[SpotifyAlbumTrack, ...]: ...


@runtime_checkable
class _SpotifyAlbumCoverageClient(Protocol):
    def search_albums_with_coverage(
        self, access_token: str, query: str, limit: int = 10,
    ) -> tuple[tuple[SpotifyAlbumCandidate, ...], bool]: ...

    def get_album_tracks_with_coverage(
        self, access_token: str, album_id: str,
    ) -> tuple[tuple[SpotifyAlbumTrack, ...], bool]: ...


@runtime_checkable
class _AlbumSearchPageClient(Protocol):
    def search_albums_with_page_evidence(
        self, access_token: str, query: str, limit: int = 10,
    ) -> tuple[tuple[SpotifyAlbumCandidate, ...], str]: ...


def build_spotify_album_search_query(album_name: str, *, artist_name: str = "") -> str:
    clean_album_name = quote_search_filter_value(album_name)
    if not clean_album_name:
        return ""
    album_query = f'album:"{clean_album_name}"'
    clean_artist_name = quote_search_filter_value(artist_name)
    if not clean_artist_name:
        return album_query
    query = f'{album_query} artist:"{clean_artist_name}"'
    return query if len(query) <= SPOTIFY_TRACK_SEARCH_QUERY_CHARACTER_LIMIT else ""


def release_is_eligible_for_album_lookup(source_tracks: Sequence[PlaylistTrack]) -> bool:
    if len(source_tracks) < MINIMUM_RELEASE_TRACKS_FOR_ALBUM_LOOKUP:
        return False
    first_track = source_tracks[0]
    release_id = first_track.release_id.strip()
    normalized_album_name = normalize_music_text(first_track.album_name)
    if not release_id or not normalized_album_name:
        return False
    return all(
        track.release_id.strip() == release_id
        and normalize_music_text(track.album_name) == normalized_album_name
        for track in source_tracks
    )


def resolve_release_with_album(
    source_tracks: Sequence[PlaylistTrack],
    spotify_client: SpotifyAlbumLookupClient,
    access_token: str,
    search_limit: int = 10,
    fallback_track_candidates: Sequence[SpotifyTrackCandidate] = (),
    source_tracklist: ReleaseTracklistLookup | None = None,
    *,
    on_search: Callable[[], None] | None = None,
) -> SpotifyReleaseAlbumMatchResult:
    source_tracks = tuple(source_tracks)
    if not release_is_eligible_for_album_lookup(source_tracks):
        return SpotifyReleaseAlbumMatchResult(
            decisions=(),
            search_count=0,
            diagnostic="release did not meet album lookup requirements",
        )

    album_search_query = build_spotify_album_search_query(source_tracks[0].album_name)
    source_pressing = (
        source_tracklist
        if source_tracklist is not None and complete_source_tracklist_matches(source_tracks, source_tracklist)
        else None
    )
    coverage_client = (
        spotify_client
        if source_pressing is not None and isinstance(spotify_client, _SpotifyAlbumCoverageClient)
        else None
    )
    search_count = 0
    listings: dict[str, tuple[tuple[SpotifyAlbumTrack, ...], bool]] = {}

    def search(query: str) -> tuple[tuple[SpotifyAlbumCandidate, ...], str]:
        nonlocal search_count
        if on_search is not None:
            on_search()
        search_count += 1
        if coverage_client is not None:
            if isinstance(coverage_client, _AlbumSearchPageClient):
                return coverage_client.search_albums_with_page_evidence(access_token, query, search_limit)
            albums, complete = coverage_client.search_albums_with_coverage(access_token, query, search_limit)
            return albums, "complete" if complete else "invalid"
        return spotify_client.search_albums(access_token=access_token, query=query, limit=search_limit), "invalid"

    def listing(album_id: str) -> tuple[tuple[SpotifyAlbumTrack, ...], bool]:
        if album_id not in listings:
            listings[album_id] = (
                coverage_client.get_album_tracks_with_coverage(access_token, album_id)
                if coverage_client is not None
                else (spotify_client.get_album_tracks(access_token=access_token, album_id=album_id), False)
            )
        return listings[album_id]

    broad_candidates, broad_coverage = search(album_search_query)
    focused_candidates: tuple[SpotifyAlbumCandidate, ...] = ()
    proof = _PressingProof()
    if coverage_client is not None and source_pressing is not None:
        release_credits = complete_credit_keys(source_credit_names(source_pressing.artist_name))
        joined_credits = _joined_artist_credits(source_pressing.artist_name)
        album_title = normalize_recording_evidence_text(source_pressing.album_name)
        if release_credits and album_title:
            proof_query = album_search_query
            search_complete = broad_coverage == "complete"
            if not search_complete or not any(
                normalize_recording_evidence_text(album.name) == album_title
                and album.total_tracks == len(source_tracks)
                and _album_credit_is_compatible(album, release_credits, joined_credits)
                for album in broad_candidates
            ):
                discovery_artist = (
                    source_pressing.artist_name.split(" & ", maxsplit=1)[0]
                    if joined_credits else source_pressing.artist_name
                )
                focused_query = build_spotify_album_search_query(source_pressing.album_name, artist_name=discovery_artist)
                if focused_query and focused_query != album_search_query:
                    focused_candidates, focused_coverage = search(focused_query)
                    search_complete = broad_coverage in {"complete", "truncated"} and focused_coverage == "complete"
                    proof_query = focused_query
            if search_complete:
                proof = _prove_complete_pressing(
                    source_tracks, album_title, release_credits, joined_credits,
                    (*broad_candidates, *focused_candidates), fallback_track_candidates, listing, proof_query,
                )
            else:
                proof = _PressingProof(diagnostic="Spotify album search coverage was incomplete")

    if proof.decisions:
        return SpotifyReleaseAlbumMatchResult(decisions=proof.decisions, search_count=search_count)

    legacy_result = _resolve_ordinary_album_matches(
        source_tracks, broad_candidates, album_search_query, search_count, fallback_track_candidates, source_pressing,
        listing, set(listings), focused_candidates,
    )
    diagnostic = legacy_result.diagnostic
    if diagnostic and proof.diagnostic:
        diagnostic = f"{diagnostic}. {proof.diagnostic}"
    return replace(legacy_result, strict_spelling_positions=proof.spelling_positions,
                   confirmed_listing=proof.confirmed_listing, diagnostic=diagnostic)


def _resolve_ordinary_album_matches(
    source_tracks: Sequence[PlaylistTrack],
    candidates: Sequence[SpotifyAlbumCandidate],
    album_search_query: str,
    search_count: int,
    fallback_track_candidates: Sequence[SpotifyTrackCandidate],
    source_pressing: ReleaseTracklistLookup | None,
    listing: Callable[[str], tuple[tuple[SpotifyAlbumTrack, ...], bool]],
    previously_fetched_ids: set[str],
    focused_candidates: Sequence[SpotifyAlbumCandidate],
) -> SpotifyReleaseAlbumMatchResult:
    normalized_source_album_name = normalize_alphanumeric_spacing(source_tracks[0].album_name)
    observations = _album_observations_by_id((*candidates, *focused_candidates))
    conflicting_ids = {album_id for album_id, variants in observations.items() if _album_observations_conflict(variants)}
    fallback_track_candidates = tuple(candidate for candidate in fallback_track_candidates
                                      if candidate.album_id not in conflicting_ids)

    def matches_album_title(candidate: SpotifyAlbumCandidate) -> bool:
        return bool(candidate.album_id and candidate.album_id not in conflicting_ids
                    and normalize_alphanumeric_spacing(candidate.name) == normalized_source_album_name)

    exact_album_candidates_by_id: dict[str, SpotifyAlbumCandidate] = {}
    for candidate in candidates:
        if matches_album_title(candidate):
            exact_album_candidates_by_id.setdefault(candidate.album_id, candidate)
    focused_only_ids = {candidate.album_id for candidate in focused_candidates} - exact_album_candidates_by_id.keys()
    focused_only_by_id: dict[str, SpotifyAlbumCandidate] = {}
    for candidate in focused_candidates:
        if candidate.album_id in focused_only_ids and candidate.has_complete_album_metadata and matches_album_title(candidate):
            focused_only_by_id.setdefault(candidate.album_id, candidate)
    exact_album_candidates = tuple(exact_album_candidates_by_id.values())
    candidates_came_from_track_search = False
    if not exact_album_candidates:
        exact_album_candidates = album_candidates_from_track_candidates(
            source_tracks=source_tracks,
            track_candidates=deduplicate_spotify_track_candidates(tuple(fallback_track_candidates)),
        )
        if not exact_album_candidates:
            # Alternate hints can trigger the direct search and need a receipt for this completed check.
            return SpotifyReleaseAlbumMatchResult(
                decisions=(),
                search_count=search_count,
                diagnostic=("Spotify returned conflicting album metadata" if conflicting_ids
                            else "Spotify returned no album candidate with a matching title"),
                used_fallback_track_candidates=bool(
                    album_candidates_from_track_candidates(source_tracks, fallback_track_candidates)
                ),
            )
        candidates_came_from_track_search = True
    direct_fetch_ids = previously_fetched_ids | {album.album_id for album in exact_album_candidates}
    if len(direct_fetch_ids) > MAXIMUM_EXACT_ALBUM_CANDIDATES_TO_FETCH:
        return SpotifyReleaseAlbumMatchResult(
            decisions=(),
            search_count=search_count,
            diagnostic=(
                f"Spotify returned {len(direct_fetch_ids)} album candidates with a matching title; "
                f"the safe maximum is {MAXIMUM_EXACT_ALBUM_CANDIDATES_TO_FETCH}"
            ),
            used_fallback_track_candidates=candidates_came_from_track_search,
        )

    def assess_album(album: SpotifyAlbumCandidate) -> _AlbumAssessment:
        spotify_tracks, _ = listing(album.album_id)
        decisions = match_release_tracks_to_album(source_tracks, album, spotify_tracks, album_search_query)
        if album.album_id in focused_only_ids:
            decisions = tuple(
                decision for decision in decisions if decision.match_strategy != ALBUM_POSITION_MATCH_STRATEGY
            )
        return _AlbumAssessment(album, spotify_tracks, analyze_album_sequence(source_tracks, album, spotify_tracks),
                                decisions)

    assessments = tuple(assess_album(album) for album in exact_album_candidates)
    checking_cached_after_direct_rejection = False
    if exact_album_candidates_by_id and not any(assessment.decisions for assessment in assessments):
        cached_candidates = album_candidates_from_track_candidates(source_tracks, fallback_track_candidates)
        checking_cached_after_direct_rejection = bool(cached_candidates)
        candidates_came_from_track_search = checking_cached_after_direct_rejection
        remaining_candidates = tuple(
            album for album in cached_candidates if album.album_id not in exact_album_candidates_by_id
        )
        candidate_count = len(direct_fetch_ids | {album.album_id for album in remaining_candidates})
        if candidate_count > MAXIMUM_EXACT_ALBUM_CANDIDATES_TO_FETCH:
            return SpotifyReleaseAlbumMatchResult(
                decisions=(),
                search_count=search_count,
                diagnostic=(
                    f"Direct and cached matching-title Spotify album candidates total {candidate_count}. "
                    f"The safe maximum is {MAXIMUM_EXACT_ALBUM_CANDIDATES_TO_FETCH}, so no cached album was fetched."
                ),
                validation_diagnostics=tuple(assessment.diagnostic for assessment in assessments),
                used_fallback_track_candidates=True,
            )
        assessments += tuple(assess_album(album) for album in remaining_candidates)

    validated_matches = [assessment for assessment in assessments if assessment.decisions]
    focused_rivals: tuple[_AlbumAssessment, ...] = ()
    if len(validated_matches) == 1:
        # Focused-only results can veto an ordinary match based on their exact tracks.
        checked_ids = {assessment.album.album_id for assessment in assessments}
        rival_ids = focused_only_by_id.keys() - checked_ids
        if len(previously_fetched_ids | checked_ids | rival_ids) > MAXIMUM_EXACT_ALBUM_CANDIDATES_TO_FETCH:
            return SpotifyReleaseAlbumMatchResult(
                decisions=(), search_count=search_count,
                diagnostic="The five-album fetch limit prevented checking all matching-title Spotify editions",
                validation_diagnostics=tuple(assessment.diagnostic for assessment in assessments),
                used_fallback_track_candidates=candidates_came_from_track_search,
            )
        focused_rivals = tuple(
            assess_album(album) for album_id, album in focused_only_by_id.items() if album_id in rival_ids
        )
    validation_diagnostics = tuple(assessment.diagnostic for assessment in (*assessments, *focused_rivals))
    competing_matches = [assessment for assessment in focused_rivals if assessment.decisions]
    validated_matches.extend(competing_matches)
    decisions = choose_validated_album_match(tuple(assessment.decisions for assessment in validated_matches))
    if not validated_matches:
        diagnostic = (
            "matching-title Spotify albums failed sequence validation: "
            f"{format_album_validation_diagnostics(validation_diagnostics)}"
        )
    elif len(validated_matches) > 1:
        diagnostic = (
            f"{len(validated_matches)} Spotify album editions passed sequence validation, so none was selected; "
            f"validation details: {format_album_validation_diagnostics(validation_diagnostics)}"
        )
    elif checking_cached_after_direct_rejection and not _has_complete_ordered_recording_evidence(
        source_tracks, validated_matches[0], candidates, fallback_track_candidates,
    ):
        decisions = ()
        diagnostic = (
            "cached Spotify album failed complete ordered recording identity validation. "
            f"Fetched album details follow. {format_album_validation_diagnostics(validation_diagnostics)}"
        )
    elif len(decisions) < len(source_tracks):
        diagnostic = (
            f"validated Spotify album resolved {len(decisions)} of {len(source_tracks)} release tracks; "
            f"validation details: {format_album_validation_diagnostic(validated_matches[0].diagnostic)}"
        )
    else:
        diagnostic = ""
    if diagnostic and conflicting_ids:
        diagnostic += ". Spotify returned conflicting album metadata"
    if candidates_came_from_track_search:
        decisions = mark_track_candidate_album_decisions(
            decisions, strict_album_recovery=checking_cached_after_direct_rejection,
        )
    aligned_album_positions = ()
    if source_pressing is not None and not competing_matches:
        aligned_album_positions = tuple(
            position
            for assessment in assessments
            for position in independently_aligned_spelling_positions(
                source_tracks, assessment.album, assessment.spotify_tracks,
            )
        ) + independently_aligned_composer_positions(source_tracks, source_pressing.artist_name, assessments)
    return SpotifyReleaseAlbumMatchResult(
        decisions=decisions,
        search_count=search_count,
        diagnostic=diagnostic,
        validation_diagnostics=validation_diagnostics,
        used_fallback_track_candidates=candidates_came_from_track_search,
        aligned_album_positions=aligned_album_positions,
    )


def _ordered_credit_keys(names: Sequence[str]) -> tuple[str, ...]:
    return tuple(normalize_recording_evidence_text(name) for name in names)


def _joined_artist_credits(source_artist: str) -> tuple[str, ...]:
    # Discogs flattened exactly two artists into one literal ampersand credit.
    parts = _ordered_credit_keys(re.split(r"(?<= )&(?= )", source_artist))
    return parts if len(parts) == 2 and all(parts) and parts[0] != parts[1] else ()


def _album_credit_is_compatible(
    album: SpotifyAlbumCandidate, release_credits: tuple[str, ...], joined_credits: tuple[str, ...],
) -> bool:
    return album.has_complete_album_metadata and album.artist_credits_complete and (
        complete_credit_keys(album.artists) == release_credits
        or bool(joined_credits) and _ordered_credit_keys(album.artists) == joined_credits
    )


def _album_observations_by_id(albums: Sequence[SpotifyAlbumCandidate]) -> dict[str, list[SpotifyAlbumCandidate]]:
    by_id: dict[str, list[SpotifyAlbumCandidate]] = {}
    for album in albums:
        if album.album_id:
            by_id.setdefault(album.album_id, []).append(album)
    return by_id


def _album_observations_conflict(variants: Sequence[SpotifyAlbumCandidate]) -> bool:
    known_metadata = {
        (normalize_recording_evidence_text(album.name), album.total_tracks, album.uri)
        for album in variants if album.has_complete_album_metadata
    }
    known_credits = {
        _ordered_credit_keys(album.artists)
        for album in variants
        if album.has_complete_album_metadata and album.artist_credits_complete and album.artists
    }
    return len(known_metadata) > 1 or len(known_credits) > 1


def _pressing_album_candidates(
    album_title: str,
    release_credits: tuple[str, ...],
    joined_credits: tuple[str, ...],
    albums: Sequence[SpotifyAlbumCandidate],
    track_hints: Sequence[SpotifyTrackCandidate],
) -> tuple[tuple[SpotifyAlbumCandidate, ...], str]:
    by_id = _album_observations_by_id(albums)
    matching_albums = [
        album for album in albums if normalize_recording_evidence_text(album.name) in {"", album_title}
    ]
    if any(not album.album_id or not album.name.strip() or not album.has_complete_album_metadata
           for album in matching_albums):
        return (), "Spotify returned incomplete album metadata in the matching-title results"
    possible_ids = dict.fromkeys(
        [album.album_id for album in matching_albums]
        + [hint.album_id for hint in track_hints
           if hint.album_id and normalize_recording_evidence_text(hint.album_name) == album_title]
    )
    plausible: list[SpotifyAlbumCandidate] = []
    for album_id in possible_ids:
        variants = by_id.get(album_id, [])
        # Track hints identify albums to consider. They contain track-level credits and no declared album count.
        if not variants:
            return (), "a cached matching-title album has no authoritative album metadata"
        if any(not album.has_complete_album_metadata for album in variants):
            return (), "Spotify returned incomplete album metadata for one album ID"
        if all(
            album.artist_credits_complete and complete_credit_keys(album.artists)
            and not _album_credit_is_compatible(album, release_credits, joined_credits)
            for album in variants
        ):
            continue
        if _album_observations_conflict(variants):
            return (), "Spotify returned conflicting metadata for one album ID"
        album = variants[0]
        if (
            any(not _album_credit_is_compatible(variant, release_credits, joined_credits) for variant in variants)
            or normalize_recording_evidence_text(album.name) != album_title
            or album.total_tracks < 1 or album.uri != f"spotify:album:{album_id}"
        ):
            return (), "a plausible Spotify album has incomplete or inconsistent metadata"
        plausible.append(album)
    return tuple(plausible), ""


def _prove_complete_pressing(
    rows: Sequence[PlaylistTrack],
    album_title: str,
    release_credits: tuple[str, ...],
    joined_credits: tuple[str, ...],
    albums: Sequence[SpotifyAlbumCandidate],
    track_hints: Sequence[SpotifyTrackCandidate],
    listing: Callable[[str], tuple[tuple[SpotifyAlbumTrack, ...], bool]],
    search_query: str,
) -> _PressingProof:
    plausible, diagnostic = _pressing_album_candidates(album_title, release_credits, joined_credits, albums, track_hints)
    if diagnostic:
        return _PressingProof(diagnostic=diagnostic)
    if not plausible:
        return _PressingProof(diagnostic="Spotify found no matching-title album with compatible release credits")
    if len(plausible) > MAXIMUM_EXACT_ALBUM_CANDIDATES_TO_FETCH:
        return _PressingProof(diagnostic=f"{len(plausible)} plausible Spotify albums exceed the five-listing limit")

    joined_editions: list[tuple[SpotifyAlbumCandidate, tuple[SpotifyAlbumTrack, ...]]] = []
    spelling_editions: list[tuple[tuple[SpotifyAlbumPosition, ...], SpotifyAlbumCandidate, tuple[SpotifyAlbumTrack, ...]]] = []
    observed_albums_by_uri: dict[str, set[str]] = {}
    source_titles = tuple(normalize_recording_evidence_text(row.track_name) for row in rows)
    unique_source_titles = all(source_titles) and len(set(source_titles)) == len(source_titles)
    for album in plausible:
        tracks, complete = listing(album.album_id)
        if (
            not complete or len(tracks) != album.total_tracks or not _complete_ordered_album_tracks(tracks)
            or not all(complete_credit_keys(track.artists) for track in tracks)
            or len({track.uri for track in tracks}) != len(tracks)
        ):
            return _PressingProof(diagnostic=f"Spotify album {album.album_id} has an incomplete or inconsistent tracklist")
        for track in tracks:
            observed_albums_by_uri.setdefault(track.uri, set()).add(album.album_id)
        if len(tracks) != len(rows) or not unique_source_titles:
            continue
        spotify_titles = tuple(normalize_recording_evidence_text(track.name) for track in tracks)
        if len(set(spotify_titles)) != len(spotify_titles):
            continue
        album_credits = _ordered_credit_keys(album.artists)
        if (
            joined_credits and source_titles == spotify_titles
            and all(_joined_artist_credits(row.artist_name) == joined_credits for row in rows)
            and all(_ordered_credit_keys(track.artists) == album_credits for track in tracks)
        ):
            joined_editions.append((album, tracks))
        if complete_credit_keys(album.artists) == release_credits:
            positions = independently_aligned_spelling_positions(rows, album, tracks, strict=True)
            if positions:
                spelling_editions.append((positions, album, tracks))

    if len(joined_editions) > 1:
        return _PressingProof(diagnostic="multiple Spotify albums matched the complete joined-credit release")
    if joined_editions:
        album, tracks = joined_editions[0]
        if _ordered_credit_keys(album.artists) == joined_credits:
            if any(len(observed_albums_by_uri[track.uri]) != 1 for track in tracks):
                return _PressingProof(diagnostic="a joined-credit track URI appeared under different Spotify album IDs")
            return _PressingProof(decisions=tuple(
                album_track_match_decision(
                    row, track, album, search_query, ALBUM_JOINED_CREDIT_MATCH_STRATEGY,
                    "track title and joined credits matched at the source position on one complete Spotify album",
                )
                for row, track in zip(rows, tracks, strict=True)
            ))
    if len(spelling_editions) > 1:
        return _PressingProof(diagnostic="multiple Spotify albums supported the complete spelling alignment")
    if spelling_editions:
        aligned, album, tracks = spelling_editions[0]
        positions = tuple(
            (row, candidate) for row, candidate in aligned
            if normalize_recording_evidence_text(row.track_name) != normalize_recording_evidence_text(candidate.name)
            and len(observed_albums_by_uri[candidate.uri]) == 1
        )
        if positions:
            listing_evidence = tuple(
                SpotifyTrackCandidate(item.uri, item.name, item.artists, album.name, album.album_id,
                                      is_playable=item.is_playable) for item in tracks
            )
            return _PressingProof(spelling_positions=positions, confirmed_listing=listing_evidence)
    return _PressingProof(diagnostic="Spotify listings did not establish one complete ordered source match")


def complete_source_tracklist_matches(
    tracks: Sequence[PlaylistTrack], tracklist: ReleaseTracklistLookup,
) -> bool:
    positions = tuple(track.position for track in tracklist.tracks)
    return (
        not tracklist.notes and len(tracks) == len(positions) and all(positions)
        and len(set(positions)) == len(positions)
        and all(
            row.release_id == tracklist.release_id and row.track_number == str(index)
            and all(
                normalize_recording_evidence_text(left) == normalize_recording_evidence_text(right)
                for left, right in ((row.track_name, source.title), (row.artist_name, source.artist_name),
                                    (row.album_name, tracklist.album_name))
            )
            for index, (row, source) in enumerate(zip(tracks, tracklist.tracks), start=1)
        )
    )


def independently_aligned_composer_positions(
    source_tracks: Sequence[PlaylistTrack], source_album_artist: str, assessments: Sequence[_AlbumAssessment],
) -> tuple[tuple[PlaylistTrack, SpotifyTrackCandidate], ...]:
    release_credits = complete_credit_keys(source_credit_names(source_album_artist))
    if not release_credits:
        return ()
    observed: list[SpotifyTrackCandidate] = []
    aligned: list[tuple[tuple[PlaylistTrack, SpotifyTrackCandidate], ...]] = []
    for assessment in assessments:
        album = assessment.album
        hits = tuple(
            SpotifyTrackCandidate(track.uri, track.name, track.artists, album.name, album.album_id)
            for track in assessment.spotify_tracks
        )
        observed.extend(hits)
        if (
            len(hits) != len(source_tracks) or len(hits) != album.total_tracks
            or complete_credit_keys(album.artists) != release_credits
            or len({hit.uri for hit in hits}) != len(hits)
            or not _complete_ordered_album_tracks(assessment.spotify_tracks)
            or any(track.is_playable is False for track in assessment.spotify_tracks)
        ):
            continue

        pairs = tuple(zip(source_tracks, hits))
        composer = tuple((row, hit) for row, hit in pairs if composer_prefix_candidates(row, (hit,)))
        # A common composer alone cannot distinguish two performances of the complete work.
        has_credit_beyond_composer = any(
            set(release_credits).intersection(complete_credit_keys(source_credit_names(row.artist_name)))
            - {credited_composer(hit)}
            for row, hit in composer
        )
        if has_credit_beyond_composer and all(pair in composer or exact_title_and_full_credits(*pair) for pair in pairs):
            aligned.append(composer)
    if len(aligned) != 1:
        return ()
    return tuple(
        (row, hit) for row, hit in aligned[0]
        if {rival.uri for rival in composer_prefix_candidates(row, observed)} == {hit.uri}
        and not any(
            other.uri == hit.uri and other.recording_metadata() != hit.recording_metadata() for other in observed
        )
    )


def _complete_ordered_album_tracks(tracks: Sequence[SpotifyAlbumTrack]) -> bool:
    disc, number = 1, 0
    for track in tracks:
        position = (track.disc_number, track.track_number)
        if (
            position not in {(disc, number + 1), (disc + 1, 1)}
            or (number == 0 and position != (1, 1))
            or not track.artist_credits_complete or not track.name.strip()
            or not spotify_track_uri_is_structurally_valid(track.uri)
        ):
            return False
        disc, number = position
    return True


def independently_aligned_spelling_positions(
    source_tracks: Sequence[PlaylistTrack],
    album: SpotifyAlbumCandidate,
    spotify_tracks: Sequence[SpotifyAlbumTrack],
    *,
    strict: bool = False,
) -> tuple[SpotifyAlbumPosition, ...]:
    positions = tuple((track.disc_number, track.track_number) for track in spotify_tracks)
    if (
        len(source_tracks) != len(spotify_tracks) or len(spotify_tracks) != album.total_tracks
        or any(disc < 1 or number < 1 for disc, number in positions)
        or positions != tuple(sorted(set(positions)))
        or not normalized_nonempty_music_values_match(source_tracks[0].album_name, album.name)
    ):
        return ()

    source_titles = tuple(normalize_recording_evidence_text(track.track_name) for track in source_tracks)
    spotify_titles = tuple(normalize_recording_evidence_text(track.name) for track in spotify_tracks)
    source_counts, spotify_counts = Counter(source_titles), Counter(spotify_titles)
    source_credits = tuple(complete_credit_keys(source_credit_names(track.artist_name)) for track in source_tracks)
    spotify_credits = tuple(complete_credit_keys(track.artists) for track in spotify_tracks)
    if strict:
        spotify_index_by_title = {title: index for index, title in enumerate(spotify_titles)}
        if any(
            (offset := spotify_index_by_title.get(title)) is not None and offset != index
            and source_credits[index] and source_credits[index] == spotify_credits[offset]
            for index, title in enumerate(source_titles)
        ):
            return ()
    anchor_indices = [
        index for index, title in enumerate(source_titles)
        if title == spotify_titles[index] and source_counts[title] == spotify_counts[title] == 1
        and not re.fullmatch(r"(?:intro|outro|interlude|untitled|track)(?:[\s.#_-]*\d+)?", title)
        and any(character.isalpha() for character in title)
        and spotify_tracks[index].artist_credits_complete
        and (strict or spotify_album_track_is_usable(spotify_tracks[index]))
    ]
    aligned: list[SpotifyAlbumPosition] = []
    for index, (row, track) in enumerate(zip(source_tracks, spotify_tracks)):
        if not track.artist_credits_complete or (not strict and not spotify_album_track_is_usable(track)):
            continue
        candidate = SpotifyTrackCandidate(
            track.uri, track.name, track.artists, album.name, album.album_id,
            is_playable=track.is_playable if strict else None,
        )
        source, spotify = source_credits[index], spotify_credits[index]
        strategy = catalogue_spelling_strategy(row.track_name, source_credit_names(row.artist_name), candidate)
        if strict:
            # An aligned exact title can be a rival on a second independently supported edition.
            if not source or source != spotify or (
                source_titles[index] != spotify_titles[index] and strategy != CATALOGUE_SPELLING_STRATEGY
            ):
                continue
        elif strategy != CATALOGUE_SPELLING_STRATEGY:
            continue
        if sum(
            offset != index and bool(source_credits[offset]) and (
                source_credits[offset] == spotify_credits[offset] if source == spotify
                else (source_credits[offset], spotify_credits[offset]) == (source, spotify)
            )
            for offset in anchor_indices
        ) >= 2:
            aligned.append((row, candidate))
    return tuple(aligned)


def _has_complete_ordered_recording_evidence(
    source_tracks: Sequence[PlaylistTrack],
    assessment: _AlbumAssessment,
    direct_album_candidates: Sequence[SpotifyAlbumCandidate],
    fallback_track_candidates: Sequence[SpotifyTrackCandidate],
) -> bool:
    spotify_tracks = assessment.spotify_tracks
    if (
        len(spotify_tracks) != len(source_tracks)
        or assessment.diagnostic.exact_anchor_count != len(source_tracks)
        or not assessment.diagnostic.anchor_order_is_valid
        or assessment.diagnostic.incomplete_artist_credit_track_count
        or len({track.uri for track in spotify_tracks}) != len(spotify_tracks)
    ):
        return False

    album_id = assessment.album.album_id
    album_title = normalize_recording_evidence_text(assessment.album.name)
    observed_titles = (
        *(candidate.name for candidate in direct_album_candidates if candidate.album_id == album_id),
        *(candidate.album_name for candidate in fallback_track_candidates if candidate.album_id == album_id),
    )
    if not album_title or any(
        normalize_recording_evidence_text(title) != album_title for title in observed_titles if title.strip()
    ):
        return False
    return all(
        normalize_recording_evidence_text(source_track.album_name) == album_title
        and _track_recording_evidence_matches(source_track, spotify_track)
        for source_track, spotify_track in zip(source_tracks, spotify_tracks, strict=True)
    )


def _track_recording_evidence_matches(source_track: PlaylistTrack, spotify_track: SpotifyAlbumTrack) -> bool:
    source_title = normalize_recording_evidence_text(source_track.track_name)
    source_artist_names = split_source_artist_names(source_track.artist_name) or (source_track.artist_name,)
    source_artists = sorted(normalize_recording_evidence_text(artist) for artist in source_artist_names)
    spotify_artists = sorted(normalize_recording_evidence_text(artist) for artist in spotify_track.artists)
    return (
        spotify_track_uri_is_structurally_valid(spotify_track.uri)
        and bool(source_title)
        and normalize_recording_evidence_text(spotify_track.name) == source_title
        and all(source_artists)
        and spotify_artists == source_artists
    )


def album_candidates_from_track_candidates(
    source_tracks: Sequence[PlaylistTrack],
    track_candidates: Sequence[SpotifyTrackCandidate],
) -> tuple[SpotifyAlbumCandidate, ...]:
    source_tracks = tuple(source_tracks)
    if not source_tracks:
        return ()
    source_album = normalize_alphanumeric_spacing(source_tracks[0].album_name)
    candidates_by_album_id: dict[str, SpotifyAlbumCandidate] = {}
    for candidate in track_candidates:
        if (
            not candidate.album_id
            or not source_album
            or normalize_alphanumeric_spacing(candidate.album_name) != source_album
        ):
            continue
        candidates_by_album_id.setdefault(
            candidate.album_id,
            SpotifyAlbumCandidate(
                album_id=candidate.album_id,
                uri=f"spotify:album:{candidate.album_id}",
                name=candidate.album_name,
                artists=candidate.artists,
                total_tracks=0,
                has_complete_album_metadata=False,
            ),
        )
    return tuple(candidates_by_album_id.values())


def mark_track_candidate_album_decisions(
    decisions: Sequence[TrackMatchDecision],
    *,
    strict_album_recovery: bool = False,
) -> tuple[TrackMatchDecision, ...]:
    strategy_by_album_strategy = {
        ALBUM_EXACT_TRACK_MATCH_STRATEGY: TRACK_CANDIDATE_ALBUM_EXACT_MATCH_STRATEGY,
        ALBUM_ALPHANUMERIC_SPACING_MATCH_STRATEGY: TRACK_CANDIDATE_ALBUM_ALPHANUMERIC_MATCH_STRATEGY,
        ALBUM_POSITION_MATCH_STRATEGY: TRACK_CANDIDATE_ALBUM_POSITION_MATCH_STRATEGY,
    }
    return tuple(
        replace(
            decision,
            reason=f"{decision.reason}; {TRACK_CANDIDATE_ALBUM_REASON_SUFFIX}",
            match_strategy=strategy_by_album_strategy[decision.match_strategy],
            strict_album_recovery=strict_album_recovery,
        )
        for decision in decisions
    )


def analyze_album_sequence(
    source_tracks: Sequence[PlaylistTrack],
    album: SpotifyAlbumCandidate,
    spotify_tracks: Sequence[SpotifyAlbumTrack],
) -> SpotifyAlbumValidationDiagnostic:
    source_tracks = tuple(source_tracks)
    spotify_tracks = tuple(spotify_tracks)
    exact_anchors = exact_track_anchors(source_tracks, spotify_tracks)
    title_anchors = unique_title_anchors(source_tracks, spotify_tracks)
    exact_anchor_source_indices = {source_index for source_index, _spotify_index in exact_anchors}
    artist_only_source_track_count = sum(
        1
        for source_index, source_track in enumerate(source_tracks)
        if source_index not in exact_anchor_source_indices
        and any(
            spotify_album_track_is_usable(spotify_track)
            and full_artist_sets_are_equal(source_track.artist_name, spotify_track.artists)
            for spotify_track in spotify_tracks
        )
    )
    anchor_order_is_valid = anchors_are_monotonic(exact_anchors)
    unequal_gap_count = 0
    oversized_gap_count = 0
    positional_artist_mismatch_count = 0
    if anchor_order_is_valid:
        boundaries = (
            ((-1, -1),)
            + exact_anchors
            + ((len(source_tracks), len(spotify_tracks)),)
        )
        for (left_source, left_spotify), (right_source, right_spotify) in zip(
            boundaries,
            boundaries[1:],
        ):
            source_gap = tuple(range(left_source + 1, right_source))
            spotify_gap = tuple(range(left_spotify + 1, right_spotify))
            if len(source_gap) != len(spotify_gap):
                unequal_gap_count += 1
                continue
            if len(source_gap) > MAXIMUM_POSITIONAL_GAP_TRACKS:
                oversized_gap_count += 1
                continue
            positional_artist_mismatch_count += sum(
                1
                for source_index, spotify_index in zip(source_gap, spotify_gap)
                if spotify_album_track_is_usable(spotify_tracks[spotify_index])
                and not full_artist_sets_are_equal(
                    source_tracks[source_index].artist_name,
                    spotify_tracks[spotify_index].artists,
                )
            )
    return SpotifyAlbumValidationDiagnostic(
        album_id=album.album_id,
        album_name=album.name,
        source_track_count=len(source_tracks),
        spotify_track_count=len(spotify_tracks),
        exact_anchor_count=len(exact_anchors),
        title_anchor_count=len(title_anchors),
        artist_only_source_track_count=artist_only_source_track_count,
        anchor_order_is_valid=anchor_order_is_valid,
        unequal_gap_count=unequal_gap_count,
        oversized_gap_count=oversized_gap_count,
        positional_artist_mismatch_count=positional_artist_mismatch_count,
        unusable_spotify_track_count=sum(
            1 for track in spotify_tracks if not spotify_album_track_is_usable(track)
        ),
        incomplete_artist_credit_track_count=sum(not track.artist_credits_complete for track in spotify_tracks),
    )


def format_album_validation_diagnostics(
    diagnostics: Sequence[SpotifyAlbumValidationDiagnostic],
) -> str:
    return " | ".join(format_album_validation_diagnostic(diagnostic) for diagnostic in diagnostics)


def format_album_validation_diagnostic(
    diagnostic: SpotifyAlbumValidationDiagnostic,
) -> str:
    anchor_order = "valid" if diagnostic.anchor_order_is_valid else "conflicting"
    incomplete_artist_credits = (
        f". Spotify tracks with incomplete artist credits {diagnostic.incomplete_artist_credit_track_count}"
        if diagnostic.incomplete_artist_credit_track_count
        else ""
    )
    return (
        f"{diagnostic.album_id} ({diagnostic.album_name}): "
        f"source/Spotify tracks {diagnostic.source_track_count}/{diagnostic.spotify_track_count}; "
        f"exact title-and-artist anchors {diagnostic.exact_anchor_count}; "
        f"title anchors {diagnostic.title_anchor_count}; "
        f"artist-only source tracks {diagnostic.artist_only_source_track_count}; "
        f"anchor order {anchor_order}; unequal gaps {diagnostic.unequal_gap_count}; "
        f"oversized gaps {diagnostic.oversized_gap_count}; "
        f"positional artist mismatches {diagnostic.positional_artist_mismatch_count}; "
        f"unusable Spotify tracks {diagnostic.unusable_spotify_track_count}{incomplete_artist_credits}"
    )


def choose_validated_album_match(
    candidate_matches: Sequence[tuple[TrackMatchDecision, ...]],
) -> tuple[TrackMatchDecision, ...]:
    validated_matches = tuple(decisions for decisions in candidate_matches if decisions)
    return validated_matches[0] if len(validated_matches) == 1 else ()


def match_release_tracks_to_album(
    source_tracks: Sequence[PlaylistTrack],
    album: SpotifyAlbumCandidate,
    spotify_tracks: Sequence[SpotifyAlbumTrack],
    album_search_query: str,
) -> tuple[TrackMatchDecision, ...]:
    source_tracks = tuple(source_tracks)
    spotify_tracks = tuple(spotify_tracks)
    exact_anchors = exact_track_anchors(source_tracks, spotify_tracks)
    if len(exact_anchors) < 2 or not anchors_are_monotonic(exact_anchors):
        return ()

    album_match_depends_on_alphanumeric_spacing = (
        music_values_match_only_after_alphanumeric_spacing(
            source_tracks[0].album_name,
            album.name,
        )
        or any(
            music_values_match_only_after_alphanumeric_spacing(
                source_tracks[source_index].track_name,
                spotify_tracks[spotify_index].name,
            )
            for source_index, spotify_index in exact_anchors
        )
    )
    exact_match_strategy = (
        ALBUM_ALPHANUMERIC_SPACING_MATCH_STRATEGY
        if album_match_depends_on_alphanumeric_spacing
        else ALBUM_EXACT_TRACK_MATCH_STRATEGY
    )
    exact_match_reason = (
        ALBUM_ALPHANUMERIC_SPACING_MATCH_REASON
        if album_match_depends_on_alphanumeric_spacing
        else ALBUM_EXACT_TRACK_MATCH_REASON
    )
    matched_indices: dict[int, tuple[int, str, str]] = {
        source_index: (
            spotify_index,
            exact_match_strategy,
            exact_match_reason,
        )
        for source_index, spotify_index in exact_anchors
    }
    boundaries = (
        ((-1, -1),)
        + exact_anchors
        + ((len(source_tracks), len(spotify_tracks)),)
    )
    for (left_source, left_spotify), (right_source, right_spotify) in zip(
        boundaries,
        boundaries[1:],
    ):
        source_gap = tuple(range(left_source + 1, right_source))
        spotify_gap = tuple(range(left_spotify + 1, right_spotify))
        if (
            len(source_gap) != len(spotify_gap)
            or len(source_gap) > MAXIMUM_POSITIONAL_GAP_TRACKS
        ):
            continue
        for source_index, spotify_index in zip(source_gap, spotify_gap):
            if positional_pair_is_safe(
                source_tracks[source_index],
                spotify_tracks[spotify_index],
            ):
                matched_indices[source_index] = (
                    spotify_index,
                    ALBUM_POSITION_MATCH_STRATEGY,
                    ALBUM_POSITION_MATCH_REASON,
                )

    return tuple(
        album_track_match_decision(
            source_track=source_tracks[source_index],
            spotify_track=spotify_tracks[spotify_index],
            album=album,
            album_search_query=album_search_query,
            match_strategy=match_strategy,
            reason=reason,
        )
        for source_index, (spotify_index, match_strategy, reason) in sorted(
            matched_indices.items()
        )
    )


def exact_track_anchors(
    source_tracks: Sequence[PlaylistTrack],
    spotify_tracks: Sequence[SpotifyAlbumTrack],
) -> tuple[tuple[int, int], ...]:
    potential_anchors: list[tuple[int, int]] = []
    for source_index, source_track in enumerate(source_tracks):
        matching_spotify_indices = tuple(
            spotify_index
            for spotify_index, spotify_track in enumerate(spotify_tracks)
            if spotify_album_track_is_usable(spotify_track)
            and normalized_titles_are_equal(source_track.track_name, spotify_track.name)
            and full_artist_sets_are_equal(source_track.artist_name, spotify_track.artists)
        )
        if len(matching_spotify_indices) == 1:
            potential_anchors.append((source_index, matching_spotify_indices[0]))

    spotify_index_counts = Counter(spotify_index for _, spotify_index in potential_anchors)
    return tuple(
        (source_index, spotify_index)
        for source_index, spotify_index in potential_anchors
        if spotify_index_counts[spotify_index] == 1
    )


def unique_title_anchors(
    source_tracks: Sequence[PlaylistTrack],
    spotify_tracks: Sequence[SpotifyAlbumTrack],
) -> tuple[tuple[int, int], ...]:
    potential_anchors: list[tuple[int, int]] = []
    for source_index, source_track in enumerate(source_tracks):
        matching_spotify_indices = tuple(
            spotify_index
            for spotify_index, spotify_track in enumerate(spotify_tracks)
            if spotify_album_track_is_usable(spotify_track)
            and normalized_titles_are_equal(source_track.track_name, spotify_track.name)
        )
        if len(matching_spotify_indices) == 1:
            potential_anchors.append((source_index, matching_spotify_indices[0]))

    spotify_index_counts = Counter(spotify_index for _, spotify_index in potential_anchors)
    return tuple(
        (source_index, spotify_index)
        for source_index, spotify_index in potential_anchors
        if spotify_index_counts[spotify_index] == 1
    )


def anchors_are_monotonic(anchors: Sequence[tuple[int, int]]) -> bool:
    return all(
        left_source < right_source and left_spotify < right_spotify
        for (left_source, left_spotify), (right_source, right_spotify) in zip(
            anchors,
            anchors[1:],
        )
    )


def positional_pair_is_safe(
    source_track: PlaylistTrack,
    spotify_track: SpotifyAlbumTrack,
) -> bool:
    return (
        spotify_album_track_is_usable(spotify_track)
        and full_artist_sets_are_equal(source_track.artist_name, spotify_track.artists)
        and (
            normalized_titles_are_equal(source_track.track_name, spotify_track.name)
            or (
                not any(has_legacy_loss(title) for title in (source_track.track_name, spotify_track.name))
                and not conjunction_difference(source_track.track_name, spotify_track.name)
                and not spelling_difference(source_track.track_name, spotify_track.name)
                and not any(":" in title or trailing_performer_credit(title) for title in (
                    source_track.track_name, spotify_track.name,
                ))
            )
        )
    )


def spotify_album_track_is_usable(track: SpotifyAlbumTrack) -> bool:
    return bool(
        track.uri.startswith("spotify:track:")
        and track.name.strip()
        and track.is_playable is not False
    )


def normalized_titles_are_equal(source_title: str, spotify_title: str) -> bool:
    normalized_source_title = normalize_alphanumeric_spacing(source_title)
    return bool(
        normalized_source_title
        and normalized_source_title == normalize_alphanumeric_spacing(spotify_title)
    )


def full_artist_sets_are_equal(
    source_artist_name: str,
    spotify_artist_names: tuple[str, ...],
) -> bool:
    source_artists = normalized_source_artist_set(source_artist_name)
    spotify_artists = normalized_candidate_artist_set(spotify_artist_names)
    return bool(source_artists and source_artists == spotify_artists)


def album_track_match_decision(
    source_track: PlaylistTrack,
    spotify_track: SpotifyAlbumTrack,
    album: SpotifyAlbumCandidate,
    album_search_query: str,
    match_strategy: str,
    reason: str,
) -> TrackMatchDecision:
    candidate = SpotifyTrackCandidate(
        uri=spotify_track.uri,
        name=spotify_track.name,
        artists=spotify_track.artists,
        album_name=album.name,
        album_id=album.album_id,
        is_playable=spotify_track.is_playable if match_strategy == ALBUM_JOINED_CREDIT_MATCH_STRATEGY else None,
    )
    return TrackMatchDecision(
        track=source_track,
        status=MATCHED,
        spotify_uri=spotify_track.uri,
        reason=reason,
        candidate=candidate,
        review_candidates=(candidate,),
        search_queries=(album_search_query,),
        match_strategy=match_strategy,
    )
