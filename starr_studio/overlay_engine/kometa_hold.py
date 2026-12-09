"""Hold Kometa overlay runs while Studio's overlay engine still has posters on Plex."""

import sqlite3
from typing import Any

import httpx

from ..config_sections import read_section
from ..kometa_command import RunRequest
from ..plex_library import PlexServer, PlexUnavailable
from ..plex_routes import kometa_plex
from ..runner import RunHeld
from ..settings import Settings
from ..wanted import MODE_PARTS
from .apply import studio_posters
from .switch import engine


async def section_key_for_library(settings: Settings, server: PlexServer, library: str) -> str:
    """The Plex section key for a config.yml library (``library_name`` when set, else the library's name)."""
    body = (read_section(settings.kometa_config, "libraries") or {}).get(library)
    plex_name = str(body.get("library_name") or library) if isinstance(body, dict) else library
    for found in await server.libraries():
        if found.title == plex_name:
            return found.key
    raise ValueError(f"Plex has no library called {plex_name!r}")


def _libraries_in_run(settings: Settings, request: RunRequest) -> list[str]:
    if request.libraries:
        return list(request.libraries)
    return list((read_section(settings.kometa_config, "libraries") or {}).keys())


class KometaOverlayHold:
    def __init__(self, db: sqlite3.Connection, settings: Settings, http: httpx.AsyncClient) -> None:
        self.db = db
        self.settings = settings
        self.http = http

    async def before_run(self, request: RunRequest, say: Any) -> None:
        if "overlays" not in MODE_PARTS.get(request.mode, MODE_PARTS["all"]):
            return None
        if not studio_posters(self.db) or engine(self.db) == "studio":
            return None  # while Studio draws, EngineSwitch keeps Kometa's overlays out of every run
        server = kometa_plex(self.settings, self.http)
        try:
            for name in _libraries_in_run(self.settings, request):
                try:
                    key = await section_key_for_library(self.settings, server, name)
                except ValueError:
                    # Plex has no library by this name (renamed or removed). Kometa won't find it either,
                    # so this run can't draw on Studio's posters there. A later library still can.
                    say(f"{name} isn't on this Plex server, so Kometa won't draw overlays there")
                    continue
                if studio_posters(self.db, key):
                    count = len(studio_posters(self.db, key))
                    raise RunHeld(
                        f"Studio's overlay engine has its posters on {count} titles in {name}. "
                        "Restore them before Kometa draws overlays there."
                    )
        except RunHeld:
            raise
        except (PlexUnavailable, OSError):
            total = len(studio_posters(self.db))
            raise RunHeld(
                f"Studio's overlay engine has its posters on {total} titles and Plex didn't answer, "
                "so this overlay run waits."
            ) from None
        return None
