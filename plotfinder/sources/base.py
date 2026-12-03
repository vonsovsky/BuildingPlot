from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..http import PoliteClient
from ..models import Listing


@dataclass
class Details:
    description: str | None
    price_note: str | None = None
    area_m2: float | None = None


@dataclass
class Page:
    listings: list[Listing]
    # Where to continue; None means the pass over this source is finished.
    next_cursor: dict | None


class Source(Protocol):
    name: str
    # True if every pass downloads everything (cheap sources such as Sreality). False if the source
    # supports incremental passes that stop at the first page with no new listings.
    always_full: bool
    # True if the search results lack the description, so fetch_details() must be called per listing.
    has_details: bool

    def fetch_page(self, client: PoliteClient, cursor: dict | None) -> Page:
        """Fetch one page. `cursor` is None for the first page."""
        ...

    def fetch_details(self, client: PoliteClient, listing: Listing) -> Details:
        """Fetch the detail page of one listing (only called when has_details is True)."""
        ...
