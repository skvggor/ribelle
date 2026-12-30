"""MusicBrainz implementation of the album catalog port."""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import sleep as sleep_for_seconds
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from ribelle.application.album_catalog import AlbumCatalog
from ribelle.application.release_matching import find_matching_discs
from ribelle.domain.album_metadata import AlbumMetadata, TrackMetadata

MUSICBRAINZ_API_URL = "https://musicbrainz.org/ws/2"
MUSICBRAINZ_USER_AGENT = "ribelle/0.1.0 (https://github.com/skvggor/ribelle)"
REQUEST_TIMEOUT_SECONDS = 15
MAX_RELEASE_RESULTS = 5
MINIMUM_REQUEST_INTERVAL_SECONDS = 1.0
MAX_REQUEST_ATTEMPTS = 5
RETRYABLE_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})


class MusicBrainzUnavailableError(RuntimeError):
    """Raised when MusicBrainz remains unavailable after bounded retries."""


class MusicBrainzCatalog(AlbumCatalog):
    """Search MusicBrainz and retrieve each candidate's track list."""

    def __init__(self, sleep: Callable[[float], None] = sleep_for_seconds) -> None:
        self._sleep = sleep
        self._has_made_request = False

    def search(
        self,
        artist: str,
        title: str,
        track_count: int | None = None,
    ) -> tuple[AlbumMetadata, ...]:
        query = _build_release_query(artist, title, track_count)
        parameters = urlencode({"query": query, "fmt": "json", "limit": MAX_RELEASE_RESULTS})
        search_results = self._request_json(f"/release/?{parameters}")
        releases = search_results.get("releases")
        if not isinstance(releases, list):
            return ()

        valid_releases = _valid_releases(releases)
        shared_release_group = _shared_release_group_id(valid_releases)
        if shared_release_group is not None:
            browsed_albums = self._browse_release_group(shared_release_group)
            if browsed_albums and (
                track_count is None or find_matching_discs(browsed_albums, track_count)
            ):
                return browsed_albums

        return self._fetch_release_details(valid_releases)

    def _browse_release_group(self, release_group_id: str) -> tuple[AlbumMetadata, ...]:
        parameters = urlencode(
            {
                "release-group": release_group_id,
                "inc": "artist-credits recordings",
                "fmt": "json",
                "limit": MAX_RELEASE_RESULTS,
            }
        )
        browse_results = self._request_json(f"/release?{parameters}")
        releases = browse_results.get("releases")
        if not isinstance(releases, list):
            return ()

        albums: list[AlbumMetadata] = []
        for release in releases:
            if not isinstance(release, Mapping):
                continue
            album = self._parse_album(release)
            if album is not None:
                albums.append(album)
        return tuple(albums)

    def _fetch_release_details(
        self,
        releases: tuple[Mapping[str, object], ...],
    ) -> tuple[AlbumMetadata, ...]:
        albums: list[AlbumMetadata] = []
        for release in releases:
            release_identifier = str(release["id"])
            release_path = (
                f"/release/{quote(release_identifier, safe='')}?inc=artists+recordings&fmt=json"
            )
            try:
                release_details = self._request_json(release_path)
            except MusicBrainzUnavailableError:
                if albums:
                    break
                raise
            album = self._parse_album(release_details)
            if album is not None:
                albums.append(album)

        return tuple(albums)

    def _request_json(self, path: str) -> Mapping[str, object]:
        request = Request(
            f"{MUSICBRAINZ_API_URL}{path}",
            headers={"User-Agent": MUSICBRAINZ_USER_AGENT, "Accept": "application/json"},
        )
        attempt = 0
        while True:
            if self._has_made_request:
                self._sleep(MINIMUM_REQUEST_INTERVAL_SECONDS)
            self._has_made_request = True
            try:
                with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    payload = json.loads(response.read())
                if not isinstance(payload, Mapping):
                    return {}
                return payload
            except HTTPError as error:
                if error.code not in RETRYABLE_HTTP_STATUSES:
                    raise
                attempt += 1
                if attempt >= MAX_REQUEST_ATTEMPTS:
                    raise MusicBrainzUnavailableError(
                        f"MusicBrainz returned HTTP {error.code} after "
                        f"{MAX_REQUEST_ATTEMPTS} attempts. Please retry later."
                    ) from error
                retry_delay = _retry_delay_seconds(error, attempt - 1)
                self._sleep(max(MINIMUM_REQUEST_INTERVAL_SECONDS, retry_delay))
                self._has_made_request = False

    @classmethod
    def _parse_album(cls, release: Mapping[str, object]) -> AlbumMetadata | None:
        artist = cls._artist_name(release.get("artist-credit"))
        title = release.get("title")
        if not artist or not isinstance(title, str) or not title.strip():
            return None

        tracks = cls._parse_tracks(release.get("media"))
        if not tracks:
            return None
        return AlbumMetadata(
            artist=artist,
            title=title,
            year=cls._year(release.get("date")),
            tracks=tracks,
        )

    @classmethod
    def _parse_tracks(cls, media: object) -> tuple[TrackMetadata, ...]:
        if not isinstance(media, list):
            return ()
        tracks: list[TrackMetadata] = []
        for disc_number, medium in enumerate(media, start=1):
            tracks.extend(cls._parse_medium_tracks(medium, disc_number))
        return tuple(tracks)

    @staticmethod
    def _parse_medium_tracks(medium: object, disc_number: int) -> tuple[TrackMetadata, ...]:
        if not isinstance(medium, Mapping):
            return ()
        medium_tracks = medium.get("tracks")
        if not isinstance(medium_tracks, list):
            return ()

        tracks: list[TrackMetadata] = []
        for track in medium_tracks:
            if not isinstance(track, Mapping):
                continue
            number = track.get("position")
            title = track.get("title")
            if isinstance(number, int) and isinstance(title, str) and title.strip():
                tracks.append(TrackMetadata(number=number, title=title, disc_number=disc_number))
        return tuple(tracks)

    @staticmethod
    def _year(release_date: object) -> str | None:
        if isinstance(release_date, str) and release_date:
            return release_date[:4]
        return None

    @staticmethod
    def _artist_name(artist_credit: object) -> str:
        if not isinstance(artist_credit, list):
            return ""
        artist_parts: list[str] = []
        for credit in artist_credit:
            if not isinstance(credit, Mapping):
                continue
            artist = credit.get("artist")
            if isinstance(artist, Mapping):
                name = artist.get("name")
                if isinstance(name, str):
                    artist_parts.append(name)
            join_phrase = credit.get("joinphrase")
            if isinstance(join_phrase, str):
                artist_parts.append(join_phrase)
        return "".join(artist_parts).strip()


