"""Shipped overlay styles (modern-streaming, glassy, minimal): loading, rules and golden renders."""

import os
from io import BytesIO

import pytest
from PIL import Image, ImageChops, ImageStat

from starr_studio.overlay_engine.facts import TitleFacts
from starr_studio.overlay_engine.render import render_poster
from starr_studio.overlay_engine.rules import resolve
from starr_studio.overlay_engine.styles_store import StyleStore
from tests.test_overlay_render import GOLDEN, poster

NOW = 1_800_000_000
DAY = 86400

SHIPPED_IDS = ["glassy", "minimal", "modern-streaming"]

RICH = TitleFacts(
    rating_key="1",
    type="movie",
    title="Dune: Part Two",
    resolution="4K",
    hdr="DOLBY VISION",
    audio_codec="TRUEHD",
    channels="7.1",
    atmos=True,
    imdb=8.1,
    rt_critic=93,
    rt_audience=88,
    added_at=NOW - 2 * DAY,
)

SPARSE = TitleFacts(
    rating_key="2",
    type="show",
    title="Arcane",
    resolution="1080P",
    audio_codec="AAC",
    imdb=8.1,
    added_at=NOW - 400 * DAY,
)


def _walk(elements):
    for element in elements:
        yield element
        yield from _walk(getattr(element, "children", []))


def test_shipped_styles_load_and_list(tmp_path):
    store = StyleStore(tmp_path / "styles")
    listed = store.list()
    assert [s.id for s in listed] == SHIPPED_IDS
    assert all(s.shipped and s.style is not None and s.error is None for s in listed)


@pytest.mark.parametrize("style_id", SHIPPED_IDS)
def test_shipped_styles_handle_missing_facts(tmp_path, style_id):
    style = StyleStore(tmp_path / "styles").load(style_id)
    bare = TitleFacts(rating_key="3", type="show", title="Bare")
    resolved = resolve(style, bare, now=NOW)
    if style_id == "modern-streaming":
        assert [e.id for e in resolved] == ["band"]
    else:
        assert resolved == []


def test_minimal_corners_and_rating_choices(tmp_path):
    store = StyleStore(tmp_path / "styles")
    style = store.load("minimal")
    for corner in ("top_left", "top_right", "bottom_left", "bottom_right"):
        out = resolve(style, RICH, {"corner": corner}, now=NOW)
        assert [e.id for e in out] == [corner]
    assert [e.text for e in _walk(resolve(style, RICH, {"rating": "rt_critic"}, now=NOW)) if e.type == "text"] == ["DOLBY VISION", "4K", "93%"]
    assert [e.text for e in _walk(resolve(style, RICH, {"rating": "none"}, now=NOW)) if e.type == "text"] == ["DOLBY VISION", "4K"]


def test_glassy_ratings_and_new_option(tmp_path):
    style = StyleStore(tmp_path / "styles").load("glassy")
    all_four = TitleFacts(
        rating_key="4", type="movie", title="All", resolution="4K", hdr="HDR10",
        audio_codec="DTS-HD MA", dts_x=True, channels="7.1",
        imdb=8.1, rt_critic=93, rt_audience=88, tmdb=7.9, added_at=NOW - DAY,
    )
    out = resolve(style, all_four, {"ratings": ["imdb", "rt_critic", "rt_audience", "tmdb"], "new_days": 0}, now=NOW)
    assert "new" not in [e.id for e in out]
    assert "scores" in [e.id for e in out]
    texts = [e.text for e in _walk(out) if e.type == "text"]
    assert texts == ["4K", "8.1", "93%", "88%", "7.9", "HDR10", "DTS:X 7.1"]


@pytest.mark.parametrize("style_id", SHIPPED_IDS)
@pytest.mark.parametrize(("case", "facts"), [("rich", RICH), ("sparse", SPARSE)])
def test_shipped_golden_images(tmp_path, style_id, case, facts):
    style = StyleStore(tmp_path / "styles").load(style_id)
    jpeg = render_poster(resolve(style, facts, now=NOW), poster())
    got = Image.open(BytesIO(jpeg))
    assert got.size == (1000, 1500)
    golden = GOLDEN / f"shipped-{style_id}-{case}.png"
    if os.environ.get("UPDATE_GOLDEN"):
        golden.parent.mkdir(parents=True, exist_ok=True)
        got.save(golden)
    r, g, b = ImageChops.difference(got.convert("RGB"), Image.open(golden).convert("RGB")).split()
    diff = ImageChops.lighter(r, ImageChops.lighter(g, b))
    mean, off = ImageStat.Stat(diff).mean[0], sum(diff.histogram()[41:]) / (1000 * 1500)
    assert mean < 1 and off < 0.002, f"{style_id}-{case}: mean {mean:.2f}, {off:.4%} pixels off"
