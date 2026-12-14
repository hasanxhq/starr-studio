"""Whole-library overlay passes (overlay_engine/passes.py): queueing, merging, the Maintainerr guard, progress and results."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from starr_studio.db import get_setting, open_database, set_setting
from starr_studio.overlay_engine import passes as passes_module
from starr_studio.overlay_engine.apply import Outcome
from starr_studio.overlay_engine.passes import LAST, Passes, drawn
from starr_studio.settings import Settings
from tests.test_overlays import make_client


def make(tmp_path, *, studio=True, maintainerr=None):
    db = open_database(tmp_path / "studio.db")
    if studio:
        set_setting(db, "overlays.engine", {"engine": "studio"})
    settings = Settings(data_dir=tmp_path / "data", kometa_config=None)
    return Passes(db, settings, None, lambda: SimpleNamespace(collection_items=collection_items), maintainerr), db


async def collection_items(rating_key, start, size):
    items = [SimpleNamespace(rating_key="2")] if start == 0 else []
    return items, 1


@pytest.fixture
def fakes(monkeypatch):
    calls = []

    async def section_key(settings, server, library):
        return "90"

    async def titles(server, library_key):
        return [str(n) for n in range(1, 121)]  # 120 titles: three chunks

    async def apply(ctx, keys, style, style_id, values, excluded, *, force=False):
        calls.append(("apply", list(keys), style_id, force, set(excluded)))
        return [Outcome(k, f"T{k}", "excluded" if k in excluded else ("error" if k == "7" else "draw"), "Plex said no" if k == "7" else "", True) for k in keys]

    async def restore(ctx, keys, *, dry_run=False):
        calls.append(("restore", list(keys)))
        return [Outcome(k, f"T{k}", "restore", "", True) for k in keys]

    monkeypatch.setattr(passes_module, "section_key_for_library", section_key)
    monkeypatch.setattr(passes_module, "library_titles", titles)
    monkeypatch.setattr(passes_module, "apply", apply)
    monkeypatch.setattr(passes_module, "restore", restore)
    monkeypatch.setattr(passes_module, "studio_posters", lambda db, key: ["5", "6"])
    return calls


async def drain(passes: Passes):
    passes.start()
    while passes.waiting or passes.current:
        await asyncio.sleep(0.01)
    await passes.stop()


def test_apply_pass_draws_the_whole_library_in_chunks_and_keeps_the_result(tmp_path, fakes):
    maintainerr = SimpleNamespace(
        connected=lambda: True,
        refresh=lambda: asyncio.sleep(0),
        snapshot=SimpleNamespace(error=None, collections=[SimpleNamespace(active=True, library_key="90", rating_key="c1")]),
    )
    passes, db = make(tmp_path, maintainerr=maintainerr)
    passes.request("Movies", "apply", reason="Apply to library")
    asyncio.run(drain(passes))
    applied = [c for c in fakes if c[0] == "apply"]
    assert [len(c[1]) for c in applied] == [50, 50, 20]
    assert all(c[2] == "modern-streaming" and c[3] is False and c[4] == {"2"} for c in applied)
    last = get_setting(db, LAST)["Movies"]
    assert (last["total"], last["done"], last["error"]) == (120, 120, None)
    assert last["counts"] == {"draw": 118, "excluded": 1, "error": 1}
    assert last["errors"] == ["T7: Plex said no"] and last["reason"] == "Apply to library"


def test_requests_for_a_waiting_library_merge(tmp_path, fakes):
    passes, _ = make(tmp_path)
    first = passes.request("Movies", "apply", ["1"], reason="Radarr imported")
    assert passes.request("Movies", "apply", ["2", "1"], reason="Radarr imported") is first
    assert first.rating_keys == ["1", "2"]
    passes.request("Movies", "apply", None, reason="Nightly check")
    assert first.rating_keys is None and first.reason == "Radarr imported; Nightly check"
    passes.request("Movies", "redraw")
    assert [(p.library, p.action) for p in passes.waiting] == [("Movies", "apply"), ("Movies", "redraw")]


def test_redraw_forces_and_restore_puts_studio_posters_back(tmp_path, fakes):
    passes, _ = make(tmp_path)
    passes.request("Movies", "redraw", ["1"])
    passes.request("Movies", "restore")
    asyncio.run(drain(passes))
    assert fakes == [("apply", ["1"], "modern-streaming", True, set()), ("restore", ["5", "6"])]


def test_only_restore_runs_while_kometa_draws(tmp_path, fakes):
    passes, _ = make(tmp_path, studio=False)
    with pytest.raises(ValueError, match="Kometa draws overlays"):
        passes.request("Movies", "apply")
    passes.request("Movies", "restore")


def test_nothing_is_queued_while_the_engine_is_switching(tmp_path, fakes):
    """A pass uploads posters, and so does the switch's restore. Queueing one mid-switch puts Studio's overlay back."""
    passes, db = make(tmp_path)
    set_setting(db, "overlays.engine", {"engine": "studio", "switching_to": "kometa", "step": "restoring"})
    with pytest.raises(ValueError, match="switch is in progress"):
        passes.request("Movies", "apply", ["1"], reason="Radarr imported")
    with pytest.raises(ValueError, match="switch is in progress"):
        passes.request("Movies", "restore")
    assert passes.waiting == [] and drawn(db) == []


def test_unreadable_maintainerr_fails_the_pass_before_anything_is_drawn(tmp_path, fakes):
    maintainerr = SimpleNamespace(connected=lambda: True, refresh=lambda: asyncio.sleep(0), snapshot=SimpleNamespace(error="timed out", collections=[]))
    passes, db = make(tmp_path, maintainerr=maintainerr)
    passes.request("Movies", "apply")
    asyncio.run(drain(passes))
    assert fakes == []
    assert get_setting(db, LAST)["Movies"]["error"] == "Maintainerr's collections can't be read: timed out"


def test_a_missing_style_is_refused_when_asked(tmp_path, fakes):
    passes, db = make(tmp_path)
    db.execute("INSERT INTO overlay_library_style (library, style, options_json, updated_at) VALUES ('Movies', 'gone', '{}', 1)")
    db.commit()
    with pytest.raises(ValueError, match="doesn't exist any more"):
        passes.request("Movies", "apply")


def test_pass_routes(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        refused = client.post("/api/v1/overlay-engine/libraries/Movies/pass", json={"action": "apply"})
        assert refused.status_code == 409 and "Kometa draws overlays" in refused.json()["detail"]
        assert client.post("/api/v1/overlay-engine/libraries/Nope/pass", json={"action": "restore"}).status_code == 404
        assert client.get("/api/v1/overlay-engine/passes").json() == {"drawn": [], "current": None, "waiting": [], "last": {}}


def test_apply_and_restore_wait_while_the_engine_is_switching(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        set_setting(client.app.state.db, "overlays.engine", {"engine": "studio", "switching_to": "kometa"})
        apply = client.post("/api/v1/overlay-engine/apply", json={"library": "Movies", "rating_keys": ["101"]})
        restore = client.post("/api/v1/overlay-engine/restore", json={"library": "Movies", "rating_keys": ["101"]})
        redraw = client.post("/api/v1/overlay-engine/libraries/Movies/pass", json={"action": "redraw"})
    assert (apply.status_code, restore.status_code, redraw.status_code) == (409, 409, 409)
    assert "switch is in progress" in apply.json()["detail"]
    assert "switch is in progress" in restore.json()["detail"]
    assert "switch is in progress" in redraw.json()["detail"]


def test_no_engine_switch_while_a_pass_waits(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        client.app.state.passes.waiting.append(passes_module.Pass("Movies", "restore", "Restore all"))
        refused = client.post("/api/v1/overlay-engine/engine", json={"engine": "studio"})
        client.app.state.passes.waiting.clear()
    assert refused.status_code == 409 and "Wait for the overlay pass on Movies" in refused.json()["detail"]




def test_whole_library_apply_keeps_a_library_drawn_and_restore_all_stops_it(tmp_path, fakes):
    passes, db = make(tmp_path)
    passes.request("Movies", "apply", ["1"])
    assert drawn(db) == []  # some titles don't make the library drawn
    passes.request("Movies", "apply")
    passes.request("TV Shows", "redraw")
    assert drawn(db) == ["Movies", "TV Shows"]
    passes.request("Movies", "restore")
    assert drawn(db) == ["TV Shows"]


def test_a_title_that_left_a_maintainerr_overlay_collection_waits_for_its_next_overlay_run(tmp_path):
    """Maintainerr takes a countdown off only in an overlay run: until one finishes, drawing would keep the countdown."""
    db = open_database(tmp_path / "studio.db")
    members = {"c1": ["2", "3"]}
    finished: list[float | None] = [None]

    async def items(rating_key, start, size):
        keys = members[rating_key] if start == 0 else []
        return [SimpleNamespace(rating_key=key) for key in keys], len(members[rating_key])

    async def overlays_finished_at():
        return finished[0]

    service = SimpleNamespace(
        connected=lambda: True,
        refresh=lambda: asyncio.sleep(0),
        overlays_finished_at=overlays_finished_at,
        snapshot=SimpleNamespace(error=None, collections=[SimpleNamespace(active=True, overlays=True, library_key="90", rating_key="c1")]),
    )
    server = SimpleNamespace(collection_items=items)

    def excluded():
        return asyncio.run(passes_module.maintainerr_excluded(service, server, "90", db))

    assert excluded() == {"2", "3"}
    members["c1"] = ["2"]  # "3" left; its countdown stays until Maintainerr runs
    assert excluded() == {"2", "3"}
    finished[0] = 0.0  # a run that finished before Studio last saw it there doesn't count
    assert excluded() == {"2", "3"}
    finished[0] = 9e9  # one that finished after Studio noticed it had left does
    assert excluded() == {"2"}
    stored = get_setting(db, passes_module.SEEN_IN_MAINTAINERR)
    assert set(stored) == {"90"}
    assert set(stored["90"]) == {"2"}
    assert "left" not in stored["90"]["2"]


def test_a_maintainerr_run_while_the_title_is_still_in_does_not_end_the_wait(tmp_path):
    """The run has to finish after the title left. One that finished while it was still a member left the countdown on."""
    db = open_database(tmp_path / "studio.db")
    members = {"c1": ["3"]}
    finished: list[float | None] = [None]

    async def items(rating_key, start, size):
        keys = members[rating_key] if start == 0 else []
        return [SimpleNamespace(rating_key=key) for key in keys], len(members[rating_key])

    async def overlays_finished_at():
        return finished[0]

    service = SimpleNamespace(
        connected=lambda: True,
        refresh=lambda: asyncio.sleep(0),
        overlays_finished_at=overlays_finished_at,
        snapshot=SimpleNamespace(error=None, collections=[SimpleNamespace(active=True, overlays=True, library_key="90", rating_key="c1")]),
    )
    server = SimpleNamespace(collection_items=items)

    def excluded():
        return asyncio.run(passes_module.maintainerr_excluded(service, server, "90", db, {"3"}))

    assert excluded() == {"3"}
    finished[0] = time.time() + 3600  # finished after the last sighting, but the title hasn't left yet
    assert excluded() == {"3"}
    members["c1"] = []
    assert excluded() == {"3"}  # just noticed: that earlier run did not take the countdown off
    finished[0] = 0.0
    assert excluded() == {"3"}
    finished[0] = time.time() + 3600  # a run after Studio noticed
    assert excluded() == set()


def test_a_pass_on_another_library_does_not_forget_a_maintainerr_title(tmp_path):
    """Sightings are per library. A TV pass must not drop a movie that is still in Maintainerr, or the next Movies pass draws over the countdown."""
    db = open_database(tmp_path / "studio.db")
    set_setting(db, passes_module.SEEN_IN_MAINTAINERR, {"3": 1.0})  # saved before sightings were kept per library
    members = {"c1": ["3"], "c2": ["8"]}
    finished: list[float | None] = [time.time() + 3600]

    async def items(rating_key, start, size):
        keys = members[rating_key] if start == 0 else []
        return [SimpleNamespace(rating_key=key) for key in keys], len(members[rating_key])

    async def overlays_finished_at():
        return finished[0]

    service = SimpleNamespace(
        connected=lambda: True,
        refresh=lambda: asyncio.sleep(0),
        overlays_finished_at=overlays_finished_at,
        snapshot=SimpleNamespace(
            error=None,
            collections=[
                SimpleNamespace(active=True, overlays=True, library_key="90", rating_key="c1"),
                SimpleNamespace(active=True, overlays=True, library_key="91", rating_key="c2"),
            ],
        ),
    )
    server = SimpleNamespace(collection_items=items)

    def excluded(library_key, own):
        return asyncio.run(passes_module.maintainerr_excluded(service, server, library_key, db, own))

    assert excluded("91", {"8"}) == {"8"}  # TV's pass claims only its own titles
    assert "3" in get_setting(db, passes_module.SEEN_IN_MAINTAINERR).get("", {})
    assert excluded("90", {"3"}) == {"3"}
    stored = get_setting(db, passes_module.SEEN_IN_MAINTAINERR)
    assert "3" in stored["90"]
    assert "" not in stored
    members["c1"] = []
    assert excluded("91", {"8"}) == {"8"}
    assert "3" in excluded("90", {"3"})  # the movie left, and the TV pass didn't forget it
    assert "3" in get_setting(db, passes_module.SEEN_IN_MAINTAINERR)["90"]


def test_titles_waiting_on_maintainerr_are_released_when_it_is_disconnected(tmp_path):
    db = open_database(tmp_path / "studio.db")
    set_setting(db, passes_module.SEEN_IN_MAINTAINERR, {"3": 1.0})
    service = SimpleNamespace(connected=lambda: False, snapshot=SimpleNamespace(error=None, collections=[]))
    assert asyncio.run(passes_module.maintainerr_excluded(service, SimpleNamespace(), "90", db)) == set()


def test_maintainerr_overlay_status_counts_only_a_finished_run(tmp_path):
    from starr_studio.maintainerr import Maintainerr

    answers = iter([
        {"status": "idle", "lastRun": "2026-12-09T10:00:00.000Z"},
        {"status": "running", "lastRun": "2026-12-09T10:00:00.000Z"},
        {"status": "error", "lastRun": "2026-12-09T10:00:00.000Z"},
        {"status": "idle", "lastRun": None},
    ])

    async def call(method, path, *args, **kwargs):
        assert (method, path) == ("GET", "/api/overlays/status")
        return next(answers)

    service = Maintainerr.__new__(Maintainerr)
    service._call = call
    got = [asyncio.run(service.overlays_finished_at()) for _ in range(4)]
    assert got == [1796810400.0, None, None, None]
