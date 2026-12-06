"""The global overlay engine switch: Kometa or Starr Studio draws every library's overlays (docs/plans/overlay-engine.md, 3.5).

Switching to Studio: Studio puts back any posters of its own, sets ``remove_overlays: true`` on each library with
``overlay_files`` and queues an overlays-only Kometa run, which puts Kometa's originals back. When that run ends
cleanly (``before_run`` hands the runner an after step for it), those libraries' ``overlay_files`` and
``remove_overlays`` come out of config.yml, kept in the setting to put back later. Studio then draws nothing until a
library's style is applied.

Switching back: Studio puts back every poster it drew, the kept ``overlay_files`` go back into config.yml, and an
overlays-only Kometa run draws them.

The state is one setting, so a restart mid-switch is seen (``recover``) and the switch can simply be started again:
every step is safe to repeat.
"""

import asyncio
import logging
import sqlite3
from typing import Any, Literal

import httpx

from ..config_sections import read_document, save_section
from ..db import get_setting, set_setting
from ..kometa_command import RunRequest
from ..runner import FINISHED
from ..settings import Settings
from .apply import Context, restore
from .originals import OriginalsStore

log = logging.getLogger(__name__)

SETTING = "overlays.engine"
Engine = Literal["kometa", "studio"]
NAMES = {"kometa": "Kometa", "studio": "Starr Studio"}


def state(db: sqlite3.Connection) -> dict[str, Any]:
    """engine; switching_to (None when settled); step: restoring or kometa_run; done/total while restoring; run_id; error; saved overlay_files."""
    return {"engine": "kometa", "switching_to": None, "step": None, "done": 0, "total": 0, "run_id": None, "error": None, "saved": {}} | (
        get_setting(db, SETTING) or {}
    )


def engine(db: sqlite3.Connection) -> Engine:
    return state(db)["engine"]


def _save(db: sqlite3.Connection, **changes: Any) -> dict[str, Any]:
    current = state(db) | changes
    set_setting(db, SETTING, current)
    return current


def kometa_overlay_libraries(settings: Settings) -> dict[str, list]:
    """config.yml libraries that have overlay_files, with them as plain data."""
    libraries = (read_document(settings.kometa_config) or {}).get("libraries") or {}
    return {name: body["overlay_files"] for name, body in libraries.items() if isinstance(body, dict) and body.get("overlay_files")}


