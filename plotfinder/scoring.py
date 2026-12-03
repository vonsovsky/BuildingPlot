from __future__ import annotations

import functools
import re
import statistics
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from .config import Settings
from .geo import distances_to_cities
from .models import Listing

DEFAULT_DISTANCE_REF_KM = 50.0
AMENITY_REF_M = 3000.0
AMENITY_KEYS = ("school", "shop", "small_shop", "bus_public_transport")
FRESH_FULL_DAYS = 2
FRESH_ZERO_DAYS = 30
PRICE_DROP_DAYS = 14


@dataclass
class ScoredListing:
    listing: Listing
    score: float
    components: dict[str, float]
    distances_km: dict[str, float]
    reasons: list[str] = field(default_factory=list)


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def distance_refs(settings: Settings) -> dict[str, float]:
    """Cities that matter for the distance score and the distance at which the score reaches 0."""
    if settings.filters.max_km:
        return dict(settings.filters.max_km)
    return {name: DEFAULT_DISTANCE_REF_KM for name in settings.cities}


@functools.lru_cache(maxsize=32)
def _compile(patterns: tuple[str, ...]) -> list[re.Pattern[str]]:
    return [re.compile(p, re.IGNORECASE) for p in patterns]


def matched_exclusion(listing: Listing, settings: Settings) -> str | None:
    """The text that matched an exclude_keywords pattern, or None."""
    text = f"{listing.title}\n{listing.description or ''}"
    for pattern in _compile(tuple(settings.filters.exclude_keywords)):
        if m := pattern.search(text):
            return m.group(0)
    return None


def passes_filters(
    listing: Listing, settings: Settings, distances_km: dict[str, float], *, check_keywords: bool = True
) -> bool:
    f = settings.filters
    if check_keywords and matched_exclusion(listing, settings):
        return False
    if f.price_min is not None and (listing.price_czk is None or listing.price_czk < f.price_min):
        return False
    if f.price_max is not None and (listing.price_czk is None or listing.price_czk > f.price_max):
        return False
    if f.area_min is not None and (listing.area_m2 is None or listing.area_m2 < f.area_min):
        return False
    if f.area_max is not None and (listing.area_m2 is None or listing.area_m2 > f.area_max):
        return False
    if f.max_km:
        if not distances_km:
            return False
        if not any(distances_km[c] <= km for c, km in f.max_km.items()):
            return False
    return True


def district_medians(listings: Iterable[Listing]) -> dict[str, float]:
    by_district: dict[str, list[float]] = defaultdict(list)
    for listing in listings:
        if listing.district and listing.price_m2:
            by_district[listing.district].append(listing.price_m2)
    return {d: statistics.median(v) for d, v in by_district.items() if len(v) >= 3}


def _price_m2_component(listing: Listing, medians: dict[str, float]) -> tuple[float, str | None]:
    median = medians.get(listing.district or "")
    if not median or not listing.price_m2:
        return 0.5, None
    ratio = listing.price_m2 / median
    # ratio 0.5 (half the median) -> 1.0, ratio 1.0 -> 0.5, ratio 1.5 -> 0.0
    score = _clamp(1.5 - ratio)
    pct = round((1 - ratio) * 100)
    reason = f"{pct} % below the {listing.district} median per m²" if pct >= 10 else None
    return score, reason


def _distance_component(distances_km: dict[str, float], refs: dict[str, float]) -> tuple[float, str | None]:
    best, best_city = 0.0, None
    for city, ref in refs.items():
        if city in distances_km and ref > 0:
            s = _clamp(1 - distances_km[city] / ref)
            if s > best or best_city is None:
                best, best_city = s, city
    if best_city is None:
        return 0.0, None
    return best, f"{distances_km[best_city]:.0f} km from {best_city}"


def _total_price_component(listing: Listing, settings: Settings, max_price: float) -> float:
    if listing.price_czk is None:
        return 0.0
    ref = settings.filters.price_max or max_price
    return _clamp(1 - listing.price_czk / ref) if ref else 0.5


def _amenities_component(listing: Listing) -> tuple[float, str | None]:
    values = [listing.poi[k] for k in AMENITY_KEYS if k in listing.poi]
    if not values:
        return 0.5, None
    score = sum(_clamp(1 - v / AMENITY_REF_M) for v in values) / len(values)
    school = listing.poi.get("school")
    reason = f"school {school / 1000:.1f} km" if school is not None and school <= 1500 else None
    return score, reason


def _freshness_component(listing: Listing, now: datetime) -> tuple[float, str | None]:
    if (
        listing.price_changed_at
        and listing.previous_price_czk
        and listing.price_czk
        and listing.price_czk < listing.previous_price_czk
        and (now - listing.price_changed_at).days <= PRICE_DROP_DAYS
    ):
        drop = round((1 - listing.price_czk / listing.previous_price_czk) * 100)
        return 1.0, f"price reduced by {drop} %"
    if listing.first_seen is None:
        return 1.0, "new"
    age = (now - listing.first_seen).total_seconds() / 86400
    if age <= FRESH_FULL_DAYS:
        return 1.0, "new"
    return _clamp(1 - (age - FRESH_FULL_DAYS) / (FRESH_ZERO_DAYS - FRESH_FULL_DAYS)), None


def score_listings(
    listings: list[Listing],
    settings: Settings,
    now: datetime,
    *,
    exclude_ids: set[str] = frozenset(),
    apply_filters: bool = True,
    keyword_filter: bool = True,
) -> list[ScoredListing]:
    """Score listings; returns those passing the hard filters, best first."""
    medians = district_medians(l for l in listings if not matched_exclusion(l, settings))
    refs = distance_refs(settings)
    max_price = max((l.price_czk for l in listings if l.price_czk), default=0)
    weights = settings.scoring.model_dump()
    weight_sum = sum(weights.values()) or 1.0

    scored: list[ScoredListing] = []
    for listing in listings:
        if listing.id in exclude_ids:
            continue
        distances = distances_to_cities(listing.lat, listing.lon, settings.cities)
        if apply_filters and not passes_filters(listing, settings, distances, check_keywords=keyword_filter):
            continue

        reasons: list[str] = []
        components: dict[str, float] = {}
        for name, (value, reason) in {
            "price_m2_vs_median": _price_m2_component(listing, medians),
            "distance": _distance_component(distances, refs),
            "total_price": (_total_price_component(listing, settings, max_price), None),
            "amenities": _amenities_component(listing),
            "freshness": _freshness_component(listing, now),
        }.items():
            components[name] = value
            if reason and weights[name] > 0:
                reasons.append(reason)

        score = sum(weights[n] * v for n, v in components.items()) / weight_sum
        scored.append(ScoredListing(listing, round(score, 4), components, distances, reasons))

    scored.sort(key=lambda s: s.score, reverse=True)
    return scored
