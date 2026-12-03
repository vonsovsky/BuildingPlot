import httpx

from plotfinder.http import PoliteClient
from plotfinder.sources.sreality import SrealitySource, parse_area, parse_estate


def test_parse_area():
    assert parse_area("Prodej stavebního pozemku 1220 m²") == 1220
    assert parse_area("Prodej stavebního pozemku 1 220 m²") == 1220
    assert parse_area("Prodej pozemku") is None


def test_parse_estate_total_price_when_listed_per_m2(sreality_json):
    # The first fixture listing is priced "za m²" (2 900 Kč/m²); total is in price_summary_czk.
    listing = parse_estate(sreality_json["results"][0])
    assert listing.source == "sreality"
    assert listing.source_id == "3323519052"
    assert listing.price_czk == 3_538_000
    assert listing.area_m2 == 1220
    assert listing.price_m2 == 2900
    assert listing.district == "Kroměříž"
    assert listing.municipality == "Kroměříž – Bílany"
    assert listing.region == "Zlínský kraj"
    assert listing.lat and listing.lon
    assert listing.url.endswith("/kromeriz/3323519052")
    assert listing.images[0].startswith("https://d18-a.sdn.cz/")
    assert listing.images[0].endswith("?fl=res,749,562,3|wrm,/watermark/sreality.png,10|shr,,20|jpg,90")
    assert listing.poi["school"] == 1906
    assert listing.poi["bus_public_transport"] == 126


def test_price_on_request_is_none(sreality_json):
    raw = dict(sreality_json["results"][1], price_summary_czk=1.0)
    assert parse_estate(raw).price_czk is None


def _client(handler):
    return PoliteClient(0, "test", transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_pagination_walks_offsets_and_regions(sreality_json):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append((params["locality_region_id"], params["offset"]))
        offset = int(params["offset"])
        results = sreality_json["results"][offset : offset + 2]
        return httpx.Response(200, json={"results": results, "pagination": {"total": 3}})

    source = SrealitySource(["jihomoravsky", "zlinsky"], page_size=2)
    client = _client(handler)
    cursor, pages = None, []
    while True:
        page = source.fetch_page(client, cursor)
        pages.append(len(page.listings))
        cursor = page.next_cursor
        if cursor is None:
            break
    assert calls == [("14", "0"), ("14", "2"), ("9", "0"), ("9", "2")]
    assert pages == [2, 1, 2, 1]
