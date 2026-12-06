"""The global overlay engine switch: GET/POST /api/v1/overlay-engine/engine (docs/plans/overlay-engine.md, 3.5)."""

import json
import time

from ruamel.yaml import YAML

from fakeplex import FakePlex

from starr_studio.overlay_engine.apply import Outcome
from tests.test_overlays import finished, make_client

ENGINE = "/api/v1/overlay-engine/engine"


def settled(client, until, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get(ENGINE).json()
        if until(status):
            return status
        time.sleep(0.05)
    raise AssertionError(f"switch stuck: {status}")


def movies(config):
    return YAML(typ="safe").load((config / "config.yml").read_text())["libraries"]["Movies"] or {}


def block_kometa(config):
    """The fake Kometa waits for a file, so the test can add Kometa's run_end first."""
    gate = config / "go"
    (config / "fake.json").write_text(json.dumps({"lines": ["Kometa ran"], "wait_for": str(gate), "after": ["done"]}))
    return gate


def test_kometa_draws_by_default_and_studio_apply_is_refused(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        status = client.get(ENGINE).json()
        assert (status["engine"], status["switching_to"], status["kometa_libraries"]) == ("kometa", None, ["Movies"])
        refused = client.post("/api/v1/overlay-engine/apply", json={"library": "Movies", "rating_keys": ["101"]})
    assert refused.status_code == 409
    assert "Settings → General" in refused.json()["detail"]


def test_switching_to_studio_and_back(tmp_path):
    client, config = make_client(tmp_path)
    gate = block_kometa(config)
    with client:
        assert client.post(ENGINE, json={"engine": "studio"}).status_code == 202
        status = settled(client, lambda s: s["step"] == "kometa_run")
        # Kometa puts its originals back first; overlay_files stay until its run ends.
        assert movies(config)["remove_overlays"] is True and movies(config)["overlay_files"]
        assert client.get(f"/api/v1/runs/{status['run_id']}").json()["request"]["mode"] == "overlays"
        client.app.state.db.execute("INSERT INTO run_events (run_id, event, payload) VALUES (?, 'run_end', '{}')", (status["run_id"],))
        client.app.state.db.commit()
        gate.touch()
        assert finished(client, status["run_id"])["status"] == "succeeded"
        status = settled(client, lambda s: s["switching_to"] is None)
        assert status["engine"] == "studio" and status["error"] is None
        assert "overlay_files" not in movies(config) and "remove_overlays" not in movies(config)
        assert "library_name: Series" in (config / "config.yml").read_text()  # the rest of config.yml is left as it was

        assert client.post(ENGINE, json={"engine": "kometa"}).status_code == 202
        status = settled(client, lambda s: s["switching_to"] is None)
        assert status["engine"] == "kometa"
        assert movies(config)["overlay_files"] == [{"file": "config/overlays.yml"}]
        assert client.get(f"/api/v1/runs/{status['run_id']}").json()["request"]["libraries"] == ["Movies"]


def test_a_run_that_does_not_finish_leaves_the_switch_unfinished(tmp_path):
    client, config = make_client(tmp_path)
    with client:
        client.post(ENGINE, json={"engine": "studio"})
        status = settled(client, lambda s: s["step"] == "kometa_run")
        finished(client, status["run_id"])  # no run_end from this Kometa
        status = settled(client, lambda s: s["error"])
    assert status["engine"] == "kometa" and status["switching_to"] == "studio"
    assert "didn't finish" in status["error"]
    assert movies(config)["overlay_files"]  # still Kometa's, so nothing is lost


def test_studio_posters_that_cannot_be_put_back_stop_the_switch(tmp_path, monkeypatch):
    async def failing_restore(ctx, rating_keys, *, dry_run=False):
        return [Outcome(key, "Dune", "error", "Plex didn't answer", False) for key in rating_keys]

    monkeypatch.setattr("starr_studio.overlay_engine.switch.restore", failing_restore)
    client, config = make_client(tmp_path, fake_plex=FakePlex())
    with client:
        db = client.app.state.db
        db.execute(
            "INSERT INTO overlay_applied (rating_key, library_key, title, original_sha256, uploaded_sha256, "
            "plex_thumb, fingerprint, style, applied_at, restored_at, updated_at) VALUES ('202', '1', 'Dune', ?, ?, NULL, 'fp', 'modern-streaming', 1, NULL, 1)",
            ("a" * 64, "b" * 64),
        )
        db.commit()
        assert client.get(ENGINE).json()["studio_posters"] == 1
        client.post(ENGINE, json={"engine": "studio"})
        status = settled(client, lambda s: s["error"])
        assert "1 of Studio's posters couldn't be put back (Dune: Plex didn't answer)" in status["error"]
        assert client.post(ENGINE, json={"engine": "studio"}).status_code == 202  # can be started again
    assert "remove_overlays" not in movies(config)


def switch_to_studio(client, config):
    """Switch with the fake Kometa finishing cleanly; returns once Studio draws."""
    gate = block_kometa(config)
    client.post(ENGINE, json={"engine": "studio"})
    status = settled(client, lambda s: s["step"] == "kometa_run")
    client.app.state.db.execute("INSERT INTO run_events (run_id, event, payload) VALUES (?, 'run_end', '{}')", (status["run_id"],))
    client.app.state.db.commit()
    gate.touch()
    finished(client, status["run_id"])
    settled(client, lambda s: s["engine"] == "studio" and s["switching_to"] is None)


def test_kometa_runs_no_overlays_while_studio_draws(tmp_path):
    client, config = make_client(tmp_path)
    with client:
        db = client.app.state.db
        db.execute(
            "INSERT INTO schedules (name, request, days, time, timezone, enabled, catch_up, last_fired_at) VALUES (?, ?, 127, '03:00', 'UTC', 1, 'run_once', ?)",
            ("Overlays nightly", json.dumps({"mode": "overlays"}), "2026-12-01T00:00:00Z"),
        )
        db.commit()
        switch_to_studio(client, config)
        assert db.execute("SELECT enabled FROM schedules").fetchone()["enabled"] == 0  # paused while Studio draws

        # Kometa's overlay buttons are refused.
        for action in ("apply", "on", "off"):
            refused = client.post(f"/api/v1/overlays/Movies/{action}")
            assert refused.status_code == 409 and "Starr Studio draws overlays" in refused.json()["detail"]

        # An overlays-only run is refused before Kometa starts.
        run = finished(client, client.post("/api/v1/runs", json={"mode": "overlays"}).json()["id"])
        assert run["status"] == "failed" and "Starr Studio draws overlays" in run["error"]

        # Overlay settings put back by hand are taken out before the next run, and kept for switching back.
        text = (config / "config.yml").read_text().replace("  Movies: {}\n", "  Movies:\n    overlay_files:\n      - default: ribbon\n    reset_overlays: tmdb\n")
        (config / "config.yml").write_text(text)
        (config / "fake.json").write_text(json.dumps({"lines": ["Kometa ran"]}))
        run = finished(client, client.post("/api/v1/runs", json={"mode": "all"}).json()["id"])
        assert run["status"] == "succeeded"
        assert movies(config) == {}
        assert "Kometa's overlay settings for Movies were taken out" in client.app.state.runner.log_path(run["id"]).read_text()

        assert client.post(ENGINE, json={"engine": "kometa"}).status_code == 202
        settled(client, lambda s: s["engine"] == "kometa" and s["switching_to"] is None)
        assert movies(config)["overlay_files"] == [{"default": "ribbon"}]  # the newest ones Kometa had
        assert db.execute("SELECT enabled FROM schedules").fetchone()["enabled"] == 1


def test_studio_posters_do_not_hold_full_runs_while_studio_draws(tmp_path):
    client, config = make_client(tmp_path)
    with client:
        switch_to_studio(client, config)
        db = client.app.state.db
        db.execute(
            "INSERT INTO overlay_applied (rating_key, library_key, title, original_sha256, uploaded_sha256, "
            "plex_thumb, fingerprint, style, applied_at, restored_at, updated_at) VALUES ('202', '1', 'Dune', ?, ?, NULL, 'fp', 'modern-streaming', 1, NULL, 1)",
            ("a" * 64, "b" * 64),
        )
        db.commit()
        (config / "fake.json").write_text(json.dumps({"lines": ["Kometa ran"]}))
        run = finished(client, client.post("/api/v1/runs", json={"mode": "all"}).json()["id"])
    assert run["status"] == "succeeded", run["error"]
