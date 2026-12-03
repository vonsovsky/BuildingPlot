from __future__ import annotations

import math

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line (great-circle) distance in kilometres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def distances_to_cities(
    lat: float | None, lon: float | None, cities: dict[str, tuple[float, float]]
) -> dict[str, float]:
    if lat is None or lon is None:
        return {}
    return {name: haversine_km(lat, lon, clat, clon) for name, (clat, clon) in cities.items()}
