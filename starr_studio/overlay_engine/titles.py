"""Which Plex items a whole-library pass draws on (docs/plans/overlay-engine.md, Phase 5)."""

from ..plex_library import PlexServer


async def library_titles(server: PlexServer, library_key: str) -> list[str]:
    """Rating keys of every poster a pass draws on in this Plex section: each movie, or each show."""
    found = next((library for library in await server.libraries() if library.key == library_key), None)
    if found is None or found.type not in ("movie", "show"):
        return []
    return [rating_key for rating_key, _ in await server.all_ids(library_key, found.type)]
