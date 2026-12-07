"""Read overlay facts from Plex (read-only) and cache them in SQLite."""

import asyncio
import dataclasses
import json
import sqlite3
import time
from collections import Counter

from starr_studio.overlay_engine.editions import edition as edition_from_metadata
from starr_studio.overlay_engine.facts import TitleFacts
from starr_studio.overlay_engine.titles import season_keys
from starr_studio.plex_library import PlexServer

_MAX_FETCH = 8

_RESOLUTION = {"4k": "4K", "1080": "1080P", "720": "720P", "576": "576P", "480": "480P", "sd": "SD"}

_CODEC_NAMES = {
    "truehd": "TRUEHD",
    "eac3": "DD+",
    "ac3": "DD",
    "dca-ma": "DTS-HD MA",
    "dca": "DTS",  # Plex's name for DTS
    "dts": "DTS",
    "aac": "AAC",
    "flac": "FLAC",
    "opus": "OPUS",
    "pcm": "PCM",
    "mp3": "MP3",
}


def _resolution(media: dict) -> str | None:
    return _RESOLUTION.get((media.get("videoResolution") or "").lower())


def _first_video_stream(metadata: dict) -> dict | None:
    for part in (metadata.get("Media") or [{}])[0].get("Part") or []:
        for stream in part.get("Stream") or []:
            if stream.get("streamType") == 1:
                return stream
    return None


def _hdr(video: dict | None) -> str | None:
    if not video:
        return None
    if video.get("DOVIPresent"):
        return "DOLBY VISION"
    display = video.get("displayTitle") or ""
    if "HDR10+" in display:
        return "HDR10+"
    trc = video.get("colorTrc") or ""
    if trc == "smpte2084":
        return "HDR10"
    if trc == "arib-std-b67":
        return "HLG"
    return None


def _audio_codec_name(codec: str | None, profile: str | None = None) -> str | None:
    if not codec:
        return None
    key = codec.lower()
    if key in ("dca", "dts") and (profile or "").lower() in ("hra", "ma"):
        return "DTS-HD HRA" if profile.lower() == "hra" else "DTS-HD MA"
    if key in _CODEC_NAMES:
        return _CODEC_NAMES[key]
    return codec.upper()


def _channels(n: int | None) -> str | None:
    if n is None:
        return None
    return {"8": "7.1", "6": "5.1", "2": "2.0", "1": "1.0"}.get(str(n), f"{n}.0")


def _stream_matches_summary(stream: dict, summary_codec: str) -> bool:
    codec = (stream.get("codec") or "").lower()
    profile = (stream.get("profile") or "").lower()
    summary = summary_codec.lower()
    if summary == "dca-ma":
        return codec == "dca" and profile == "ma"
    if summary in ("dca", "dts"):
        return codec in ("dca", "dts")
    return codec == summary


def _audio_streams(metadata: dict) -> list[dict]:
    streams: list[dict] = []
    for part in (metadata.get("Media") or [{}])[0].get("Part") or []:
        streams += [s for s in part.get("Stream") or [] if s.get("streamType") == 2]
    return streams


def _stream_text(stream: dict) -> str:
    return " ".join(
        str(stream.get(k) or "") for k in ("displayTitle", "extendedDisplayTitle", "title", "profile")
    ).lower()


def _atmos_on_summary_track(metadata: dict, summary_codec: str) -> bool:
    return any(
        _stream_matches_summary(s, summary_codec) and "atmos" in _stream_text(s)
        for s in _audio_streams(metadata)
    )


def _dts_x_on_summary_track(metadata: dict, summary_codec: str) -> bool:
    def is_dtsx(text: str) -> bool:
        return "dts:x" in text or "dts-x" in text

    return any(
        _stream_matches_summary(s, summary_codec) and is_dtsx(_stream_text(s))
        for s in _audio_streams(metadata)
    )


def _ratings(metadata: dict) -> tuple[float | None, int | None, int | None, float | None]:
    imdb = rt_critic = rt_audience = tmdb = None
    for row in metadata.get("Rating") or []:
        image = row.get("image") or ""
        value = row.get("value")
        if value is None:
            continue
        if image == "imdb://image.rating":
            imdb = round(float(value), 1)
        elif image in ("rottentomatoes://image.rating.ripe", "rottentomatoes://image.rating.rotten"):
            rt_critic = round(float(value) * 10)
        elif image in ("rottentomatoes://image.rating.upright", "rottentomatoes://image.rating.spilled"):
            rt_audience = round(float(value) * 10)
        elif image == "themoviedb://image.rating":
            tmdb = round(float(value), 1)
    return imdb, rt_critic, rt_audience, tmdb


