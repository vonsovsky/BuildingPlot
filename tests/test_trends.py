from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import make_listing

from plotfinder.config import Settings
from plotfinder.relist import find_relists
from plotfinder.trends import TrendQuery, build_trends

START = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)  # tracking starts (Thursday)
DAY = timedelta(days=1)
TODAY = date(2026, 12, 12)


def _plot(sid, price=2_000_000, area=1000.0, first=START, removed=None, region="Jihomoravský kraj", **kw):
    # Spread the plots out so only the intended pair looks like a re-list.
    kw.setdefault("lat", 49.25 + int(sid[-1]) * 0.01 if sid[-1].isdigit() else 49.25)
    return make_listing(
        sid, price_czk=price, area_m2=area, first_seen=first, last_seen=removed or START + 9 * DAY,
        removed_at=removed, region=region, **kw
    )


@pytest.fixture
def market():
    listings = [_plot(f"p{i}", price=1_500_000 + i * 100_000) for i in range(5)]  # 1.5–1.9 M, 1000 m²
    listings.append(_plot("cut1", price=2_400_000, lat=49.30))  # price cut on day 4
    listings.append(_plot("new1", price=2_500_000, first=START + 3 * DAY, lat=49.31))  # new on day 3
    listings.append(_plot("gone1", price=1_800_000, removed=START + 5 * DAY, lat=49.32))  # gone on day 5
    # Re-list: "old" removed on day 6, "re" posted on day 6 at a lower price.
    listings.append(_plot("old", price=2_200_000, removed=START + 6 * DAY, lat=49.33, lon=16.70))
    listings.append(_plot("re", price=2_000_000, first=START + 6 * DAY, lat=49.3301, lon=16.70))
    listings.append(_plot("zl1", price=1_000_000, region="Zlínský kraj", lat=49.22, lon=17.66))

    history = {l.id: [(l.first_seen, l.price_czk)] for l in listings}
    history["test:cut1"] = [(START, 2_600_000), (START + 4 * DAY, 2_400_000)]
    return listings, history


def _build(market, **q):
    listings, history = market
    return build_trends(listings, history, find_relists(listings), Settings(), TrendQuery(**({"scope": "all"} | q)), TODAY)


def test_period_and_daily_series(market):
    t = _build(market, period="all")
    assert t.start == date(2026, 12, 3) and t.end == TODAY and len(t.days) == 10
    # day 0: 5 + cut1 + gone1 + old + zl1 = 9 plots
    assert t.on_market[0] == 9
    # end: gone1 gone, old continues as re (same plot), new1 added -> 9
    assert t.on_market[-1] == 9
    assert t.on_market_by_region["Zlínský kraj"][-1] == 1
    jmk = t.median_m2["Jihomoravský kraj"]
    assert jmk[0] == pytest.approx(1800)  # median of 1500, 1600, 1700, 1800, 1800, 1900, 2200, 2600
    assert t.median_m2["Zlínský kraj"][0] is None  # < 3 plots: no median


def test_events_relist_is_not_new_or_gone(market):
    t = _build(market, period="all")
    assert t.kpis["new"] == 1  # only new1; the re-list is not new, day-0 plots are not new
    assert t.kpis["gone"] == 1  # only gone1; "old" lives on as "re"
    assert t.kpis["relisted"] == 1
    [r] = t.relisted
    assert (r["old"], r["new"]) == (2_200_000, 2_000_000)
    cuts = {(c["listing"].source_id, c["relist"]) for c in t.price_cuts}
    assert cuts == {("cut1", False), ("re", True)}
    assert t.price_cuts[0]["pct"] == pytest.approx(-9.09, abs=0.01)  # biggest cut first (re-list −9.1 %)
    [g] = t.gone
    assert g["listing"].source_id == "gone1" and g["days"] == 5 and g["at_least"]


def test_weekly_flow(market):
    t = _build(market, period="all")
    assert [w["label"] for w in t.weeks] == ["3. 12. →", "7. 12.", "14. 12. →"][: len(t.weeks)]
    assert sum(w["new"] for w in t.weeks) == 1 and sum(w["gone"] for w in t.weeks) == 1
    assert t.weeks[0]["new"] == 1  # new1 on Sunday 6. 12.
    assert t.weeks[1]["gone"] == 1 and t.weeks[1]["relisted"] == 1


def test_filters_region_scope_and_short_period(market):
    t = _build(market, period="all", region="Zlínský kraj")
    assert t.on_market[-1] == 1 and list(t.median_m2) == ["Zlínský kraj"]
    t = _build(market, period="7")
    assert t.start == TODAY - 6 * DAY and t.kpis["new"] == 1  # new1 on 6. 12. is inside 6.–12. 12.
    assert _build(market, period="7").kpis["gone"] == 1  # gone1 on 8. 12.
    limited = _build(market, period="all", scope="limits")  # default limits: max 3 M, 600–2000 m², ≤40 km Brno
    assert limited.on_market[-1] == 8  # Zlín plot is > 40 km from Brno


def test_districts_and_kpis(market):
    t = _build(market, period="all")
    [d] = [r for r in t.districts if r["district"] == "Brno-venkov"]
    assert d["new"] == 1 and d["gone"] == 1
    assert t.kpis["on_market_delta"] == 0


def test_empty_db():
    t = build_trends([], {}, find_relists([]), Settings(), TrendQuery(), TODAY)
    assert not t.has_data
