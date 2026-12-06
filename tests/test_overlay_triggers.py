"""Overlay engine triggers: imports, style saves, nightly check (overlay_engine/triggers.py)."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from starr_studio.arr import item_keys
from starr_studio.db import get_setting, open_database, set_setting
from starr_studio.overlay_engine import triggers
from starr_studio.overlay_engine.passes import DRAWN
from starr_studio.overlay_engine.styles_store import set_library_style
from starr_studio.scheduler import utc_text
from starr_studio.settings import Settings


class RecordingPasses:
    def __init__(self, db, settings=None, server=None):
        self.db = db
        self.settings = settings or Settings()
        self._server = server
        self.calls: list[tuple[str, str, list[str] | None, str]] = []

    def plex(self):
        if self._server is None:
            raise ValueError("no Plex")
        return self._server

    def request(self, library, action="apply", rating_keys=None, reason=""):
        self.calls.append((library, action, rating_keys, reason))
        return SimpleNamespace()


class FakeServer:
    def __init__(self, libraries, all_ids_by_key=None, seasons=None):
        self._libraries = libraries
        self.all_ids_by_key = all_ids_by_key or {}
        self.seasons = seasons or {}

    async def libraries(self):
        return self._libraries

    async def all_ids(self, library_key, library_type):
        return self.all_ids_by_key.get((library_key, library_type), [])

    async def _get(self, path):
        if path.startswith("/library/metadata/") and path.endswith("/children"):
            show_key = path.split("/")[3]
            return {"Metadata": self.seasons.get(show_key, [])}
        return {}


@pytest.fixture
def section_keys(monkeypatch):
    async def fake(_settings, _server, library):
        return {"Movies": "1", "TV Shows": "2"}[library]

    monkeypatch.setattr(triggers, "section_key_for_library", fake)


def studio_db(tmp_path):
    db = open_database(tmp_path / "studio.db")
    set_setting(db, "overlays.engine", {"engine": "studio"})
    return db


def test_import_finds_a_movie_and_queues_one_pass(tmp_path, section_keys):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["Movies"])
    server = FakeServer(
        [SimpleNamespace(key="1", title="Movies", type="movie")],
        {("1", "movie"): [("100", {"tmdb": "603", "imdb": "", "tvdb": ""})]},
    )
    passes = RecordingPasses(db, Settings(), server)
    record = {"id": 1, "movie": {"tmdbId": 603, "title": "The Matrix"}}
    now = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
    asyncio.run(triggers.after_imports(passes, "radarr", [record], now))
    assert passes.calls == [("Movies", "apply", ["100"], "Radarr imported 1 title")]
    assert get_setting(db, triggers.PENDING) == {}


def test_import_burst_makes_one_request_per_library(tmp_path, section_keys):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["Movies"])
    server = FakeServer(
        [SimpleNamespace(key="1", title="Movies", type="movie")],
        {
            ("1", "movie"): [
                ("100", {"tmdb": "603"}),
                ("101", {"tmdb": "604"}),
            ]
        },
    )
    passes = RecordingPasses(db, Settings(), server)
    records = [
        {"id": 1, "movie": {"tmdbId": 603}},
        {"id": 2, "movie": {"tmdbId": 604}},
    ]
    asyncio.run(triggers.after_imports(passes, "radarr", records, datetime.now(UTC)))
    assert len(passes.calls) == 1
    assert passes.calls[0][2] == ["100", "101"]


def test_sonarr_import_includes_season_keys(tmp_path, section_keys):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["TV Shows"])
    server = FakeServer(
        [SimpleNamespace(key="2", title="TV Shows", type="show")],
        {("2", "show"): [("200", {"tvdb": "81189", "tmdb": "1399"})]},
        seasons={"200": [{"ratingKey": "201", "type": "season"}, {"ratingKey": "202", "type": "season"}]},
    )
    passes = RecordingPasses(db, Settings(), server)
    record = {"id": 1, "series": {"tvdbId": 81189, "tmdbId": 1399}}
    asyncio.run(triggers.after_imports(passes, "sonarr", [record], datetime.now(UTC)))
    assert passes.calls[0][2] == ["200", "201", "202"]
    assert passes.calls[0][3] == "Sonarr imported 1 title"  # found by TVDb and TMDb: still one show
    assert get_setting(db, triggers.PENDING) == {}


def test_a_movie_and_a_show_with_the_same_tmdb_id_dont_match(tmp_path, section_keys):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["Movies", "TV Shows"])
    server = FakeServer(
        [SimpleNamespace(key="1", title="Movies", type="movie"), SimpleNamespace(key="2", title="TV Shows", type="show")],
        {("1", "movie"): [("100", {"tmdb": "1399"})], ("2", "show"): [("200", {"tmdb": "1399"})]},
    )
    passes = RecordingPasses(db, Settings(), server)
    asyncio.run(triggers.after_imports(passes, "radarr", [{"id": 1, "movie": {"tmdbId": 1399}}], datetime.now(UTC)))
    assert passes.calls == [("Movies", "apply", ["100"], "Radarr imported 1 title")]


def test_lidarr_and_kometa_engine_do_nothing(tmp_path, section_keys):
    db = open_database(tmp_path / "studio.db")
    set_setting(db, DRAWN, ["Movies"])
    passes = RecordingPasses(db, Settings(), FakeServer([]))
    record = {"id": 1, "movie": {"tmdbId": 603}}
    asyncio.run(triggers.after_imports(passes, "lidarr", [record], datetime.now(UTC)))
    set_setting(db, "overlays.engine", {"engine": "kometa"})
    passes.calls.clear()
    asyncio.run(triggers.after_imports(passes, "radarr", [record], datetime.now(UTC)))
    assert passes.calls == []


def test_pending_import_found_on_later_call(tmp_path, section_keys):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["Movies"])
    server = FakeServer([SimpleNamespace(key="1", title="Movies", type="movie")], {("1", "movie"): []})
    passes = RecordingPasses(db, Settings(), server)
    record = {"id": 1, "movie": {"tmdbId": 603}}
    now = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
    asyncio.run(triggers.after_imports(passes, "radarr", [record], now))
    assert passes.calls == []
    assert get_setting(db, triggers.PENDING) == {"radarr|tmdb-movie:603": utc_text(now)}
    server.all_ids_by_key[("1", "movie")] = [("100", {"tmdb": "603"})]
    later = now + timedelta(minutes=30)
    asyncio.run(triggers.after_imports(passes, "radarr", [], later))
    assert passes.calls == [("Movies", "apply", ["100"], "Radarr imported 1 title")]
    assert get_setting(db, triggers.PENDING) == {}


def test_pending_older_than_a_day_is_dropped(tmp_path, section_keys, caplog):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["Movies"])
    old = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
    set_setting(db, triggers.PENDING, {"radarr|tmdb-movie:603": utc_text(old)})
    passes = RecordingPasses(db, Settings(), FakeServer([SimpleNamespace(key="1", title="Movies", type="movie")], {("1", "movie"): []}))
    now = old + timedelta(hours=25)
    with caplog.at_level("INFO"):
        asyncio.run(triggers.after_imports(passes, "radarr", [], now))
    assert passes.calls == []
    assert get_setting(db, triggers.PENDING) == {}
    assert "Gave up waiting for radarr|tmdb-movie:603" in caplog.text


def test_style_saves_only_drawn_libraries(tmp_path):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["Movies"])
    set_library_style(db, "Movies", "modern-streaming", {})
    set_library_style(db, "TV Shows", "modern-streaming", {})
    passes = RecordingPasses(db)
    triggers.after_library_style_saved(passes, "TV Shows")
    assert passes.calls == []
    triggers.after_library_style_saved(passes, "Movies")
    assert passes.calls == [("Movies", "apply", None, "Style saved")]


def test_style_file_saved_for_libraries_using_it(tmp_path):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["Movies", "TV Shows"])
    set_library_style(db, "Movies", "modern-streaming", {})
    passes = RecordingPasses(db, Settings())
    triggers.after_style_file_saved(passes, "modern-streaming")
    assert passes.calls == [
        ("Movies", "apply", None, "Style Modern streaming saved"),
        ("TV Shows", "apply", None, "Style Modern streaming saved"),
    ]


def test_nightly_check_queues_drawn_libraries(tmp_path):
    db = studio_db(tmp_path)
    set_setting(db, DRAWN, ["Movies", "TV Shows"])
    passes = RecordingPasses(db)
    asyncio.run(triggers.nightly_check(passes))
    assert passes.calls == [
        ("Movies", "apply", None, "Nightly check"),
        ("TV Shows", "apply", None, "Nightly check"),
    ]


def test_item_keys_match_wanted_style():
    assert item_keys("radarr", {"movie": {"tmdbId": 603}}) == ["tmdb-movie:603"]
    assert item_keys("sonarr", {"series": {"tvdbId": 81189, "tmdbId": 1399}}) == ["tvdb:81189", "tmdb-show:1399"]