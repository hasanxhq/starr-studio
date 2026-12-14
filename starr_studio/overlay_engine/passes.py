"""Whole-library passes: Studio draws a library's style on every title, in the background (overlay engine plan, Phase 5).

One pass runs at a time; the rest wait in order. A pass is one library and one action:

- ``apply``: draw what changed (``apply.apply``: up-to-date titles are skipped, replaced posters become new originals);
- ``redraw``: draw every title again (Repair, ``force``);
- ``restore``: put the originals back.

``rating_keys`` narrows a pass to some titles (an import); without it the pass takes the whole library
(``titles.library_titles``). A request for a library that already waits is merged into it, so a burst of imports or saves
makes one pass. Titles in Maintainerr's collections are skipped (its overlays win). A title that leaves one is drawn once a
Maintainerr overlay run has finished after a pass noticed it was gone: a run that finished while it was still in the
collection has not taken the countdown off, and each library keeps its own list so a pass on another library can't forget
it. ``apply`` and ``redraw`` need Starr Studio to be the engine. Progress and the last pass of each library are in
``status()``; the last ones are kept in a setting so they survive a restart.
"""

import asyncio
import logging
import sqlite3
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

import httpx

from ..db import get_setting, set_setting
from ..overlays_routes import backup_folder
from ..plex_library import PlexServer, PlexUnavailable
from ..settings import Settings
from .apply import Context, apply, restore, studio_posters
from .kometa_hold import section_key_for_library
from .originals import OriginalsStore
from .style import Style, StyleError
from .styles_store import StyleStore, library_style
from .switch import engine, switching_message
from .titles import library_titles

log = logging.getLogger(__name__)

Action = Literal["apply", "redraw", "restore"]
LAST = "overlays.passes.last"
SEEN_IN_MAINTAINERR = "overlays.seen_in_maintainerr"  # {library key: {rating key: {"seen": unix, "left": unix?}}}
DRAWN = "overlays.drawn_libraries"  # libraries Studio keeps drawn: triggers and the nightly check act on these only
CHUNK = 50  # titles per apply/restore call: progress moves and a stop is quick
DEFAULT_STYLE = "modern-streaming"


@dataclass
class Pass:
    library: str
    action: Action
    reason: str  # why it runs, for the UI and the log: "Apply to library", "Radarr imported 2 titles", "Nightly check"
    rating_keys: list[str] | None = None  # None: the whole library
    total: int = 0
    done: int = 0
    counts: dict[str, int] = field(default_factory=dict)  # outcomes by kind (draw, skip, excluded, error …)
    errors: list[str] = field(default_factory=list)  # up to 5 "Title: message" lines
    started_at: int | None = None
    finished_at: int | None = None
    error: str | None = None  # the whole pass failed (Plex down, no style …)

    def public(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if k != "rating_keys"} | {"titles": len(self.rating_keys) if self.rating_keys is not None else None}


def style_store(settings: Settings) -> StyleStore:
    base = settings.kometa_config.parent if settings.kometa_config else settings.data_dir
    return StyleStore(base / "studio" / "styles")


def library_style_for(settings: Settings, db: sqlite3.Connection, library: str) -> tuple[Style, str, dict[str, Any]]:
    """The library's chosen style (Modern streaming until one is saved), its id and option values. Raises ValueError."""
    chosen = library_style(db, library) or {"style": DEFAULT_STYLE, "values": {}}
    try:
        style = style_store(settings).load(chosen["style"])
    except KeyError:
        raise ValueError(f"{library}'s style {chosen['style']!r} doesn't exist any more") from None
    except StyleError as error:
        raise ValueError(f"{library}'s style {chosen['style']!r} doesn't load: {error}") from None
    return style, chosen["style"], chosen["values"]


async def maintainerr_excluded(
    service, server: PlexServer, library_key: str, db: sqlite3.Connection, own_keys: set[str] | None = None
) -> set[str]:
    """Rating keys Studio leaves to Maintainerr in this section: those in its active collections (the last ones known,
    even when it isn't connected now), and those that left one of its overlay collections until an overlay run finishes
    after a pass noticed they were gone. Maintainerr takes a countdown off only in a run, and only for titles that have
    already left, so a run that finished while the title was still in the collection doesn't count. ``own_keys`` are
    this library's titles (a pass that's about to draw them), so a sighting saved before they were tracked per library
    is claimed here and not by another library's pass. Raises ValueError when Maintainerr is connected but its
    collections can't be read: drawing then could cover its overlays."""
    if service is None:
        return set()
    if service.connected():
        await service.refresh()
        if service.snapshot.error:
            raise ValueError(f"Maintainerr's collections can't be read: {service.snapshot.error}")
    excluded: set[str] = set()
    overlaid: set[str] = set()
    for collection in service.snapshot.collections:
        if not collection.active or collection.library_key != library_key or not collection.rating_key:
            continue
        keys: set[str] = set()
        start = 0
        while True:
            items, total = await server.collection_items(collection.rating_key, start, CHUNK)
            keys.update(item.rating_key for item in items)
            start += len(items)
            if start >= total or not items:
                break
        excluded |= keys
        if getattr(collection, "overlays", False):
            overlaid |= keys
    return excluded | await _left_maintainerr(service, db, library_key, excluded, overlaid, own_keys)


