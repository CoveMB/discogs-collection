"""Small Spotify Web API client."""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol, runtime_checkable

from publishers.spotify.matching import (
    SpotifyTrackCandidate,
    normalize_spotify_isrc,
    spotify_recording_metadata_from_values,
    spotify_recording_metadata_is_complete,
    spotify_track_uri_is_structurally_valid,
)
from publishers.spotify.release_matching import SpotifyAlbumCandidate, SpotifyAlbumTrack
from publishers.spotify.request_control import SpotifyRateLimitInfo, SpotifyRequestControl, parse_retry_after
from shared.debug_log import DebugLog
from shared.text import clean_cell


SPOTIFY_API_ROOT = "https://api.spotify.com/v1"
DEFAULT_SPOTIFY_RATE_LIMIT_RETRIES = 3
DEFAULT_SPOTIFY_RATE_LIMIT_FALLBACK_WAIT_SECONDS = 60.0
DEFAULT_SPOTIFY_RATE_LIMIT_MAX_WAIT_SECONDS = 480.0


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None = None


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: str


@dataclass(frozen=True)
class SpotifyPlaylist:
    playlist_id: str
    name: str
    url: str
    owner_id: str = ""
    public: bool | None = None
    collaborative: bool = False


@dataclass(frozen=True)
class SpotifyPlaylistItem:
    uri: str
    name: str
    artists: tuple[str, ...]
    album_name: str
    added_at: str = ""
    position: int = 0
    artist_credits_complete: bool = field(default=True, compare=False)


@dataclass(frozen=True)
class SpotifyRetryPolicy:
    max_rate_limit_retries: int = DEFAULT_SPOTIFY_RATE_LIMIT_RETRIES
    fallback_retry_after_seconds: float = DEFAULT_SPOTIFY_RATE_LIMIT_FALLBACK_WAIT_SECONDS
    max_rate_limit_wait_seconds: float = DEFAULT_SPOTIFY_RATE_LIMIT_MAX_WAIT_SECONDS

    def rate_limit_wait_seconds(self, headers: Mapping[str, str]) -> float:
        retry_after = parse_retry_after(header_value(headers, "Retry-After"))
        if retry_after <= 0:
            return max(0.0, self.fallback_retry_after_seconds)
        return retry_after

    def exceeds_max_wait(self, wait_seconds: float) -> bool:
        return wait_seconds > max(0.0, self.max_rate_limit_wait_seconds)


Transport = Callable[[HttpRequest], HttpResponse]


class SpotifyApiError(RuntimeError):
    pass


class SpotifyRateLimitPauseError(SpotifyApiError):
    def __init__(self, info: SpotifyRateLimitInfo):
        self.info = info
        self.checkpoint_failed = False
        super().__init__(f"Spotify {info.kind} during {info.operation_name}; publisher pause required")


class SpotifyAuthenticationError(SpotifyApiError):
    """Authentication requires a new invocation with explicit user action."""


class AccessTokenProvider(Protocol):
    def get_access_token(self, force_refresh: bool = False) -> str: ...


class SpotifyAlbumLookupError(SpotifyApiError):
    pass


class SpotifyTrackNotFoundError(SpotifyApiError):
    """Spotify has no track detail for the requested ID."""


class SpotifyRateLimitDeferredError(SpotifyApiError):
    def __init__(self, retry_after_seconds: float, max_wait_seconds: float):
        self.retry_after_seconds = retry_after_seconds
        self.max_wait_seconds = max_wait_seconds
        super().__init__(
            "Spotify rate limit Retry-After is "
            f"{format_wait_duration(retry_after_seconds)}, exceeding max wait "
            f"{format_wait_duration(max_wait_seconds)}. Retry later. "
            "After the cooldown expires, run only scripts/publishers/spotify/publish_playlist.py."
        )


class SpotifyRateLimitRetriesExhaustedError(SpotifyApiError):
    def __init__(self, retry_after_seconds: float):
        self.retry_after_seconds = retry_after_seconds
        super().__init__(
            "Spotify rate limit retries were exhausted. "
            f"Retry later; last Retry-After was {format_wait_duration(retry_after_seconds)}."
        )


class SpotifyTrackSearchClient(Protocol):
    def search_tracks(
        self,
        access_token: str,
        query: str,
        limit: int = 10,
    ) -> tuple[SpotifyTrackCandidate, ...]: ...


@dataclass(frozen=True)
class SpotifyTrackSearchPage:
    candidates: tuple[SpotifyTrackCandidate, ...]
    total: int
    next_offset: int | None


@runtime_checkable
class SpotifyTrackPageClient(Protocol):
    def search_track_page(
        self, access_token: str, query: str, limit: int, offset: int,
    ) -> SpotifyTrackSearchPage: ...


@runtime_checkable
class SpotifyTrackCoverageClient(Protocol):
    def search_tracks_with_coverage(
        self, access_token: str, query: str, limit: int,
    ) -> tuple[tuple[SpotifyTrackCandidate, ...], bool]: ...


@runtime_checkable
class SpotifyTrackPageEvidenceClient(Protocol):
    def search_tracks_with_page_evidence(
        self, access_token: str, query: str, limit: int = 10,
    ) -> tuple[tuple[SpotifyTrackCandidate, ...], str]: ...


@runtime_checkable
class SpotifyTrackObservationClient(Protocol):
    def get_track_observation(self, access_token: str, track_id: str) -> SpotifyTrackCandidate: ...


