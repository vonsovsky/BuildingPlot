from datetime import timedelta

import pytest
from conftest import NOW, make_listing

from plotfinder.config import Settings
from plotfinder.geo import haversine_km
from plotfinder.scoring import passes_filters, score_listings


def test_haversine_brno_zlin():
    assert haversine_km(49.1951, 16.6068, 49.2265, 17.6707) == pytest.approx(77.4, abs=1)


def test_filters():
    s = Settings()
    near = {"Brno": 10.0, "Zlín": 80.0}
    assert passes_filters(make_listing(), s, near)
    assert not passes_filters(make_listing(price_czk=None), s, near)
    assert not passes_filters(make_listing(price_czk=3_500_000), s, near)
    assert not passes_filters(make_listing(area_m2=400), s, near)
    assert not passes_filters(make_listing(), s, {"Brno": 60.0, "Zlín": 80.0})
    assert not passes_filters(make_listing(lat=None, lon=None), s, {})


@pytest.mark.parametrize(
    "text",
    [
        "Nabízíme k prodeji rekreační pozemek o výměře 1 000 m²",
        "Dle platného územního plánu je pozemek zařazen do ploch rekreace",
        "pozemek se nachází v ploše individuální rekreace",
        "umožňuje výstavbu chaty s jedním nadzemním podlažím",
        "nabízíme k prodeji podíl o velikosti 1/2 na pozemku parc. č. 4641/75",
        "Prodej spoluvlastnického podílu 1/2 na pozemku",
        "prodej ideální 1/3 pozemku",
        "Pozemek bude prodán v elektronické dražbě",
        "pozemek v zahrádkářské kolonii",
    ],
)
def test_exclude_keywords_hide_unsuitable_plots(text):
    s = Settings()
    near = {"Brno": 10.0, "Zlín": 80.0}
    assert not passes_filters(make_listing(description=text), s, near)


@pytest.mark.parametrize(
    "text",
    [
        "Stavební pozemek pro rodinný dům, sítě na hranici pozemku.",
        "Prodej 100% vlastnictví, klidná lokalita vhodná pro rodinné bydlení.",
        "Pozemek je oplocený, obec má školu a školku.",
        # Real listings that the first keyword version wrongly hid:
        "K těmto pozemkům bude také přidělen podíl z 249 m² příjezdové cesty.",
        "Parcelní číslo 238 (1316 m², 100% podíl, LV 1325)",
        "Součástí prodeje i spoluvlastnický podíl (116 m2) na přístupové cestě.",
        "rodinný dům se zahradou nebo dvojdomek se samostatnými zahrádkami",
        "parc. č. 4641/75 v k. ú. Velké Pavlovice",
    ],
)
def test_exclude_keywords_keep_normal_plots(text):
    s = Settings()
    near = {"Brno": 10.0, "Zlín": 80.0}
    assert passes_filters(make_listing(description=text), s, near)


def test_invalid_keyword_regex_rejected():
    with pytest.raises(ValueError):
        Settings.model_validate({"filters": {"exclude_keywords": ["(unclosed"]}})


def test_max_km_is_any_of_cities():
    s = Settings.model_validate({"filters": {"max_km": {"Brno": 20, "Zlín": 20}}})
    assert passes_filters(make_listing(), s, {"Brno": 60.0, "Zlín": 5.0})


def test_unknown_city_in_max_km_rejected():
    with pytest.raises(ValueError):
        Settings.model_validate({"filters": {"max_km": {"Olomouc": 20}}})


def _district(n: int, price: int):
    return [make_listing(f"d{i}", price_czk=price, first_seen=NOW - timedelta(days=60)) for i in range(n)]


def test_cheaper_closer_newer_ranks_first():
    s = Settings()
    base = _district(4, 2_000_000)
    cheap_close_new = make_listing("best", price_czk=1_200_000, lat=49.21, lon=16.61, first_seen=NOW)
    pricey_far_old = make_listing(
        "worst", price_czk=2_900_000, lat=49.50, lon=16.60, first_seen=NOW - timedelta(days=60)
    )
    ranked = score_listings(base + [cheap_close_new, pricey_far_old], s, NOW)
    ids = [r.listing.source_id for r in ranked]
    assert ids[0] == "best"
    assert ids[-1] == "worst"
    best = ranked[0]
    assert any("below the Brno-venkov median" in r for r in best.reasons)
    assert "new" in best.reasons
    assert 0 <= best.score <= 1


def test_price_drop_counts_as_fresh():
    s = Settings()
    dropped = make_listing(
        "x",
        first_seen=NOW - timedelta(days=60),
        previous_price_czk=2_500_000,
        price_czk=2_000_000,
        price_changed_at=NOW - timedelta(days=1),
    )
    [scored] = score_listings([dropped], s, NOW)
    assert scored.components["freshness"] == 1.0
    assert "price reduced by 20 %" in scored.reasons


def test_weights_change_ranking():
    near_expensive = make_listing("near", price_czk=2_800_000, lat=49.20, lon=16.61)
    far_cheap = make_listing("far", price_czk=800_000, lat=49.48, lon=16.60)
    by_distance = Settings.model_validate(
        {"scoring": {"distance": 1, "total_price": 0, "price_m2_vs_median": 0, "amenities": 0, "freshness": 0}}
    )
    by_price = Settings.model_validate(
        {"scoring": {"distance": 0, "total_price": 1, "price_m2_vs_median": 0, "amenities": 0, "freshness": 0}}
    )
    assert score_listings([near_expensive, far_cheap], by_distance, NOW)[0].listing.source_id == "near"
    assert score_listings([near_expensive, far_cheap], by_price, NOW)[0].listing.source_id == "far"
