"""Overlay engine: a pass draws seasons too, and shows and seasons take their media facts from their episodes."""

import asyncio

import httpx
import pytest
from fakeplex import REMOTE_URI, SERVER_TOKEN, FakePlex

from starr_studio.db import open_database
from starr_studio.overlay_engine.facts_plex import library_facts, media_from_episodes, title_facts
from starr_studio.overlay_engine.titles import library_titles
from starr_studio.plex_library import PlexServer


@pytest.fixture
def db(tmp_path):
    return open_database(tmp_path / "studio.db")


@pytest.fixture
def fake():
    plex = FakePlex()
    plex.add_overlay_section()
    plex.add_overlay_show_section()
    return plex


def run(fake: FakePlex, work):
    async def main():
        client = httpx.AsyncClient(transport=fake.transport())
        server = PlexServer(client, REMOTE_URI, SERVER_TOKEN)
        try:
            return await work(server)
        finally:
            await client.aclose()

    return asyncio.run(main())


def _season_listings(fake: FakePlex) -> int:
    return sum(1 for r in fake.requests if r.url.path.endswith("/all") and r.url.params.get("type") == "3")


def _episode_calls(fake: FakePlex) -> int:
    return sum(1 for r in fake.requests if r.url.path.endswith(("/children", "/allLeaves")))


def test_library_titles_lists_shows_and_their_seasons(fake):
    keys = run(fake, lambda server: library_titles(server, "91"))
    assert keys == ["6001", "6100", "6101", "6102"]
    assert _season_listings(fake) == 1  # one listing for the section, not one request per show


def test_library_titles_of_a_movie_library_has_no_seasons(fake):
    keys = run(fake, lambda server: library_titles(server, "90"))
    assert keys == [m["ratingKey"] for m in fake.OVERLAY_LISTING]
    assert _season_listings(fake) == 0


def test_season_facts(db, fake):
    facts = run(fake, lambda server: title_facts(server, db, "6101"))
    assert (facts.type, facts.title, facts.season_number, facts.show_title) == ("season", "Season 1", 1, "Severance")
    assert (facts.year, facts.added_at, facts.updated_at) == (2022, 1762000030, 1794231120)
    # Its episodes: two 4K DD+ 5.1 with Atmos (one of them Dolby Vision), one 1080p TRUEHD 7.1.
    assert (facts.resolution, facts.hdr, facts.audio_codec, facts.channels) == ("4K", "DOLBY VISION", "DD+", "5.1")
    assert facts.atmos is True and facts.dts_x is False
    # Plex keeps no ratings or content rating on a season, so the show lends them.
    assert (facts.imdb, facts.rt_critic, facts.rt_audience, facts.tmdb) == (8.7, 97, 85, 8.4)
    assert facts.content_rating == "TV-MA"
    assert _episode_calls(fake) == 1  # one request for the season's episodes


def test_season_without_a_year_takes_the_shows(db, fake):
    facts = run(fake, lambda server: title_facts(server, db, "6102"))
    assert (facts.season_number, facts.year) == (2, 2022)
    # One 4K TRUEHD 7.1 episode and one 1080p DD+ 5.1: a tie each time, so the better value wins.
    assert (facts.resolution, facts.audio_codec, facts.channels) == ("4K", "TRUEHD", "7.1")
    assert facts.atmos is False


def test_specials_season_without_media(db, fake):
    facts = run(fake, lambda server: title_facts(server, db, "6100"))
    assert (facts.title, facts.season_number) == ("Specials", 0)
    assert (facts.resolution, facts.hdr, facts.audio_codec, facts.channels) == (None, None, None, None)
    assert facts.atmos is False and facts.dts_x is False


def test_show_facts_come_from_every_episode(db, fake):
    facts = run(fake, lambda server: title_facts(server, db, "6001"))
    assert (facts.type, facts.title, facts.season_number, facts.show_title) == ("show", "Severance", None, None)
    # Five episodes with files: 4K three times, DD+ and 5.1 three times, Dolby Vision on the only episode that says so.
    assert (facts.resolution, facts.hdr, facts.audio_codec, facts.channels) == ("4K", "DOLBY VISION", "DD+", "5.1")
    assert facts.atmos is False  # two of the five, so not most of them
    assert _episode_calls(fake) == 1  # one request for all of the show's episodes


def test_season_facts_are_cached_like_any_title(db, fake):
    def read(server):
        return title_facts(server, db, "6101")

    first = run(fake, read)
    fake.requests.clear()
    assert run(fake, read) == first
    assert fake.requests == []
    assert db.execute("SELECT library_key FROM overlay_facts WHERE rating_key = ?", ("6101",)).fetchone()[0] == "91"


def test_library_facts_of_a_show_library_keeps_season_rows(db, fake):
    async def work(server):
        await title_facts(server, db, "6101")
        return await library_facts(server, db, "91", "show")

    facts = run(fake, work)
    assert set(facts) == {"6001"}  # the sample grid reads the shows themselves
    assert facts["6001"].resolution == "4K"
    assert db.execute("SELECT 1 FROM overlay_facts WHERE rating_key = ?", ("6101",)).fetchone() is not None


def _episode(resolution=None, codec=None, channels=None, audio_title="") -> dict:
    if resolution is None and codec is None:
        return {"type": "episode"}
    media: dict = {"videoResolution": resolution, "audioCodec": codec, "audioChannels": channels}
    if audio_title:
        media["Part"] = [{"Stream": [{"streamType": 2, "codec": codec, "displayTitle": audio_title}]}]
    return {"type": "episode", "Media": [media]}


def test_media_from_episodes_takes_the_commonest_value():
    episodes = [_episode("1080", "aac", 2), _episode("1080", "aac", 2), _episode("4k", "truehd", 8)]
    assert media_from_episodes(episodes) == {
        "resolution": "1080P", "hdr": None, "audio_codec": "AAC", "channels": "2.0", "atmos": False, "dts_x": False
    }


def test_media_from_episodes_breaks_a_tie_with_the_better_value():
    episodes = [_episode("1080", "aac", 2), _episode("4k", "truehd", 8)]
    facts = media_from_episodes(episodes)
    assert (facts["resolution"], facts["audio_codec"], facts["channels"]) == ("4K", "TRUEHD", "7.1")


def test_media_from_episodes_ignores_episodes_without_a_value():
    episodes = [_episode(), _episode("4k"), _episode("1080", "aac", 6), _episode("1080", "aac", 6)]
    facts = media_from_episodes(episodes)
    assert (facts["resolution"], facts["audio_codec"], facts["channels"]) == ("1080P", "AAC", "5.1")


def test_media_from_episodes_atmos_when_most_episodes_have_it():
    atmos = _episode("4k", "eac3", 6, "Dolby Digital Plus with Dolby Atmos 5.1")
    plain = _episode("4k", "eac3", 6)
    assert media_from_episodes([atmos, atmos, plain])["atmos"] is True
    assert media_from_episodes([atmos, plain, plain])["atmos"] is False
    assert media_from_episodes([])["atmos"] is False


def test_media_from_episodes_dts_x_when_most_episodes_have_it():
    dts_x = _episode("4k", "dca", 8, "DTS:X 7.1")
    assert media_from_episodes([dts_x])["dts_x"] is True
    assert media_from_episodes([dts_x, _episode("4k", "dca", 8)])["dts_x"] is False
