"""Which Plex items a whole-library pass draws on (docs/plans/overlay-engine.md, Phase 5)."""

from ..plex_library import PlexServer

SEASON_TYPE = "3"  # Plex's metadata type for a show's season
_PAGE = 500


async def library_titles(server: PlexServer, library_key: str) -> list[str]:
    """Rating keys of every poster a pass draws on in this Plex section: each movie, or each show and each of its seasons."""
    found = next((library for library in await server.libraries() if library.key == library_key), None)
    if found is None or found.type not in ("movie", "show"):
        return []
    keys = [rating_key for rating_key, _ in await server.all_ids(library_key, found.type)]
    if found.type == "show":
        keys += await season_keys(server, library_key)
    return keys


async def season_keys(server: PlexServer, library_key: str) -> list[str]:
    """Rating keys of every season in a show section, from the section's own season listing (a page at a time, not a request per show)."""
    keys: list[str] = []
    start = 0
    while True:
        container = await server._get(
            f"/library/sections/{library_key}/all",
            {"type": SEASON_TYPE, "X-Plex-Container-Start": str(start), "X-Plex-Container-Size": str(_PAGE)},
        )
        batch = container.get("Metadata") or []
        keys += [str(m["ratingKey"]) for m in batch]
        total = int(container.get("totalSize", container.get("size", 0)) or 0)
        start += len(batch)
        if not batch or start >= total:
            return keys
