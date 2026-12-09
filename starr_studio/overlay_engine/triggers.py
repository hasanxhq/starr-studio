"""When Studio redraws on its own (overlay engine plan, Phase 5 step 3): imports, style saves, the nightly check.

Each queues passes through ``Passes.request`` and never raises into its caller (an import poll, a save, a task): a pass
that can't be queued is logged.
"""

import logging
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

from ..arr import item_keys
from ..db import get_setting, set_setting
from ..plex_library import PlexServer, PlexUnavailable
from ..scheduler import parse_utc, utc_text
from .kometa_hold import section_key_for_library
from .passes import DEFAULT_STYLE, Passes, drawn, style_store
from .styles_store import library_style
from .switch import engine

log = logging.getLogger(__name__)

PENDING = "overlays.pending_imports"
PENDING_MAX = timedelta(hours=24)
SEASON = "season"  # Plex /children names the type; "3" is only its number in queries
PLEX_DOWN = (PlexUnavailable, ValueError, OSError, HTTPException)  # HTTPException: Plex not set up (kometa_plex)


def _queue(passes: Passes, library: str, rating_keys: list[str] | None, reason: str) -> None:
    try:
        passes.request(library, "apply", rating_keys, reason)
    except ValueError as error:
        log.warning("Couldn't queue overlay pass on %s: %s", library, error)


def _item_map(all_ids: list[tuple[str, dict[str, str]]], plex_type: str) -> dict[str, str]:
    """``item_keys``-style keys of one library's titles → rating key (movies by TMDb, shows by TVDb and TMDb)."""
    found: dict[str, str] = {}
    for rating_key, ids in all_ids:
        if plex_type == "movie" and ids.get("tmdb"):
            found[f"tmdb-movie:{ids['tmdb']}"] = rating_key
        if plex_type == "show" and ids.get("tmdb"):
            found[f"tmdb-show:{ids['tmdb']}"] = rating_key
        if plex_type == "show" and ids.get("tvdb"):
            found[f"tvdb:{ids['tvdb']}"] = rating_key
    return found


async def _season_keys(server: PlexServer, show_key: str) -> list[str]:
    container = await server._get(f"/library/metadata/{show_key}/children")
    return [str(meta["ratingKey"]) for meta in container.get("Metadata") or [] if str(meta.get("type")) == SEASON]


async def after_imports(passes: Passes, kind: str, records: list[dict[str, Any]], now: datetime) -> None:
    """Radarr/Sonarr imported ``records``: draw those titles once Plex has them."""
    if kind not in ("radarr", "sonarr") or engine(passes.db) != "studio":
        return
    label = "Radarr" if kind == "radarr" else "Sonarr"
    plex_type = "movie" if kind == "radarr" else "show"
    # One pending entry per imported title: its keys joined by "|" (a show has a TVDb and a TMDb key), so a title
    # found by either key leaves the list whole. The prefix says which app imported it.
    prefix = f"{kind}|"
    fresh = {prefix + "|".join(keys) for record in records if (keys := item_keys(kind, record))}
    pending: dict[str, str] = dict(get_setting(passes.db, PENDING) or {})
    for key in fresh:
        pending.setdefault(key, utc_text(now))
    cutoff = now - PENDING_MAX
    for key, first in list(pending.items()):
        if parse_utc(first) < cutoff:
            log.info("Gave up waiting for %s in Plex after import (%s)", key, first)
            pending.pop(key, None)
    mine = sorted(entry for entry in pending if entry.startswith(prefix))
    if not mine or not drawn(passes.db):  # nothing to look for: an idle import poll leaves Plex alone
        set_setting(passes.db, PENDING, pending if drawn(passes.db) else {})
        return
    try:
        server = passes.plex()
        libraries = {lib.key: lib for lib in await server.libraries()}
    except PLEX_DOWN as error:
        set_setting(passes.db, PENDING, pending)
        log.warning("Couldn't read Plex for import overlays: %s", error)
        return
    found_entries: set[str] = set()
    for library in drawn(passes.db):
        try:
            section_key = await section_key_for_library(passes.settings, server, library)
            plex_lib = libraries.get(section_key)
            if plex_lib is None or plex_lib.type != plex_type:
                continue
            all_ids = await server.all_ids(section_key, plex_type)
        except PLEX_DOWN as error:
            log.warning("Couldn't list %s for import overlays: %s", library, error)
            continue
        lookup = _item_map(all_ids, plex_type)
        titles: set[str] = set()
        for entry in mine:
            rating_key = next((lookup[key] for key in entry.split("|")[1:] if key in lookup), None)
            if rating_key is not None:
                titles.add(rating_key)
                found_entries.add(entry)
        rating_keys = set(titles)
        if plex_type == "show":
            for show_key in titles:
                try:
                    rating_keys.update(await _season_keys(server, show_key))
                except PLEX_DOWN as error:
                    log.warning("Couldn't list seasons for show %s in %s: %s", show_key, library, error)
        if titles:
            noun = "title" if len(titles) == 1 else "titles"
            _queue(passes, library, sorted(rating_keys), f"{label} imported {len(titles)} {noun}")
    for entry in found_entries:
        pending.pop(entry, None)
    set_setting(passes.db, PENDING, pending)


def after_library_style_saved(passes: Passes, library: str) -> None:
    """A library's style or option values were saved: redraw that library."""
    if engine(passes.db) != "studio" or library not in drawn(passes.db):
        return
    _queue(passes, library, None, "Style saved")  # whole-library apply: rating_keys None


def after_style_file_saved(passes: Passes, style_id: str) -> None:
    """A style file was saved: redraw every library that uses it."""
    if engine(passes.db) != "studio":
        return
    stored = style_store(passes.settings).get(style_id)
    name = stored.style.name if stored and stored.style else style_id
    reason = f"Style {name} saved"
    for library in drawn(passes.db):
        chosen = library_style(passes.db, library)
        lib_style = chosen["style"] if chosen else DEFAULT_STYLE
        if lib_style == style_id:
            _queue(passes, library, None, reason)


async def nightly_check(passes: Passes) -> None:
    """The nightly built-in task: an apply pass on every library Studio draws."""
    if engine(passes.db) != "studio":
        return
    for library in drawn(passes.db):
        _queue(passes, library, None, "Nightly check")