from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Listing:
    source: str
    source_id: str
    url: str
    title: str
    price_czk: int | None
    area_m2: float | None
    lat: float | None
    lon: float | None
    municipality: str | None = None
    district: str | None = None
    region: str | None = None
    images: list[str] = field(default_factory=list)
    # Distances in metres to nearby amenities, e.g. {"school": 1200, "bus_public_transport": 150}.
    poi: dict[str, int] = field(default_factory=dict)

    # From the detail page (fetched once per listing, only for listings passing the hard filters).
    description: str | None = None
    price_note: str | None = None
    details_fetched_at: datetime | None = None

    # Filled in when loaded from the database.
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    removed_at: datetime | None = None
    previous_price_czk: int | None = None
    price_changed_at: datetime | None = None

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"

    @property
    def price_m2(self) -> float | None:
        if self.price_czk is None or not self.area_m2:
            return None
        return self.price_czk / self.area_m2