class SpotifyPlaylistReadClient(Protocol):
    def list_current_user_playlists(self, access_token: str) -> tuple[SpotifyPlaylist, ...]: ...

    def get_current_user_id(self, access_token: str) -> str: ...

    def get_playlist_items(self, access_token: str, playlist_id: str) -> tuple[SpotifyPlaylistItem, ...]: ...


class SpotifyPlaylistPlanningClient(SpotifyTrackSearchClient, SpotifyPlaylistReadClient, Protocol):
    pass


class SpotifyPlaylistPublishClient(SpotifyPlaylistPlanningClient, Protocol):
    def create_playlist(
        self,
        access_token: str,
        name: str,
        public: bool = False,
        description: str = "",
    ) -> SpotifyPlaylist: ...

    def add_playlist_items(
        self,
        access_token: str,
        playlist_id: str,
        uris: Sequence[str],
        position: int | None = None,
    ) -> None: ...

    def replace_playlist_items(
        self,
        access_token: str,
        playlist_id: str,
        uris: Sequence[str],
    ) -> None: ...


class SpotifyClient:
    def __init__(
        self,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        retry_policy: SpotifyRetryPolicy | None = None,
        debug_log: DebugLog | None = None,
        request_control: SpotifyRequestControl | None = None,
        token_provider: AccessTokenProvider | None = None,
    ):
        self.transport = transport or urllib_transport
        self.sleep = sleep
        self.retry_policy = retry_policy or SpotifyRetryPolicy()
        self.debug_log = debug_log
        self.request_control = request_control or SpotifyRequestControl(sleep=sleep)
        self.token_provider = token_provider

    def search_tracks(
        self,
        access_token: str,
        query: str,
        limit: int = 10,
    ) -> tuple[SpotifyTrackCandidate, ...]:
        return self.search_tracks_with_coverage(access_token, query, limit)[0]

    def search_tracks_with_coverage(
        self, access_token: str, query: str, limit: int = 10,
    ) -> tuple[tuple[SpotifyTrackCandidate, ...], bool]:
        page, items = self._read_track_search_page(access_token, query, limit)
        candidates = parse_search_track_items(items)
        total = page.get("total")
        complete = (
            type(total) is int and total == len(items) and total <= limit
            and type(page.get("offset")) is int and page["offset"] == 0
            and "next" in page and page["next"] is None
            and track_search_metadata_is_complete(candidates, len(items))
        )
        return candidates, complete

    def search_tracks_with_page_evidence(
        self, access_token: str, query: str, limit: int = 10,
    ) -> tuple[tuple[SpotifyTrackCandidate, ...], str]:
        """Distinguish a complete first page, valid pagination, and incomplete evidence."""
        page, items = self._read_track_search_page(access_token, query, limit)
        candidates = parse_search_track_items(items)
        if not track_search_metadata_is_complete(candidates, len(items)) or not all(
            track_item_identity_and_playability_are_valid(item) for item in items
        ):
            return candidates, "invalid"
        return candidates, spotify_page_evidence(page, limit=limit, offset=0, item_count=len(items))

    def _read_track_search_page(
        self, access_token: str, query: str, limit: int, offset: int = 0,
    ) -> tuple[Mapping[str, object], list[object]]:
        response = self.search_tracks_response(access_token, query, limit, offset=offset)
        if response.status != 200:
            raise SpotifyApiError(f"Spotify search failed with status {response.status}: {response.body}")
        page = search_track_page_object(response.body)
        items = page["items"]
        assert isinstance(items, list)
        return page, items

    def search_tracks_response(
        self, access_token: str, query: str, limit: int = 10, *, offset: int = 0,
    ) -> HttpResponse:
        """Run the shared search request and retain the response for strict page validation."""
        if limit < 1 or limit > 10:
            raise ValueError("Spotify search limit must be between 1 and 10")
        if not 0 <= offset <= 1000:
            raise ValueError("Spotify search offset must be between 0 and 1000")
        fields = {"q": query, "type": "track", "limit": str(limit)}
        if offset:
            fields["offset"] = str(offset)
        params = urllib.parse.urlencode(fields)
        request = HttpRequest(
            method="GET",
            url=f"{SPOTIFY_API_ROOT}/search?{params}",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
        )
        return self.request_with_rate_limit_retries(request, operation_name="spotify_search")

    def search_track_page(self, access_token: str, query: str, limit: int, offset: int) -> SpotifyTrackSearchPage:
        page, items = self._read_track_search_page(access_token, query, limit, offset)
        total = spotify_page_total(page, limit=limit, offset=offset, item_count=len(items))
        if total is None:
            raise SpotifyApiError("Spotify returned inconsistent track search pagination")
        next_url = page["next"]
        next_offset = None
        if next_url is not None:
            # Use only the offset from the link. Requests keep the original query and endpoint.
            next_offset = offset + len(items)
            if next_offset > 1000 or not spotify_next_offset_matches(next_url, next_offset):
                raise SpotifyApiError("Spotify returned an invalid next track search offset")
        candidates = parse_search_track_items(items)
        if not track_search_metadata_is_complete(candidates, len(items)):
            raise SpotifyApiError("Spotify returned incomplete track search metadata")
        return SpotifyTrackSearchPage(candidates, total, next_offset)

    def get_track_observation(self, access_token: str, track_id: str) -> SpotifyTrackCandidate:
        if not spotify_id_is_valid(track_id):
            raise ValueError("Spotify track ID is invalid")
        response = self.request_with_rate_limit_retries(
            HttpRequest("GET", f"{SPOTIFY_API_ROOT}/tracks/{track_id}", spotify_json_headers(access_token)),
            operation_name="spotify_track",
        )
        if response.status == 404:
            raise SpotifyTrackNotFoundError("Spotify track lookup returned status 404")
        if response.status != 200:
            raise SpotifyApiError(f"Spotify track lookup failed with status {response.status}")
        try:
            payload = json.loads(response.body)
        except ValueError as error:
            raise SpotifyApiError("Spotify track lookup returned invalid JSON") from error
        hits = parse_search_track_items((payload,))
        if (
            not isinstance(payload, dict) or not hits or not hits[0].has_complete_recording_metadata
            or not track_item_identity_and_playability_are_valid(payload) or "id" not in payload
        ):
            raise SpotifyApiError("Spotify track lookup returned incomplete or different track evidence")
        if payload["id"] != track_id:
            linked_from = payload.get("linked_from")
            requested_uri = f"spotify:track:{track_id}"
            if (
                not isinstance(linked_from, dict) or linked_from.get("id") != track_id
                or linked_from.get("uri", requested_uri) != requested_uri
            ):
                raise SpotifyApiError("Spotify track lookup returned incomplete or different track evidence")
        return hits[0]

    def search_albums(
        self,
        access_token: str,
        query: str,
        limit: int = 10,
    ) -> tuple[SpotifyAlbumCandidate, ...]:
        candidates, _ = self.search_albums_with_coverage(access_token, query, limit)
        return tuple(candidate for candidate in candidates if candidate.album_id and candidate.name)

    def search_albums_with_coverage(
        self, access_token: str, query: str, limit: int = 10,
    ) -> tuple[tuple[SpotifyAlbumCandidate, ...], bool]:
        candidates, evidence = self.search_albums_with_page_evidence(access_token, query, limit)
        return candidates, evidence == "complete"

    def search_albums_with_page_evidence(
        self, access_token: str, query: str, limit: int = 10,
    ) -> tuple[tuple[SpotifyAlbumCandidate, ...], str]:
        if limit < 1 or limit > 10:
            raise ValueError("Spotify search limit must be between 1 and 10")
        params = urllib.parse.urlencode(
            {
                "q": query,
                "type": "album",
                "limit": str(limit),
            }
        )
        request = HttpRequest(
            method="GET",
            url=f"{SPOTIFY_API_ROOT}/search?{params}",
            headers=spotify_json_headers(access_token),
        )
        response = self.request_with_rate_limit_retries(
            request,
            operation_name="spotify_album_search",
        )
        if response.status != 200:
            raise SpotifyAlbumLookupError(
                f"Spotify album search failed with status {response.status}: {response.body}"
            )
        page = search_album_page_object(response.body)
        items = page.get("items")
        candidates = parse_search_album_items(items, include_partial=True)
        if (not isinstance(items, list) or len(candidates) != len(items)
                or not all(candidate.has_complete_album_metadata for candidate in candidates)):
            return candidates, "invalid"
        return candidates, spotify_page_evidence(page, limit=limit, offset=0, item_count=len(items))

    def get_album_tracks(
        self,
        access_token: str,
        album_id: str,
    ) -> tuple[SpotifyAlbumTrack, ...]:
        return self.get_album_tracks_with_coverage(access_token, album_id)[0]

    def get_album_tracks_with_coverage(
        self, access_token: str, album_id: str,
    ) -> tuple[tuple[SpotifyAlbumTrack, ...], bool]:
        """Read ordered tracks and record whether their pages account for the entire listing."""
        album_tracks: list[SpotifyAlbumTrack] = []
        limit = 50
        offset = 0
        first_total: object = None
        complete = True
        while True:
            params = urllib.parse.urlencode({"limit": str(limit), "offset": str(offset)})
            request = HttpRequest(
                method="GET",
                url=(
                    f"{SPOTIFY_API_ROOT}/albums/"
                    f"{urllib.parse.quote(album_id, safe='')}/tracks?{params}"
                ),
                headers=spotify_json_headers(access_token),
            )
            response = self.request_with_rate_limit_retries(
                request,
                operation_name="spotify_album_tracks",
            )
            if response.status != 200:
                raise SpotifyAlbumLookupError(
                    f"Spotify album tracks failed with status {response.status}: {response.body}"
                )
            payload = json.loads(response.body or "{}")
            page = payload if isinstance(payload, dict) else {}
            tracks = parse_album_track_page(page)
            album_tracks.extend(tracks)
            items = page.get("items")
            item_count = len(items) if isinstance(items, list) else 0
            evidence = spotify_page_evidence(page, limit=limit, offset=offset, item_count=item_count)
            if offset == 0:
                first_total = page.get("total")
            complete = (
                complete and evidence != "invalid" and page.get("total") == first_total
                and isinstance(items, list) and len(tracks) == item_count
                and all(album_track_item_has_valid_metadata(item) for item in items)
            )
            if not page.get("next"):
                return tuple(album_tracks), complete
            # Retain legacy progression when a response lacks reliable pagination evidence.
            offset += item_count if evidence == "truncated" else limit

    def list_current_user_playlists(self, access_token: str) -> tuple[SpotifyPlaylist, ...]:
        playlists: list[SpotifyPlaylist] = []
        limit = 50
        offset = 0
        while True:
            params = urllib.parse.urlencode({"limit": str(limit), "offset": str(offset)})
            request = HttpRequest(
                method="GET",
                url=f"{SPOTIFY_API_ROOT}/me/playlists?{params}",
                headers=spotify_json_headers(access_token),
            )
            response = self.request_with_rate_limit_retries(request, operation_name="spotify_playlist_list")
            if response.status != 200:
                raise SpotifyApiError(f"Spotify playlist list failed with status {response.status}: {response.body}")
            payload = json.loads(response.body or "{}")
            playlists.extend(parse_playlist_page(payload))
            if not payload.get("next"):
                return tuple(playlists)
            offset += limit

    def get_current_user_id(self, access_token: str) -> str:
        request = HttpRequest(
            method="GET",
            url=f"{SPOTIFY_API_ROOT}/me",
            headers=spotify_json_headers(access_token),
        )
        response = self.request_with_rate_limit_retries(request, operation_name="spotify_current_user")
        if response.status != 200:
            raise SpotifyApiError(f"Spotify current user lookup failed with status {response.status}: {response.body}")
        user_id = parse_current_user_id(response.body)
        if not user_id:
            raise SpotifyApiError("Spotify current user response did not include user id")
        return user_id

    def get_playlist_items(self, access_token: str, playlist_id: str) -> tuple[SpotifyPlaylistItem, ...]:
        playlist_items: list[SpotifyPlaylistItem] = []
        limit = 50
        offset = 0
        fields = (
            "items(added_at,item(uri,name,type,artists(name),album(name)),"
            "track(uri,name,type,artists(name),album(name))),next,total,limit,offset"
        )
        while True:
            params = urllib.parse.urlencode(
                {
                    "limit": str(limit),
                    "offset": str(offset),
                    "fields": fields,
                }
            )
            request = HttpRequest(
                method="GET",
                url=f"{SPOTIFY_API_ROOT}/playlists/{urllib.parse.quote(playlist_id)}/items?{params}",
                headers=spotify_json_headers(access_token),
            )
            response = self.request_with_rate_limit_retries(request, operation_name="spotify_playlist_items")
            if response.status != 200:
                raise SpotifyApiError(f"Spotify playlist items failed with status {response.status}: {response.body}")
            payload = json.loads(response.body or "{}")
            page_items = parse_playlist_item_page(payload, starting_position=offset)
            if playlist_item_page_has_unparsed_tracks(payload, page_items):
                raise SpotifyApiError("Spotify playlist items response could not parse any playlist tracks from a non-empty page")
            playlist_items.extend(page_items)
            if not payload.get("next"):
                return tuple(playlist_items)
            offset += limit

    def create_playlist(
        self,
        access_token: str,
        name: str,
        public: bool = False,
        description: str = "",
    ) -> SpotifyPlaylist:
        body = {
            "name": name,
            "public": public,
        }
        if description:
            body["description"] = description
        request = HttpRequest(
            method="POST",
            url=f"{SPOTIFY_API_ROOT}/me/playlists",
            headers=spotify_json_headers(access_token),
            body=json.dumps(body).encode("utf-8"),
        )
        response = self.request_with_rate_limit_retries(request, operation_name="spotify_playlist_create")
        if response.status != 201:
            raise SpotifyApiError(f"Spotify playlist create failed with status {response.status}: {response.body}")
        playlist = parse_playlist_object(json.loads(response.body or "{}"))
        if not playlist:
            raise SpotifyApiError("Spotify playlist create response did not include playlist id and name")
        return playlist

    def add_playlist_items(
        self,
        access_token: str,
        playlist_id: str,
        uris: Sequence[str],
        position: int | None = None,
    ) -> None:
        for batch in chunk_values(tuple(uris), 100):
            body: dict[str, object] = {"uris": list(batch)}
            if position is not None:
                body["position"] = position
            request = HttpRequest(
                method="POST",
                url=f"{SPOTIFY_API_ROOT}/playlists/{urllib.parse.quote(playlist_id)}/items",
                headers=spotify_json_headers(access_token),
                body=json.dumps(body).encode("utf-8"),
            )
            response = self.request_with_rate_limit_retries(request, operation_name="spotify_playlist_add_items")
            if response.status != 201:
                raise SpotifyApiError(f"Spotify playlist add items failed with status {response.status}: {response.body}")
            json.loads(response.body or "{}")
            if position is not None:
                position += len(batch)

    def replace_playlist_items(
        self,
        access_token: str,
        playlist_id: str,
        uris: Sequence[str],
    ) -> None:
        if len(uris) > 100:
            raise ValueError("Spotify playlist replace accepts at most 100 URIs per request")
        request = HttpRequest(
            method="PUT",
            url=f"{SPOTIFY_API_ROOT}/playlists/{urllib.parse.quote(playlist_id)}/items",
            headers=spotify_json_headers(access_token),
            body=json.dumps({"uris": list(uris)}).encode("utf-8"),
        )
        response = self.request_with_rate_limit_retries(request, operation_name="spotify_playlist_replace_items")
        if response.status != 200:
            raise SpotifyApiError(f"Spotify playlist replace items failed with status {response.status}: {response.body}")
        json.loads(response.body or "{}")

    def request_with_rate_limit_retries(
        self, request: HttpRequest, operation_name: str | None = None,
    ) -> HttpResponse:
        can_retry_bad_gateway = request.method == "GET" and operation_name == "spotify_search"
        # Keep the legacy diagnostics for direct callers that omit the operation.
        if operation_name is None:
            operation_name = "spotify_search"
        max_retries = max(0, self.retry_policy.max_rate_limit_retries)
        attempt_number = 0
        rate_limit_retries = 0
        refreshed_after_unauthorized = False
        force_refresh = False
        while True:
            self.request_control.before_request()
            if self.token_provider is not None:
                token = self.token_provider.get_access_token(force_refresh=force_refresh)
                request = replace(request, headers={**request.headers, "Authorization": f"Bearer {token}"})
                force_refresh = False
            attempt_number += 1
            self.log_debug(f"{operation_name}_request attempt={attempt_number}")
            self.request_control.record_request_start()
            try:
                response = self.transport(request)
            except (OSError, http.client.HTTPException, UnicodeError):
                if not self.request_control.continuous:
                    raise
                raise SpotifyApiError(f"Spotify transport failed during {operation_name}; request outcome may be uncertain") from None
            pause = self.request_control.on_response(response.status, response.headers, response.body, operation_name)
            try:
                self.log_debug(format_debug_response(attempt_number, response, operation_name=operation_name))
            except KeyboardInterrupt as error:
                if pause is not None:
                    raise error from SpotifyRateLimitPauseError(pause)
                raise
            except Exception:
                if pause is None:
                    raise
                raise SpotifyRateLimitPauseError(pause) from None
            if pause is not None:
                raise SpotifyRateLimitPauseError(pause)
            if self.token_provider is not None and response.status in {401, 403}:
                if response.status == 401 and not refreshed_after_unauthorized:
                    refreshed_after_unauthorized = True
                    force_refresh = True
                    continue
                raise SpotifyAuthenticationError(
                    f"Spotify authentication failed with status {response.status}; reauthorize before restarting."
                )
            if response.status != 429:
                if self.request_control.continuous:
                    self.validate_continuous_response(response, operation_name)
                elif response.status == 502 and can_retry_bad_gateway:
                    can_retry_bad_gateway = False
                    self.sleep(1.0)
                    continue
                return response
            if rate_limit_retries >= max_retries:
                wait_seconds = self.retry_policy.rate_limit_wait_seconds(response.headers)
                raise SpotifyRateLimitRetriesExhaustedError(wait_seconds)
            wait_seconds = self.retry_policy.rate_limit_wait_seconds(response.headers)
            if self.retry_policy.exceeds_max_wait(wait_seconds):
                self.log_debug(
                    "spotify_rate_limit_deferred "
                    f"attempt={attempt_number} max_wait_seconds={self.retry_policy.max_rate_limit_wait_seconds} "
                    f"retry_after_seconds={wait_seconds}"
                )
                raise SpotifyRateLimitDeferredError(wait_seconds, self.retry_policy.max_rate_limit_wait_seconds)
            self.log_debug(
                "spotify_rate_limit_retry "
                f"attempt={attempt_number} max_retries={max_retries} wait_seconds={wait_seconds}"
            )
            self.sleep(wait_seconds)
            rate_limit_retries += 1

    def validate_continuous_response(self, response: HttpResponse, operation_name: str) -> None:
        if response.status == 404 and operation_name == "spotify_track":
            return  # The caller handles a missing track as a distinct observation outcome.
        try:
            payload = json.loads(response.body)
        except (ValueError, TypeError):
            payload = None
        expected_status = 201 if operation_name in {"spotify_playlist_create", "spotify_playlist_add_items"} else 200
        if response.status != expected_status:
            error = payload.get("error") if isinstance(payload, dict) else None
            if (response.status == 400 and operation_name == "spotify_search"
                    and isinstance(error, dict)
                    and error.get("message") == "Query exceeds maximum length of 250 characters"):
                raise SpotifyApiError("Spotify search failed with status 400: Query exceeds maximum length of 250 characters")
            raise SpotifyApiError(f"Spotify {operation_name} failed with status {response.status}")
        if not isinstance(payload, dict):
            raise SpotifyApiError(f"Malformed Spotify success response during {operation_name}; request outcome may be uncertain")
        page = payload
        if operation_name in {"spotify_search", "spotify_album_search"}:
            page = payload.get("tracks" if operation_name == "spotify_search" else "albums")
        if operation_name in {"spotify_search", "spotify_album_search", "spotify_album_tracks",
                              "spotify_playlist_list", "spotify_playlist_items"}:
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise SpotifyApiError(f"Malformed Spotify page during {operation_name}")
            item_count = len(page["items"])
            parsed_count = item_count
            if operation_name == "spotify_search":
                parsed_count = sum(
                    1 for candidate in parse_search_track_candidates(response.body) if candidate.name
                )
            elif operation_name == "spotify_album_search":
                parsed_count = len(parse_search_album_candidates(response.body))
            elif operation_name == "spotify_album_tracks":
                parsed_count = len(parse_album_track_page(payload))
            elif operation_name == "spotify_playlist_list":
                parsed_count = len(parse_playlist_page(payload))
            elif operation_name == "spotify_playlist_items":
                for item in page["items"]:
                    if not isinstance(item, dict) or not any(field in item for field in ("item", "track")):
                        raise SpotifyApiError("Malformed Spotify playlist item during spotify_playlist_items")
                    if any(item.get(field) is not None and not isinstance(item[field], dict)
                           for field in ("item", "track")):
                        raise SpotifyApiError("Malformed Spotify playlist item during spotify_playlist_items")
                    media = playlist_item_media_payload(item)
                    if media is None:
                        continue
                    if isinstance(media, dict) and clean_cell(media.get("type")).casefold() not in {"", "track"}:
                        continue
                    if parse_playlist_item_track(media) is None:
                        raise SpotifyApiError("Malformed Spotify playlist item during spotify_playlist_items")
            if parsed_count != item_count:
                raise SpotifyApiError(f"Malformed Spotify items during {operation_name}")

    def log_debug(self, message: str) -> None:
        if self.debug_log:
            self.debug_log(message)


