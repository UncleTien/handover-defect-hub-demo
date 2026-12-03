"""Apply a configurable display alias while keeping stored project names available for comparisons."""

import os
import re


def alias_enabled() -> bool:
    return os.getenv("HANDOVER_PROJECT_ALIAS", "on").strip().lower() not in {"off", "0", "false", "no"}


def display_project_name(name: str | None) -> str | None:
    if not name or not alias_enabled():
        return name
    source = os.getenv("PROJECT_ALIAS_SOURCE", "Sample Hospital").strip()
    if not source:
        return name
    display = os.getenv("PROJECT_ALIAS_DISPLAY", "Demo Hospital").strip() or "Demo Hospital"
    return re.sub(rf"(?<!\w){re.escape(source)}(?!\w)", lambda _: display, name, flags=re.IGNORECASE)


class ProjectNames(dict):
    """Map project IDs to display names and retain stored names for comparison rules."""

    def __init__(self, raw: dict):
        super().__init__({key: display_project_name(value) for key, value in raw.items()})
        self.raw = dict(raw)
