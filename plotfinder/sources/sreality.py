from __future__ import annotations

import re
from typing import Any

from ..http import PoliteClient
from ..models import Listing
from .base import Details, Page

API_URL = "https://www.sreality.cz/api/v1/estates/search"
DETAIL_URL = "https://www.sreality.cz/api/v1/estates/{hash_id}"
# 749×562 watermarked JPEG, a preset Sreality's own pages use. JPEG so Telegram's sendPhoto accepts it.
IMAGE_PARAMS = "?fl=res,749,562,3|wrm,/watermark/sreality.png,10|shr,,20|jpg,90"

# Sreality's locality_region_id values.
REGION_IDS = {"jihomoravsky": 14, "zlinsky": 9}

CATEGORY_PLOTS = 3
TYPE_SALE = 1
SUBCATEGORY_BUILDING_PLOT = 19  # "Bydlení" = stavební pozemek

# The API accepts large pages (limit=1000 returned all 989 JMK building plots in one call).
PAGE_SIZE = 1000

_AREA_RE = re.compile(r"(\d[\d\s ]*)\s*m²")


class SrealitySource:
    name = "sreality"
    always_full = True
    has_details = True

    def __init__(self, regions: list[str], page_size: int = PAGE_SIZE):
        unknown = set(regions) - set(REGION_IDS)
        if unknown:
            raise ValueError(f"Unknown regions for Sreality: {sorted(unknown)}")
        self.regions = list(regions)
        self.page_size = page_size

    def fetch_page(self, client: PoliteClient, cursor: dict | None) -> Page:
        cursor = cursor or {"region_index": 0, "offset": 0}
        region_index, offset = cursor["region_index"], cursor["offset"]
        if region_index >= len(self.regions):
            return Page([], None)

        params = {
            "category_main_cb": CATEGORY_PLOTS,
            "category_type_cb": TYPE_SALE,
            "category_sub_cb": SUBCATEGORY_BUILDING_PLOT,
            "locality_region_id": REGION_IDS[self.regions[region_index]],
            "limit": self.page_size,
            "offset": offset,
        }
        data = client.get(API_URL, params=params).json()
        results = data.get("results") or []
        total = (data.get("pagination") or {}).get("total", 0)
        listings = [parse_estate(r) for r in results]

        next_offset = offset + len(results)
        if results and next_offset < total:
            next_cursor: dict | None = {"region_index": region_index, "offset": next_offset}
        elif region_index + 1 < len(self.regions):
            next_cursor = {"region_index": region_index + 1, "offset": 0}
        else:
            next_cursor = None
        return Page(listings, next_cursor)

    def fetch_details(self, client: PoliteClient, listing: Listing) -> Details:
        data = client.get(DETAIL_URL.format(hash_id=listing.source_id)).json()
        return parse_details(data.get("result") or {})


def parse_details(r: dict[str, Any]) -> Details:
    area = r.get("estate_area")
    return Details(
        description=r.get("advert_description") or "",
        price_note=r.get("price_note") or None,
        area_m2=float(area) if isinstance(area, (int, float)) and area > 0 else None,
    )


def parse_area(title: str) -> float | None:
    match = _AREA_RE.search(title)
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    return float(digits) if digits else None


def image_url(url: str) -> str:
    """The image CDN rejects bare URLs (401) and only accepts the size presets Sreality itself uses."""
    if url.startswith("//"):
        url = "https:" + url
    return url if "?" in url else url + IMAGE_PARAMS


def _price(value: Any) -> int | None:
    # Sreality uses 0/1 Kč for "price on request".
    if value is None or value <= 1:
        return None
    return int(round(value))


def parse_estate(r: dict[str, Any]) -> Listing:
    loc = r.get("locality") or {}
    title = r.get("advert_name") or ""
    price = _price(r.get("price_summary_czk"))
    area = parse_area(title)
    price_m2 = r.get("price_summary_czk_m2") or r.get("price_czk_m2")
    if area is None and price and price_m2:
        area = round(price / price_m2)

    city_slug = loc.get("city_seo_name") or "pozemek"
    hash_id = str(r["hash_id"])
    poi = {
        key.removeprefix("poi_").removesuffix("_distance"): int(value)
        for key, value in r.items()
        if key.startswith("poi_") and key.endswith("_distance") and isinstance(value, (int, float))
    }
    municipality = loc.get("city")
    if loc.get("citypart") and loc.get("citypart") != municipality:
        municipality = f"{municipality} – {loc['citypart']}"

    return Listing(
        source="sreality",
        source_id=hash_id,
        url=f"https://www.sreality.cz/detail/prodej/pozemek/bydleni/{city_slug}/{hash_id}",
        title=title,
        price_czk=price,
        area_m2=area,
        lat=loc.get("gps_lat"),
        lon=loc.get("gps_lon"),
        municipality=municipality,
        district=loc.get("district"),
        region=loc.get("region"),
        images=[image_url(u) for u in (r.get("advert_images") or [])],
        poi=poi,
    )
