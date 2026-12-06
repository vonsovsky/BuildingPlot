"""Detect re-listed plots: the same plot taken down and posted again as a new ad.

Agents often do this so an old offer looks new. A re-list is matched to the listing it replaces
when the old one disappeared at about the time the new one appeared, and both have nearly the
same location and area and a similar price. The matched listings form a chain, one physical plot.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import timedelta

from .geo import haversine_km
from .models import Listing

MAX_DISTANCE_KM = 0.15
AREA_TOLERANCE = 0.02  # ±2 %
PRICE_TOLERANCE = 0.25  # re-lists often come with a price cut
# The new ad may appear a few days before the old one is taken down (we only notice removals at
# the next run). Two ads that are both online for longer than this are different plots, e.g.
# several identical parcels in one new development.
MAX_OVERLAP = timedelta(days=3)
MAX_GAP = timedelta(days=120)


@dataclass
class RelistIndex:
    by_id: dict[str, Listing] = field(default_factory=dict)
    predecessor: dict[str, str] = field(default_factory=dict)
    successor: dict[str, str] = field(default_factory=dict)

    def chain(self, listing_id: str) -> list[Listing]:
        """All ads of the same plot, oldest first."""
        first = listing_id
        while first in self.predecessor:
            first = self.predecessor[first]
        out = [self.by_id[first]]
        while out[-1].id in self.successor:
            out.append(self.by_id[self.successor[out[-1].id]])
        return out

    def root(self, listing_id: str) -> str:
        while listing_id in self.predecessor:
            listing_id = self.predecessor[listing_id]
        return listing_id

    def is_relist(self, listing_id: str) -> bool:
        return listing_id in self.predecessor


def _match_cost(old: Listing, new: Listing) -> float | None:
    """Lower is a better match; None if `new` cannot be a re-list of `old`."""
    if old.removed_at is None or old.first_seen is None or new.first_seen is None:
        return None
    if new.first_seen <= old.first_seen:
        return None
    if old.last_seen and new.first_seen < old.last_seen - MAX_OVERLAP:
        return None  # both online at once for a long time: different plots
    if new.first_seen - old.removed_at > MAX_GAP:
        return None
    if None in (old.lat, old.lon, new.lat, new.lon) or not old.area_m2 or not new.area_m2:
        return None
    area_diff = abs(new.area_m2 - old.area_m2) / old.area_m2
    if area_diff > AREA_TOLERANCE:
        return None
    distance = haversine_km(old.lat, old.lon, new.lat, new.lon)
    if distance > MAX_DISTANCE_KM:
        return None
    price_diff = 0.5 * PRICE_TOLERANCE  # unknown price: neutral
    if old.price_czk and new.price_czk:
        price_diff = abs(new.price_czk - old.price_czk) / old.price_czk
        if price_diff > PRICE_TOLERANCE:
            return None
    # The ad that appeared right when the old one vanished is the likeliest continuation.
    gap_days = abs((new.first_seen - old.removed_at).total_seconds()) / 86400
    return (
        distance / MAX_DISTANCE_KM
        + area_diff / AREA_TOLERANCE
        + price_diff / PRICE_TOLERANCE
        + gap_days / 30
    )


def find_relists(listings: Iterable[Listing]) -> RelistIndex:
    listings = list(listings)
    index = RelistIndex(by_id={l.id: l for l in listings})
    with_area = sorted((l for l in listings if l.area_m2), key=lambda l: l.area_m2)
    areas = [l.area_m2 for l in with_area]

    candidates: list[tuple[float, str, str]] = []
    for old in listings:
        if old.removed_at is None or not old.area_m2:
            continue
        lo = bisect.bisect_left(areas, old.area_m2 * (1 - AREA_TOLERANCE))
        hi = bisect.bisect_right(areas, old.area_m2 * (1 + AREA_TOLERANCE))
        for new in with_area[lo:hi]:
            if new.id != old.id and (cost := _match_cost(old, new)) is not None:
                candidates.append((cost, old.id, new.id))

    # Greedy one-to-one: each old ad continues as at most one new ad and vice versa.
    for _, old_id, new_id in sorted(candidates):
        if old_id in index.successor or new_id in index.predecessor:
            continue
        if index.root(old_id) == new_id:
            continue  # would create a cycle
        index.successor[old_id] = new_id
        index.predecessor[new_id] = old_id
    return index


def effective(listing: Listing, index: RelistIndex) -> Listing:
    """The listing as the plot's whole history sees it.

    A re-list is not new (first_seen goes back to the first ad), and a re-list at a lower price
    counts as a price drop.
    """
    chain = index.chain(listing.id)
    if len(chain) == 1:
        return listing
    changes: dict = {"first_seen": chain[0].first_seen}
    pos = next(i for i, l in enumerate(chain) if l.id == listing.id)
    if pos > 0 and listing.price_changed_at is None:
        prev = chain[pos - 1]
        if prev.price_czk and listing.price_czk and prev.price_czk != listing.price_czk:
            changes["previous_price_czk"] = prev.price_czk
            changes["price_changed_at"] = listing.first_seen
    return replace(listing, **changes)


def active_listings(all_listings: list[Listing], index: RelistIndex) -> list[Listing]:
    """Listings still online, with re-list history applied."""
    return [effective(l, index) for l in all_listings if l.removed_at is None]


def expand_to_plots(listing_ids: Iterable[str], index: RelistIndex) -> set[str]:
    """Plot roots (chain starts) of the given listing ids."""
    return {index.root(i) for i in listing_ids if i in index.by_id}