def _build_release_query(artist: str, title: str, track_count: int | None) -> str:
    terms = [
        f'artist:"{_escape_lucene_phrase(artist)}"',
        f'release:"{_escape_lucene_phrase(title)}"',
    ]
    if track_count is not None:
        terms.append(f"tracksmedium:{track_count}")
    return " AND ".join(terms)


def _escape_lucene_phrase(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _valid_releases(releases: list[object]) -> tuple[Mapping[str, object], ...]:
    valid: list[Mapping[str, object]] = []
    for release in releases:
        if not isinstance(release, Mapping):
            continue
        release_identifier = release.get("id")
        if isinstance(release_identifier, str) and release_identifier:
            valid.append(release)
    return tuple(valid)


def _shared_release_group_id(releases: tuple[Mapping[str, object], ...]) -> str | None:
    if len(releases) < 2:
        return None
    group_ids: set[str] = set()
    for release in releases:
        release_group = release.get("release-group")
        group_id = release_group.get("id") if isinstance(release_group, Mapping) else None
        if not isinstance(group_id, str) or not group_id:
            return None
        group_ids.add(group_id)
    return next(iter(group_ids)) if len(group_ids) == 1 else None


def _retry_delay_seconds(error: HTTPError, retry_number: int) -> float:
    backoff_delay = float(2**retry_number)
    retry_after = error.headers.get("Retry-After") if error.headers is not None else None
    if retry_after is None:
        return backoff_delay
    header_delay = _parse_retry_after(retry_after)
    if header_delay is None:
        return backoff_delay
    return max(backoff_delay, header_delay)


def _parse_retry_after(retry_after: str) -> float | None:
    try:
        return max(0.0, float(retry_after))
    except ValueError:
        try:
            retry_date = parsedate_to_datetime(retry_after)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_date.tzinfo is None:
            retry_date = retry_date.replace(tzinfo=UTC)
        current_time = datetime.now(tz=retry_date.tzinfo)
        return max(0.0, (retry_date - current_time).total_seconds())
