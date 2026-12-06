"""When Studio redraws on its own (overlay engine plan, Phase 5 step 3): imports, style saves, the nightly check.

Contract stubs: the p5-triggers task fills these in. Each queues passes through ``Passes.request`` and never raises into
its caller (an import poll, a save, a task): a pass that can't be queued is logged.
"""

from datetime import datetime
from typing import Any

from .passes import Passes


async def after_imports(passes: Passes, kind: str, records: list[dict[str, Any]], now: datetime) -> None:
    """Radarr/Sonarr imported ``records``: draw those titles once Plex has them."""


def after_library_style_saved(passes: Passes, library: str) -> None:
    """A library's style or option values were saved: redraw that library."""


def after_style_file_saved(passes: Passes, style_id: str) -> None:
    """A style file was saved: redraw every library that uses it."""


async def nightly_check(passes: Passes) -> None:
    """The nightly built-in task: an apply pass on every library Studio draws."""