def parse_search_track_candidates(body: str) -> tuple[SpotifyTrackCandidate, ...]:
    items = search_track_page_object(body)["items"]
    assert isinstance(items, list)
    return parse_search_track_items(items)


def search_track_page_object(body: str) -> Mapping[str, object]:
    try:
        payload = json.loads(body)
    except ValueError as error:
        raise SpotifyApiError("Spotify search returned invalid JSON") from error
    tracks = payload.get("tracks") if isinstance(payload, dict) else None
    if not isinstance(tracks, dict) or not isinstance(tracks.get("items"), list):
        raise SpotifyApiError("Spotify returned a malformed track search page")
    return tracks


def spotify_page_total(page: Mapping[str, object], *, limit: int, offset: int, item_count: int) -> int | None:
    total = page.get("total")
    if (
        type(total) is not int or total < 0 or type(page.get("offset")) is not int
        or page["offset"] != offset or type(page.get("limit")) is not int or page["limit"] != limit
        or item_count > limit or "next" not in page or (not item_count and (offset or page["next"] is not None))
    ):
        return None
    return total


def spotify_next_offset_matches(next_url: object, offset: int) -> bool:
    if not isinstance(next_url, str):
        return False
    try:
        parameters = urllib.parse.parse_qs(urllib.parse.urlsplit(next_url).query, keep_blank_values=True)
    except ValueError:
        return False
    return parameters.get("offset") == [str(offset)]