def _sighting(value: Any) -> dict[str, float] | None:
    """One remembered sighting: ``{"seen": unix}`` and, once a pass found the title gone, ``{"left": unix}``."""
    if isinstance(value, bool):  # bool is an int; it isn't a timestamp
        return None
    if isinstance(value, (int, float)):
        return {"seen": float(value)}
    if isinstance(value, dict) and isinstance(value.get("seen"), (int, float)) and not isinstance(value.get("seen"), bool):
        record = {"seen": float(value["seen"])}
        left = value.get("left")
        if isinstance(left, (int, float)) and not isinstance(left, bool):
            record["left"] = float(left)
        return record
    return None


def _seen_by_library(stored: Any) -> dict[str, dict[str, dict[str, float]]]:
    """The setting as ``{library key: {rating key: sighting}}``.

    The first version stored one map of rating key to time for every library. Those sightings sit under ``""`` until
    the library they belong to claims them, so a pass on another library can't decide they have left.
    """
    if not isinstance(stored, dict) or not stored:
        return {}
    if all(isinstance(value, dict) for value in stored.values()):
        libraries: dict[str, dict[str, dict[str, float]]] = {}
        for library, entries in stored.items():
            if not isinstance(entries, dict):
                continue
            bucket = {str(key): record for key, value in entries.items() if (record := _sighting(value)) is not None}
            if bucket:
                libraries[str(library)] = bucket
        return libraries
    legacy = {str(key): record for key, value in stored.items() if (record := _sighting(value)) is not None}
    return {"": legacy} if legacy else {}


async def _left_maintainerr(
    service,
    db: sqlite3.Connection,
    library_key: str,
    excluded: set[str],
    overlaid: set[str],
    own_keys: set[str] | None,
) -> set[str]:
    """Titles that left a Maintainerr overlay collection in this library and may still wear its countdown.

    The wait starts when a pass first finds the title gone, and ends when an overlay run finishes after that. A run
    that finished while the title was still in the collection did not take the countdown off, and another library's
    pass doesn't have this library's titles, so it can't end the wait either.
    """
    now = time.time()
    stores = _seen_by_library(get_setting(db, SEEN_IN_MAINTAINERR) or {})
    seen = stores.get(library_key, {})
    legacy = stores.get("", {})
    claimable = set(overlaid) | set(excluded) | set(own_keys or ())
    for key in list(legacy):
        if key in claimable:
            seen.setdefault(key, legacy.pop(key))
    for key in overlaid:
        seen[key] = {"seen": now}  # back in the collection: the wait starts again the next time it leaves

    pending = [key for key in seen if key not in excluded]
    finished: float | None = None
    if pending and service.connected() and any("left" in seen[key] for key in pending):
        try:
            # shortcut: compares Maintainerr's clock with Studio's; fine on one host, skewed clocks wait a little longer or less
            finished = await service.overlays_finished_at()
        except Exception as error:  # can't tell: keep waiting
            log.info("Maintainerr's overlay status can't be read (%s); titles that left its collections stay waiting", error)
            finished = None
    left: set[str] = set()
    for key in pending:
        record = seen[key]
        if "left" not in record:
            record["left"] = now  # first time this library's pass found it gone: a run already finished may predate that
            if service.connected():
                left.add(key)
            continue
        if not service.connected():
            continue  # nothing is connected to take the countdown off
        if finished is not None and finished > record["left"]:
            del seen[key]
            continue
        left.add(key)

    if seen:
        stores[library_key] = seen
    else:
        stores.pop(library_key, None)
    if legacy:
        stores[""] = legacy
    else:
        stores.pop("", None)
    set_setting(db, SEEN_IN_MAINTAINERR, stores)
    return left


def drawn(db: sqlite3.Connection) -> list[str]:
    """Libraries Studio keeps drawn: a whole-library apply or redraw adds one, a whole-library restore takes it out."""
    return list(get_setting(db, DRAWN) or [])


