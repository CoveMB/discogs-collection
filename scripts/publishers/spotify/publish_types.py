"""Shared Spotify playlist publishing data structures."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from discogs_tracklists import ReleaseTracklistLookup
    from publishers.spotify.client import SpotifyPlaylistItem
    from publishers.spotify.release_matching import SpotifyReleaseAlbumMatchResult
    from publishers.spotify.request_control import SpotifyRequestControl
    from publishers.spotify.session import SpotifySession

from publishers.spotify.matching import (
    PlaylistTrack, SpotifyRecordingMetadata, SpotifyTrackCandidate, TrackMatchDecision, normalize_spotify_isrc,
)


DEFAULT_MAX_NEW_SEARCHES_PER_RUN = 500
UNLIMITED_NEW_SEARCHES_PER_RUN = 0
APPEND_SYNC_MODE = "append"
REPLACE_SYNC_MODE = "replace"
PUBLISHER_SYNC_MODES = (APPEND_SYNC_MODE, REPLACE_SYNC_MODE)
ALREADY_PRESENT = "already_present"
WOULD_ADD = "would_add"
ADDED = "added"
WOULD_INCLUDE = "would_include"
INCLUDED = "included"
DUPLICATE_IN_SOURCE = "duplicate_in_source"
MATCH_SOURCE_CACHE = "cache"
MATCH_SOURCE_ALBUM = "album"
MATCH_SOURCE_SEARCH = "search"

InfoLog = Callable[[str], None]


@dataclass(frozen=True)
class SpotifyAlbumAttemptKey:
    source_tracks: tuple[PlaylistTrack, ...]
    fallback_track_candidates: tuple[SpotifyTrackCandidate, ...]
    search_limit: int
    matcher_version: int
    source_tracklist: ReleaseTracklistLookup | None = None
    hint_metadata: tuple[tuple[bool, SpotifyRecordingMetadata], ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # SpotifyTrackCandidate intentionally omits these observations from normal equality.
        object.__setattr__(self, "hint_metadata", tuple(
            (hit.has_complete_recording_metadata, hit.recording_metadata()) for hit in self.fallback_track_candidates
        ))


@dataclass(frozen=True)
class PlaylistPublishDecision:
    playlist_name: str
    target_playlist_name: str
    track: PlaylistTrack
    status: str
    spotify_uri: str
    reason: str
    match_source: str
    candidate: SpotifyTrackCandidate | None = None
    review_candidates: tuple[SpotifyTrackCandidate, ...] = ()
    search_queries: tuple[str, ...] = ()
    manual_uri_only: bool = False


@dataclass(frozen=True)
class FinalPlaylistItem:
    playlist_name: str
    position: int
    status: str
    spotify_uri: str
    track_name: str
    artist_names: tuple[str, ...]
    album_name: str
    source_track: PlaylistTrack | None = None
    manual_uri_only: bool = False
    artist_credits_complete: bool = True


@dataclass(frozen=True)
class PlaylistPublishContext:
    playlist_name: str
    target_playlist_name: str
    playlist_id: str
    existed: bool
    current_item_count: int
    info_message: str
    removed_items: tuple[SpotifyPlaylistItem, ...] = ()


@dataclass(frozen=True)
class SpotifyPublishSummary:
    playlist_count: int
    track_count: int
    run_status: str
    cache_hit_count: int
    search_count: int
    searched_row_count: int
    matched_count: int
    ambiguous_count: int
    unmatched_count: int
    error_count: int
    already_present_count: int
    would_add_count: int
    added_count: int
    would_include_count: int
    included_count: int
    duplicate_in_source_count: int
    report_path: Path
    apply: bool
    publisher_sync_mode: str
    decisions: tuple[PlaylistPublishDecision, ...]
    final_items: tuple[FinalPlaylistItem, ...]
    playlist_contexts: tuple[PlaylistPublishContext, ...]
    request_count: int | None = None
    token_refresh_count: int | None = None
    run_state: Literal["processing", "waiting", "complete", "needs_action", "interrupted", "failed"] = "processing"
    pause_reason: str = ""
    resume_at: str | None = None
    rate_limit_count: int | None = None
    quota_count: int | None = None
    completed_pass_count: int | None = None
    wait_seconds: float | None = None
    stop_reason: Literal["complete", "search_budget"] = "complete"
    resume_progress_made: bool = False


@dataclass
class SpotifyReleaseProof:
    album: SpotifyReleaseAlbumMatchResult
    original_hints: tuple[SpotifyTrackCandidate, ...]
    confirmed_rows: dict[tuple[str, ...], TrackMatchDecision] = field(default_factory=dict)

    def recognizes_hints(self, hints: tuple[SpotifyTrackCandidate, ...]) -> bool:
        # An ordinary neighbor can add its own verified listing URI to disk during a capped pass.
        # A newly seen edition, conflicting label, or unavailable track requires fresh discovery.
        confirmed = tuple(row.candidate for row in self.confirmed_rows.values() if row.candidate is not None)
        known = (*self.original_hints, *self.album.confirmed_listing, *confirmed)
        for hint in hints:
            observations = tuple(other for other in known if hint.uri == other.uri)
            if not any(
                hint.recording_metadata() == other.recording_metadata()
                and hint.has_complete_recording_metadata == other.has_complete_recording_metadata
                and (hint.is_playable is False) == (other.is_playable is False)
                for other in observations
            ):
                return False
            code = normalize_spotify_isrc(hint.isrc)
            if code and any(
                (known_code := normalize_spotify_isrc(other.isrc)) and known_code != code for other in observations
            ):
                return False
        return True


@dataclass
class SpotifyPublishInvocation:
    """Invocation-owned report/account state; contains no retry policy."""

    request_control: SpotifyRequestControl
    session: SpotifySession | None = None
    completed_pass_count: int = 0
    current_user_id: str | None = None
    latest_summary: SpotifyPublishSummary | None = None
    completed_aligned_album_positions: dict[
        SpotifyAlbumAttemptKey, tuple[tuple[PlaylistTrack, SpotifyTrackCandidate], ...],
    ] = field(default_factory=dict)
    release_proofs: dict[SpotifyAlbumAttemptKey, SpotifyReleaseProof] = field(default_factory=dict)


@dataclass(frozen=True)
class SpotifyTrackSearchResult:
    decision: TrackMatchDecision
    search_count: int