class EngineSwitch:
    def __init__(self, db: sqlite3.Connection, settings: Settings, writer, runner, http: httpx.AsyncClient, plex) -> None:
        self.db = db
        self.settings = settings
        self.writer = writer
        self.runner = runner
        self.http = http
        self.plex = plex  # () -> PlexServer, Kometa's Plex
        self._task: asyncio.Task | None = None

    def recover(self) -> None:
        """A switch cut off by a restart while restoring: say so, so it can be started again."""
        current = state(self.db)
        if current["switching_to"] and current["step"] == "restoring":
            _save(self.db, error="Studio stopped during the switch. Start it again to finish.")

    def status(self) -> dict[str, Any]:
        current = state(self.db)
        if current["switching_to"] and current["step"] == "kometa_run" and current["run_id"] is not None and not current["error"]:
            row = self.db.execute("SELECT status, error FROM runs WHERE id = ?", (current["run_id"],)).fetchone()
            if row is None or (row["status"] in FINISHED and row["status"] != "succeeded"):
                why = (row["error"] if row else None) or (row["status"] if row else "it's gone")
                current = _save(self.db, error=f"Kometa's run #{current['run_id']} didn't finish ({why}), so the switch isn't done. Start it again.")
        studio = self.db.execute("SELECT COUNT(*) FROM overlay_applied WHERE uploaded_sha256 IS NOT NULL").fetchone()[0]
        return {k: v for k, v in current.items() if k != "saved"} | {
            "busy": self.busy,
            "kometa_libraries": sorted(kometa_overlay_libraries(self.settings)),
            "studio_posters": studio,
        }

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, target: Engine) -> None:
        """Start (or start again) switching to ``target``; also puts leftover Studio posters back when ``target`` is the current engine."""
        if self.busy:
            raise ValueError("A switch is already under way")
        current = state(self.db)
        if current["switching_to"] and current["switching_to"] != target and current["step"] == "kometa_run" and not current["error"]:
            raise ValueError("Wait for Kometa's run to finish the switch first")
        _save(self.db, switching_to=target, step="restoring", done=0, total=0, run_id=None, error=None)
        self._task = asyncio.create_task(self._run(target), name="overlay-engine-switch")

    async def _run(self, target: Engine) -> None:
        try:
            await self._restore_studio_posters()
            if target == "studio":
                await self._to_studio()
            else:
                await self._to_kometa()
        except Exception as error:  # the switch stops where it is; starting it again picks up
            log.exception("Overlay engine switch to %s", target)
            _save(self.db, error=str(getattr(error, "detail", "") or error) or type(error).__name__)  # an HTTPException says why in detail

    async def _restore_studio_posters(self) -> None:
        rows = self.db.execute("SELECT rating_key, library_key FROM overlay_applied WHERE uploaded_sha256 IS NOT NULL ORDER BY library_key").fetchall()
        _save(self.db, total=len(rows), done=0)
        if not rows:
            return
        by_library: dict[str, list[str]] = {}
        for row in rows:
            by_library.setdefault(row["library_key"], []).append(row["rating_key"])
        server = self.plex()
        originals = OriginalsStore(self.settings.data_dir / "overlay-engine" / "originals")
        done, failed = 0, []
        for library_key, keys in by_library.items():
            ctx = Context(server=server, db=self.db, originals=originals, library_key=library_key)
            for start in range(0, len(keys), 50):
                outcomes = await restore(ctx, keys[start : start + 50])
                failed += [o for o in outcomes if o.kind == "error"]
                done += len(outcomes)
                _save(self.db, done=done)
        if failed:
            raise ValueError(f"{len(failed)} of Studio's posters couldn't be put back ({failed[0].title or failed[0].rating_key}: {failed[0].message})")

    async def _to_studio(self) -> None:
        libraries = kometa_overlay_libraries(self.settings)
        if not libraries:
            _save(self.db, engine="studio", switching_to=None, step=None)
            log.info("Overlay engine: Starr Studio now draws overlays (Kometa had none)")
            return
        saved = state(self.db)["saved"] | libraries
        _save(self.db, saved=saved)
        for name in libraries:
            await save_section(self.writer, ("libraries", name), {"remove_overlays": True}, f"Switching overlays to Starr Studio: Kometa puts {name}'s original posters back")
        _save(self.db, step="kometa_run", run_id=None)  # first: the run may start before enqueue returns
        run_id = self.runner.enqueue(RunRequest(mode="overlays", libraries=sorted(libraries)))
        if state(self.db)["step"] == "kometa_run" and state(self.db)["run_id"] is None:
            _save(self.db, run_id=run_id)

    async def _to_kometa(self) -> None:
        saved = state(self.db)["saved"]
        present = (read_document(self.settings.kometa_config) or {}).get("libraries") or {}
        back = {name: files for name, files in saved.items() if name in present}
        for name, files in back.items():
            await save_section(self.writer, ("libraries", name), {"overlay_files": files, "remove_overlays": None}, f"Switching overlays back to Kometa: {name}'s overlay files")
        run_id = self.runner.enqueue(RunRequest(mode="overlays", libraries=sorted(back))) if back else None
        _save(self.db, engine="kometa", switching_to=None, step=None, run_id=run_id, saved={})
        log.info("Overlay engine: Kometa draws overlays again")

    # --- run hook: finishing the switch to Studio after Kometa's run -----------------

    async def before_run(self, request: RunRequest, say) -> Any:
        current = state(self.db)
        run_id = self.runner.current_run_id
        if not (current["switching_to"] == "studio" and current["step"] == "kometa_run" and current["run_id"] in (None, run_id)):
            return None
        _save(self.db, run_id=run_id)

        async def after() -> None:
            if not self.db.execute("SELECT 1 FROM run_events WHERE run_id = ? AND event = 'run_end'", (run_id,)).fetchone():
                _save(self.db, error=f"Kometa's run #{run_id} didn't finish, so the switch isn't done. Start it again.")
                return
            present = (read_document(self.settings.kometa_config) or {}).get("libraries") or {}
            for name in state(self.db)["saved"]:
                if name in present:
                    await save_section(self.writer, ("libraries", name), {"overlay_files": None, "remove_overlays": None}, f"Switched overlays to Starr Studio: Kometa no longer draws {name}'s")
            _save(self.db, engine="studio", switching_to=None, step=None)
            say("Kometa's posters are back to their originals; Starr Studio draws overlays from now on")
            log.info("Overlay engine: Starr Studio now draws overlays")

        return after