def _media_facts(m: dict) -> dict:
    """The media facts of one movie or episode, from its own file.

    HDR, Atmos and DTS:X are only in the streams, and Plex's children listings may carry the Media summary fields
    without them (``includeElements=Stream`` asks for them): then those three facts stay unknown for the episode.
    """
    media = (m.get("Media") or [{}])[0]
    summary_codec = media.get("audioCodec")
    return {
        "resolution": _resolution(media),
        "hdr": _hdr(_first_video_stream(m)),
        "audio_codec": _audio_codec_name(summary_codec, media.get("audioProfile")),
        "channels": _channels(media.get("audioChannels")),
        "atmos": bool(summary_codec) and _atmos_on_summary_track(m, summary_codec),
        "dts_x": bool(summary_codec) and _dts_x_on_summary_track(m, summary_codec),
    }


# Best value first, so a tie between two equally common episode values takes the better one (facts.py's own order).
_BETTER = {
    "resolution": ("4K", "1080P", "720P", "576P", "480P", "SD"),
    "hdr": ("DOLBY VISION", "HDR10+", "HDR10", "HLG", "HDR"),
    "audio_codec": ("TRUEHD", "DD+", "DD", "DTS-HD MA", "DTS-HD HRA", "DTS", "AAC", "FLAC", "OPUS", "PCM", "MP3"),
    "channels": ("7.1", "5.1", "2.0", "1.0"),
}


def _commonest(values: list, better: tuple[str, ...]) -> str | None:
    """The most common of the values that are known, a tie going to the better one (anything unlisted ranks last)."""
    counts = Counter(v for v in values if v is not None)
    if not counts:
        return None
    return min(counts, key=lambda v: (-counts[v], better.index(v) if v in better else len(better)))


def media_from_episodes(episodes: list[dict]) -> dict:
    """A season's or show's media facts from its episodes: the commonest value each, Atmos and DTS:X when most episodes have them."""
    each = [_media_facts(e) for e in episodes]
    with_audio = [f for f in each if f["audio_codec"] is not None]
    facts = {key: _commonest([f[key] for f in each], better) for key, better in _BETTER.items()}
    return facts | {key: sum(1 for f in with_audio if f[key]) * 2 > len(with_audio) for key in ("atmos", "dts_x")}


def facts_from_metadata(m: dict, episodes: list[dict] | None = None, show: dict | None = None) -> TitleFacts:
    """One ``/library/metadata/{key}`` Metadata dict → facts.

    ``episodes`` are the episodes a show's or season's media facts come from (``media_from_episodes``); ``show`` is a
    season's show, which lends it the ratings and content rating Plex doesn't keep on a season.
    """
    rating_key = str(m["ratingKey"])
    kind = m.get("type") or "movie"
    title_type: str = kind if kind in ("movie", "season") else "show"
    year = int(m["year"]) if m.get("year") is not None else None
    added_at = int(m["addedAt"]) if m.get("addedAt") is not None else None
    updated_at = int(m["updatedAt"]) if m.get("updatedAt") is not None else None
    content_rating = m.get("contentRating") or None
    duration = m.get("duration")
    runtime_minutes = round(duration / 60000) if duration else None
    edition = edition_from_metadata(m)
    imdb, rt_critic, rt_audience, tmdb = _ratings(m)
    season_number = int(m["index"]) if title_type == "season" and m.get("index") is not None else None
    show_title = str(m["parentTitle"]) if title_type == "season" and m.get("parentTitle") else None

    if title_type == "season":
        if year is None and m.get("parentYear") is not None:
            year = int(m["parentYear"])
        if show is not None:
            if (imdb, rt_critic, rt_audience, tmdb) == (None, None, None, None):
                imdb, rt_critic, rt_audience, tmdb = _ratings(show)
            content_rating = content_rating or show.get("contentRating") or None

    media = _media_facts(m) if title_type == "movie" else media_from_episodes(episodes or [])

    return TitleFacts(
        rating_key=rating_key,
        type=title_type,
        title=str(m.get("title") or ""),
        year=year,
        added_at=added_at,
        updated_at=updated_at,
        resolution=media["resolution"],
        hdr=media["hdr"],
        audio_codec=media["audio_codec"],
        atmos=media["atmos"],
        dts_x=media["dts_x"],
        channels=media["channels"],
        edition=edition,
        imdb=imdb,
        rt_critic=rt_critic,
        rt_audience=rt_audience,
        tmdb=tmdb,
        content_rating=content_rating,
        runtime_minutes=runtime_minutes,
        season_number=season_number,
        show_title=show_title,
    )