def spotify_page_evidence(page: Mapping[str, object], *, limit: int, offset: int, item_count: int) -> str:
    total = spotify_page_total(page, limit=limit, offset=offset, item_count=item_count)
    if total is None:
        return "invalid"
    end = offset + item_count
    if end == total and page["next"] is None:
        return "complete"
    if end < total and spotify_next_offset_matches(page["next"], end):
        return "truncated"
    return "invalid"


def track_search_metadata_is_complete(candidates: tuple[SpotifyTrackCandidate, ...], item_count: int) -> bool:
    return len(candidates) == item_count and all(
        candidate.has_complete_recording_metadata and spotify_track_uri_is_structurally_valid(candidate.uri)
        for candidate in candidates
    )


def spotify_id_is_valid(identifier: object) -> bool:
    return isinstance(identifier, str) and identifier.isascii() and identifier.isalnum()


def spotify_response_identity_is_valid(item: Mapping[str, object], entity: str) -> bool:
    identifier = item.get("id")
    return (
        spotify_id_is_valid(identifier)
        and item.get("uri") == f"spotify:{entity}:{identifier}"
    )


def track_item_identity_and_playability_are_valid(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    uri = item.get("uri")
    playability = item.get("is_playable")
    return (
        isinstance(uri, str) and uri.startswith("spotify:track:")
        and spotify_id_is_valid(uri.removeprefix("spotify:track:"))
        and ("id" not in item or spotify_response_identity_is_valid(item, "track"))
        and (playability is None or isinstance(playability, bool))
    )


def spotify_track_is_unavailable(item: Mapping[str, object]) -> bool:
    album = item.get("album")
    return (
        any(item.get(field) not in (None, {}) for field in ("restrictions", "linked_from"))
        or ("is_local" in item and item["is_local"] is not False)
        or (isinstance(album, dict) and album.get("restrictions") not in (None, {}))
        or item.get("type") not in (None, "track")
    )


def parse_search_track_items(items: Iterable[object]) -> tuple[SpotifyTrackCandidate, ...]:
    candidates: list[SpotifyTrackCandidate] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_uri = item.get("uri")
        raw_name = item.get("name")
        uri = clean_cell(raw_uri)
        name = clean_cell(raw_name)
        album = item.get("album", {})
        artists = item.get("artists")
        raw_album_name = album.get("name") if isinstance(album, dict) else None
        raw_album_id = album.get("id") if isinstance(album, dict) else None
        raw_artist_names = tuple(
            artist.get("name") if isinstance(artist, dict) else None for artist in artists
        ) if isinstance(artists, list) else ()
        artist_names = tuple(artist_name for raw_artist in raw_artist_names if (artist_name := clean_cell(raw_artist)))
        if uri:
            external_ids = item.get("external_ids")
            is_playable = item.get("is_playable")
            if spotify_track_is_unavailable(item):
                is_playable = False
            candidates.append(
                SpotifyTrackCandidate(
                    uri=uri,
                    name=name,
                    artists=artist_names,
                    album_name=clean_cell(raw_album_name),
                    album_id=clean_cell(raw_album_id),
                    isrc=normalize_spotify_isrc(external_ids.get("isrc")) if isinstance(external_ids, dict) else "",
                    is_playable=is_playable if isinstance(is_playable, bool) else None,
                    has_complete_recording_metadata=spotify_recording_metadata_is_complete(
                        uri=raw_uri, title=raw_name, artist_names=raw_artist_names,
                        album_name=raw_album_name, album_id=raw_album_id,
                    ),
                    observed_recording_metadata=spotify_recording_metadata_from_values(
                        title=raw_name, artist_names=raw_artist_names,
                        album_name=raw_album_name, album_id=raw_album_id,
                    ),
                )
            )
    return tuple(candidates)


def search_album_page_object(body: str) -> Mapping[str, object]:
    payload = json.loads(body or "{}")
    albums = payload.get("albums") if isinstance(payload, dict) else None
    return albums if isinstance(albums, dict) else {}


def parse_search_album_candidates(body: str) -> tuple[SpotifyAlbumCandidate, ...]:
    return parse_search_album_items(search_album_page_object(body).get("items", []))


def parse_search_album_items(items: object, *, include_partial: bool = False) -> tuple[SpotifyAlbumCandidate, ...]:
    if not isinstance(items, Iterable):
        raise SpotifyAlbumLookupError("Spotify returned malformed album search items")
    candidates: list[SpotifyAlbumCandidate] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        album_id = clean_cell(item.get("id"))
        name = clean_cell(item.get("name"))
        if not (album_id and name) and not (include_partial and (album_id or name)):
            continue
        artist_names, artist_credits_complete = parse_artist_credits(item.get("artists"))
        candidates.append(
            SpotifyAlbumCandidate(
                album_id=album_id,
                uri=clean_cell(item.get("uri")),
                name=name,
                artists=artist_names,
                total_tracks=non_negative_int(item.get("total_tracks")),
                artist_credits_complete=artist_credits_complete,
                has_complete_album_metadata=album_search_item_has_valid_metadata(item),
            )
        )
    return tuple(candidates)


def album_search_item_has_valid_metadata(item: Mapping[str, object]) -> bool:
    name = item.get("name")
    total_tracks = item.get("total_tracks")
    return (
        spotify_response_identity_is_valid(item, "album") and isinstance(name, str) and bool(name.strip())
        and type(total_tracks) is int and total_tracks >= 0
    )


def parse_album_track_page(payload: object) -> tuple[SpotifyAlbumTrack, ...]:
    items = payload.get("items", []) if isinstance(payload, dict) else []
    if not isinstance(items, list):
        raise SpotifyAlbumLookupError("Spotify returned malformed album track items")
    tracks: list[SpotifyAlbumTrack] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        uri = clean_cell(item.get("uri"))
        name = clean_cell(item.get("name"))
        if not uri or not name:
            continue
        artist_names, artist_credits_complete = parse_artist_credits(item.get("artists"))
        is_playable_value = False if spotify_track_is_unavailable(item) else item.get("is_playable")
        tracks.append(
            SpotifyAlbumTrack(
                uri=uri,
                name=name,
                artists=artist_names,
                disc_number=non_negative_int(item.get("disc_number")),
                track_number=non_negative_int(item.get("track_number")),
                is_playable=(
                    is_playable_value
                    if isinstance(is_playable_value, bool)
                    else None
                ),
                artist_credits_complete=artist_credits_complete,
            )
        )
    return tuple(tracks)


def album_track_item_has_valid_metadata(item: object) -> bool:
    if not isinstance(item, dict) or not track_item_identity_and_playability_are_valid(item):
        return False
    name = item.get("name")
    return isinstance(name, str) and bool(name.strip()) and all(
        type(number) is int and number > 0 for number in (item.get("disc_number"), item.get("track_number"))
    )


def parse_artist_credits(artists: object) -> tuple[tuple[str, ...], bool]:
    artist_entries = artists if isinstance(artists, list) else ()
    raw_names = tuple(artist.get("name") if isinstance(artist, dict) else None for artist in artist_entries)
    names = tuple(name for raw_name in raw_names if isinstance(raw_name, str) and (name := raw_name.strip()))
    complete = bool(names) and len(names) == len(raw_names)
    return names, complete


def non_negative_int(value: object) -> int:
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def spotify_json_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def parse_playlist_page(payload: object) -> tuple[SpotifyPlaylist, ...]:
    items = payload.get("items", []) if isinstance(payload, dict) else []
    playlists: list[SpotifyPlaylist] = []
    for item in items:
        playlist = parse_playlist_object(item)
        if playlist:
            playlists.append(playlist)
    return tuple(playlists)


def parse_playlist_object(payload: object) -> SpotifyPlaylist | None:
    if not isinstance(payload, dict):
        return None
    playlist_id = clean_cell(payload.get("id"))
    name = payload.get("name")
    owner = payload.get("owner", {})
    external_urls = payload.get("external_urls", {})
    public_value = payload.get("public")
    url = clean_cell(external_urls.get("spotify")) if isinstance(external_urls, dict) else ""
    # Spotify can return unnamed playlists; an empty string is still a valid name.
    if not playlist_id or not isinstance(name, str):
        return None
    return SpotifyPlaylist(
        playlist_id=playlist_id,
        name=clean_cell(name),
        url=url,
        owner_id=clean_cell(owner.get("id")) if isinstance(owner, dict) else "",
        public=public_value if isinstance(public_value, bool) else None,
        collaborative=bool(payload.get("collaborative")) if isinstance(payload.get("collaborative"), bool) else False,
    )


def parse_playlist_item_page(payload: object, starting_position: int = 0) -> tuple[SpotifyPlaylistItem, ...]:
    items = payload.get("items", []) if isinstance(payload, dict) else []
    playlist_items: list[SpotifyPlaylistItem] = []
    for item_offset, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        playlist_item = parse_playlist_item_track(
            playlist_item_media_payload(item),
            added_at=clean_cell(item.get("added_at")),
            position=starting_position + item_offset,
        )
        if playlist_item:
            playlist_items.append(playlist_item)
    return tuple(playlist_items)


def playlist_item_page_has_unparsed_tracks(payload: object, parsed_items: Sequence[SpotifyPlaylistItem]) -> bool:
    if parsed_items or not isinstance(payload, dict):
        return False
    items = payload.get("items", [])
    if not isinstance(items, list) or not items:
        return False
    return any(playlist_item_payload_looks_like_track(item) for item in items)


def playlist_item_payload_looks_like_track(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    media = playlist_item_media_payload(item)
    if not isinstance(media, dict):
        return False
    media_type = clean_cell(media.get("type")).casefold()
    if media_type and media_type != "track":
        return False
    return any(field in media for field in ("uri", "name", "artists", "album"))


def playlist_item_media_payload(item: Mapping[str, object]) -> object:
    media = item.get("item")
    if isinstance(media, dict):
        return media
    return item.get("track")


def parse_playlist_item_track(track: object, added_at: str = "", position: int = 0) -> SpotifyPlaylistItem | None:
    if not isinstance(track, dict):
        return None
    media_type = clean_cell(track.get("type")).casefold()
    if media_type and media_type != "track":
        return None
    uri = clean_cell(track.get("uri"))
    name = clean_cell(track.get("name"))
    album = track.get("album", {})
    artists = track.get("artists", [])
    album_name = clean_cell(album.get("name")) if isinstance(album, dict) else ""
    artist_names, credits_complete = parse_artist_credits(artists)
    if not uri:
        return None
    return SpotifyPlaylistItem(
        uri=uri,
        name=name,
        artists=artist_names,
        album_name=album_name,
        added_at=added_at,
        position=position,
        artist_credits_complete=credits_complete,
    )


def parse_current_user_id(body: str) -> str:
    payload = json.loads(body or "{}")
    return clean_cell(payload.get("id")) if isinstance(payload, dict) else ""


def chunk_values(values: Sequence[str], batch_size: int) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(values[index : index + batch_size]) for index in range(0, len(values), batch_size))


def urllib_transport(request: HttpRequest) -> HttpResponse:
    urllib_request = urllib.request.Request(
        request.url,
        data=request.body,
        headers=dict(request.headers),
        method=request.method,
    )
    try:
        with urllib.request.urlopen(urllib_request, timeout=30) as response:
            return HttpResponse(
                status=response.status,
                headers=dict(response.headers.items()),
                body=response.read().decode("utf-8"),
            )
    except urllib.error.HTTPError as error:
        return HttpResponse(
            status=error.code,
            headers=dict(error.headers.items()),
            body=error.read().decode("utf-8", errors="replace"),
        )
    except urllib.error.URLError as error:
        return HttpResponse(
            status=0,
            headers={},
            body=str(error),
        )


def format_wait_seconds(seconds: float) -> str:
    seconds = float(seconds)
    if seconds.is_integer():
        return str(int(seconds))
    return str(seconds)


def format_wait_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    seconds -= hours * 3600
    minutes = int(seconds // 60)
    seconds -= minutes * 60

    parts: list[str] = []
    if hours:
        parts.append(format_wait_duration_part(float(hours), "hour"))
    if minutes:
        parts.append(format_wait_duration_part(float(minutes), "minute"))
    if seconds or not parts:
        parts.append(format_wait_duration_part(seconds, "second"))
    return " ".join(parts)


def format_wait_duration_part(value: float, singular_unit: str) -> str:
    unit = singular_unit if value == 1 else f"{singular_unit}s"
    return f"{format_wait_seconds(value)} {unit}"


def header_value(headers: Mapping[str, str], name: str) -> str:
    for header_name, value in headers.items():
        if header_name.casefold() == name.casefold():
            return value
    return ""


def display_header_value(headers: Mapping[str, str], name: str) -> str:
    value = header_value(headers, name)
    if not value:
        return "(none)"
    seconds = parse_retry_after(value)
    return format_wait_seconds(seconds) if seconds > 0 else "(unusable)"


def format_debug_response(attempt_number: int, response: HttpResponse, operation_name: str = "spotify_search") -> str:
    message = (
        f"{operation_name}_response "
        f"attempt={attempt_number} status={response.status} "
        f"retry_after={display_header_value(response.headers, 'Retry-After')}"
    )
    if response.status == 0:
        message = f"{message} transport_error={classify_transport_error(response.body)}"
    return message


def classify_transport_error(body: str) -> str:
    text = body.casefold()
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if (
        "name or service not known" in text
        or "nodename nor servname" in text
        or "temporary failure in name resolution" in text
        or "no address associated" in text
    ):
        return "dns_or_name_resolution"
    if "certificate" in text or "ssl" in text:
        return "tls_or_certificate"
    if (
        "network is unreachable" in text
        or "no route to host" in text
        or "connection refused" in text
        or "connection reset" in text
    ):
        return "connection_failure"
    return "transport_error"