def _set_drawn(db: sqlite3.Connection, library: str, on: bool) -> None:
    libraries = set(drawn(db))
    set_setting(db, DRAWN, sorted(libraries | {library} if on else libraries - {library}))


class Passes:
    def __init__(self, db: sqlite3.Connection, settings: Settings, http: httpx.AsyncClient, plex, maintainerr=None) -> None:
        self.db = db
        self.settings = settings
        self.http = http
        self.plex = plex  # () -> PlexServer (Kometa's Plex); raises when Plex isn't set up
        self.maintainerr = maintainerr
        self.current: Pass | None = None
        self.waiting: list[Pass] = []
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="overlay-passes")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def status(self) -> dict[str, Any]:
        return {
            "drawn": drawn(self.db),
            "current": self.current.public() if self.current else None,
            "waiting": [p.public() for p in self.waiting],
            "last": get_setting(self.db, LAST) or {},
        }

    def request(self, library: str, action: Action = "apply", rating_keys: list[str] | None = None, reason: str = "") -> Pass:
        """Queue a pass (or merge it into one that waits for this library and action). Raises ValueError when it can't run."""
        if message := switching_message(self.db):
            raise ValueError(message)  # a pass uploads posters; the switch is already doing that
        if action != "restore" and engine(self.db) != "studio":
            raise ValueError("Kometa draws overlays. Switch to Starr Studio in Settings → General first.")
        library_style_for(self.settings, self.db, library)  # a missing or broken style says so now
        for waiting in self.waiting:
            if waiting.library == library and waiting.action == action:
                if rating_keys is None:
                    _set_drawn(self.db, library, action != "restore")
                if waiting.rating_keys is not None:
                    waiting.rating_keys = None if rating_keys is None else sorted(set(waiting.rating_keys) | set(rating_keys))
                waiting.reason = waiting.reason if waiting.reason == reason else f"{waiting.reason}; {reason}"
                return waiting
        if rating_keys is None:
            _set_drawn(self.db, library, action != "restore")
        queued = Pass(library, action, reason or {"apply": "Apply", "redraw": "Redraw all", "restore": "Restore all"}[action], rating_keys)
        self.waiting.append(queued)
        self._wake.set()
        return queued

    async def _loop(self) -> None:
        while True:
            if not self.waiting:
                self._wake.clear()
                await self._wake.wait()
                continue
            job = self.waiting.pop(0)
            self.current = job
            job.started_at = int(time.time())
            try:
                await self._run(job)
            except (PlexUnavailable, OSError, ValueError, httpx.HTTPError) as error:
                job.error = str(error) or type(error).__name__
            except Exception as error:  # a surprise must not stop later passes
                log.exception("Overlay pass on %s", job.library)
                job.error = str(error) or type(error).__name__
            job.finished_at = int(time.time())
            log.info("Overlay engine: %s pass on %s (%s) %s: %s", job.action, job.library, job.reason, "failed" if job.error else "done", job.error or job.counts)
            set_setting(self.db, LAST, (get_setting(self.db, LAST) or {}) | {job.library: job.public()})
            self.current = None

    async def _run(self, job: Pass) -> None:
        server = self.plex()
        library_key = await section_key_for_library(self.settings, server, job.library)
        ctx = Context(
            server=server,
            db=self.db,
            originals=OriginalsStore(self.settings.data_dir / "overlay-engine" / "originals"),
            library_key=library_key,
            kometa_backups=backup_folder(self.settings.kometa_config, job.library) if self.settings.kometa_config else None,
        )
        if job.action == "restore":
            keys = job.rating_keys if job.rating_keys is not None else studio_posters(self.db, library_key)
        else:
            if engine(self.db) != "studio":
                raise ValueError("Kometa draws overlays now, so this pass didn't run")
            style, style_id, values = library_style_for(self.settings, self.db, job.library)
            keys = job.rating_keys if job.rating_keys is not None else await library_titles(server, library_key)
            excluded = await maintainerr_excluded(self.maintainerr, server, library_key, self.db, set(keys))
        job.total = len(keys)
        counts: Counter[str] = Counter()
        for start in range(0, len(keys), CHUNK):
            chunk = keys[start : start + CHUNK]
            if job.action == "restore":
                outcomes = await restore(ctx, chunk)
            else:
                outcomes = await apply(ctx, chunk, style, style_id, values, excluded, force=job.action == "redraw")
            for outcome in outcomes:
                counts[outcome.kind] += 1
                if outcome.kind == "error" and len(job.errors) < 5:
                    job.errors.append(f"{outcome.title or outcome.rating_key}: {outcome.message}")
            job.done += len(chunk)
            job.counts = dict(counts)