def _cached_row(db: sqlite3.Connection, rating_key: str) -> tuple[TitleFacts | None, int | None]:
    row = db.execute(
        "SELECT facts, updated_at FROM overlay_facts WHERE rating_key = ?", (rating_key,)
    ).fetchone()
    if not row:
        return None, None
    try:
        facts = TitleFacts(**json.loads(row[0]))
    except (json.JSONDecodeError, TypeError):
        return None, None
    return facts, row[1]


def _save_cache(db: sqlite3.Connection, library_key: str, facts: TitleFacts) -> None:
    db.execute(
        """INSERT INTO overlay_facts (rating_key, library_key, updated_at, facts, fetched_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(rating_key) DO UPDATE SET
             library_key = excluded.library_key,
             updated_at = excluded.updated_at,
             facts = excluded.facts,
             fetched_at = excluded.fetched_at""",
        (
            facts.rating_key,
            library_key,
            facts.updated_at,
            json.dumps(dataclasses.asdict(facts)),
            int(time.time()),
        ),
    )


async def _fetch_metadata(server: PlexServer, rating_key: str) -> dict:
    container = await server._get(f"/library/metadata/{rating_key}")
    return (container.get("Metadata") or [{}])[0]


async def _fetch_episodes(server: PlexServer, rating_key: str, what: str) -> list[dict]:
    """A season's episodes (``children``) or every episode of a show (``allLeaves``), in one request."""
    container = await server._get(f"/library/metadata/{rating_key}/{what}", {"includeElements": "Stream"})
    return [m for m in container.get("Metadata") or [] if m.get("type") == "episode"]


async def _facts_of(server: PlexServer, metadata: dict) -> TitleFacts:
    """Facts for one title, reading the episodes a show or season needs (one request each) and a season's show."""
    rating_key = str(metadata["ratingKey"])
    kind = metadata.get("type")
    if kind == "show":
        return facts_from_metadata(metadata, await _fetch_episodes(server, rating_key, "allLeaves"))
    if kind == "season":
        episodes = await _fetch_episodes(server, rating_key, "children")
        parent = metadata.get("parentRatingKey")
        show = await _fetch_metadata(server, str(parent)) if parent is not None else None
        return facts_from_metadata(metadata, episodes, show=show)
    return facts_from_metadata(metadata)


async def title_facts(
    server: PlexServer,
    db: sqlite3.Connection,
    rating_key: str,
    *,
    force: bool = False,
) -> TitleFacts:
    if not force:
        cached, _ = _cached_row(db, rating_key)
        if cached is not None:
            return cached
    metadata = await _fetch_metadata(server, rating_key)
    facts = await _facts_of(server, metadata)
    library_key = str(metadata.get("librarySectionID") or "")
    if not library_key:
        row = db.execute("SELECT library_key FROM overlay_facts WHERE rating_key = ?", (rating_key,)).fetchone()
        library_key = row[0] if row else "0"
    _save_cache(db, library_key, facts)
    db.commit()
    return facts


async def library_facts(
    server: PlexServer,
    db: sqlite3.Connection,
    library_key: str,
    library_type: str,
) -> dict[str, TitleFacts]:
    listing = await server._all(library_key, library_type)
    # Seasons are drawn too and cached here by rating key, so keep their rows: only titles Plex no longer has go.
    keys = {str(m["ratingKey"]) for m in listing} | (set(await season_keys(server, library_key)) if library_type == "show" else set())
    if keys:
        placeholders = ",".join("?" * len(keys))
        db.execute(
            f"DELETE FROM overlay_facts WHERE library_key = ? AND rating_key NOT IN ({placeholders})",
            (library_key, *sorted(keys)),
        )
    else:
        db.execute("DELETE FROM overlay_facts WHERE library_key = ?", (library_key,))

    sem = asyncio.Semaphore(_MAX_FETCH)

    async def refresh(entry: dict) -> tuple[str, TitleFacts]:
        rating_key = str(entry["ratingKey"])
        updated = int(entry["updatedAt"]) if entry.get("updatedAt") is not None else None
        cached, cached_updated = _cached_row(db, rating_key)
        if cached is not None and cached_updated == updated:
            return rating_key, cached
        async with sem:
            metadata = await _fetch_metadata(server, rating_key)
            facts = await _facts_of(server, metadata)
        _save_cache(db, library_key, facts)
        return rating_key, facts

    pairs = await asyncio.gather(*(refresh(m) for m in listing))
    db.commit()
    return dict(pairs)
