from __future__ import annotations

from ..config import Settings
from .base import Page, Source
from .sreality import SrealitySource


def enabled_sources(settings: Settings) -> list[Source]:
    sources: list[Source] = []
    if settings.sources.sreality:
        sources.append(SrealitySource(settings.regions))
    return sources


__all__ = ["Page", "Source", "SrealitySource", "enabled_sources"]
