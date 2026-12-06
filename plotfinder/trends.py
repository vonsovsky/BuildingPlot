"""Market history: supply, price per m², new/gone plots, price cuts and re-lists over a period.

Works on plots, not ads: a re-listed plot (see relist.py) is one plot whose history spans
several ads, so a re-list is neither "new" nor "gone".
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .config import Settings
from .geo import distances_to_cities
from .models import Listing
from .relist import RelistIndex
from .scoring import passes_filters

LOCAL_TZ = ZoneInfo("Europe/Prague")
PERIODS = {"7": "Last 7 days", "30": "Last 30 days", "90": "Last 90 days", "all": "Since tracking started"}
SCOPES = {"limits": "Within my limits", "all": "All building plots"}
REGION_ORDER = ("Jihomoravský kraj", "Zlínský kraj")
MIN_FOR_MEDIAN = 3

History = dict[str, list[tuple[datetime, int | None]]]


@dataclass
class TrendQuery:
    period: str = "30"
    region: str = ""
    scope: str = "limits"

    @classmethod
    def from_params(cls, p) -> TrendQuery:
        return cls(
            period=p.get("period") if p.get("period") in PERIODS else "30",
            region=p.get("region") or "",
            scope=p.get("scope") if p.get("scope") in SCOPES else "limits",
        )


@dataclass
class Plot:
    """One physical plot: the chain of its ads, oldest first."""

    ads: list[Listing]

    @property
    def latest(self) -> Listing:
        return self.ads[-1]

    @property
    def first_seen(self) -> datetime:
        return self.ads[0].first_seen

    @property
    def gone_at(self) -> datetime | None:
        return self.latest.removed_at

    def ad_at(self, cutoff: datetime) -> Listing | None:
        """The ad online at `cutoff`, if any."""
        for ad in reversed(self.ads):
            if ad.first_seen < cutoff and (ad.removed_at is None or ad.removed_at >= cutoff):
                return ad
        return None


def price_at(history: History, listing_id: str, cutoff: datetime) -> int | None:
    price = None
    for seen_at, p in history.get(listing_id, []):
        if seen_at >= cutoff:
            break
        price = p
    return price


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if len(values) >= MIN_FOR_MEDIAN else None


def _pct(new: float | None, old: float | None) -> float | None:
    if new is None or not old:
        return None
    return (new - old) / old * 100


def _end_of_day(d: date) -> datetime:
    return datetime.combine(d + timedelta(days=1), time(0), LOCAL_TZ)


def _local_date(dt: datetime) -> date:
    return dt.astimezone(LOCAL_TZ).date()


@dataclass
class Trends:
    query: TrendQuery
    tracking_start: date | None
    start: date | None = None
    end: date | None = None
    days: list[date] = field(default_factory=list)
    on_market: list[int] = field(default_factory=list)
    on_market_by_region: dict[str, list[int]] = field(default_factory=dict)
    median_m2: dict[str, list[float | None]] = field(default_factory=dict)  # region -> per day
    weeks: list[dict] = field(default_factory=list)
    kpis: dict = field(default_factory=dict)
    price_cuts: list[dict] = field(default_factory=list)
    gone: list[dict] = field(default_factory=list)
    relisted: list[dict] = field(default_factory=list)
    districts: list[dict] = field(default_factory=list)

    @property
    def has_data(self) -> bool:
        return bool(self.days)


def build_trends(
    listings: list[Listing],
    history: History,
    index: RelistIndex,
    settings: Settings,
    q: TrendQuery,
    today: date,
) -> Trends:
    if not listings:
        return Trends(q, None)
    tracking_start = min(_local_date(l.first_seen) for l in listings if l.first_seen)
    t = Trends(q, tracking_start)
    t.end = today
    t.start = tracking_start if q.period == "all" else max(tracking_start, today - timedelta(days=int(q.period) - 1))
    t.days = [t.start + timedelta(days=i) for i in range((t.end - t.start).days + 1)]
    period_from = datetime.combine(t.start, time(0), LOCAL_TZ)
    period_to = _end_of_day(t.end)
    # Everything online on the first day was already on the market; it is not "new".
    first_new_from = _end_of_day(tracking_start)

    # --- plots in scope ---------------------------------------------------------------------
    plots: list[Plot] = []
    seen_roots: set[str] = set()
    for listing in listings:
        root = index.root(listing.id)
        if root in seen_roots:
            continue
        seen_roots.add(root)
        plot = Plot(index.chain(listing.id))
        latest = plot.latest
        if q.region and latest.region != q.region:
            continue
        if q.scope == "limits":
            distances = distances_to_cities(latest.lat, latest.lon, settings.cities)
            if not passes_filters(latest, settings, distances):
                continue
        plots.append(plot)

    regions = [r for r in REGION_ORDER if not q.region or r == q.region]

    # --- daily: supply and median price per m² ----------------------------------------------
    def snapshot(d: date):
        cutoff = _end_of_day(d)
        count = 0
        count_by_region: dict[str, int] = defaultdict(int)
        by_region: dict[str, list[float]] = defaultdict(list)
        by_district: dict[str, list[float]] = defaultdict(list)
        for plot in plots:
            ad = plot.ad_at(cutoff)
            if ad is None:
                continue
            count += 1
            count_by_region[ad.region or ""] += 1
            price = price_at(history, ad.id, cutoff)
            if price and ad.area_m2:
                by_region[ad.region or ""].append(price / ad.area_m2)
                by_district[ad.district or "?"].append(price / ad.area_m2)
        return count, by_region, by_district, count_by_region

    snapshots = {d: snapshot(d) for d in t.days}
    t.on_market = [snapshots[d][0] for d in t.days]
    t.on_market_by_region = {r: [snapshots[d][3].get(r, 0) for d in t.days] for r in regions}
    t.median_m2 = {r: [_median(snapshots[d][1].get(r, [])) for d in t.days] for r in regions}
    all_m2 = lambda d: [v for vs in snapshots[d][1].values() for v in vs]  # noqa: E731

    # --- events: new, gone, price cuts, re-lists --------------------------------------------
    in_period = lambda dt: dt is not None and period_from <= dt < period_to  # noqa: E731
    new_plots = [p for p in plots if in_period(p.first_seen) and p.first_seen >= first_new_from]
    gone_plots = [p for p in plots if in_period(p.gone_at)]

    for plot in gone_plots:
        ad = plot.latest
        price = price_at(history, ad.id, plot.gone_at) or ad.price_czk
        listed_since_start = _local_date(plot.first_seen) == tracking_start
        t.gone.append({
            "listing": ad,
            "price": price,
            "price_m2": price / ad.area_m2 if price and ad.area_m2 else None,
            "gone": plot.gone_at,
            "days": (plot.gone_at - plot.first_seen).days,
            "at_least": listed_since_start,  # was already listed when tracking began
            "ads": len(plot.ads),
        })
    t.gone.sort(key=lambda r: r["gone"], reverse=True)

    for plot in plots:
        for i, ad in enumerate(plot.ads):
            entries = history.get(ad.id, [])
            for (_, old), (when, new) in zip(entries, entries[1:]):
                if old and new and new < old and in_period(when):
                    t.price_cuts.append(_cut_row(plot, ad, old, new, when, relist=False))
            if i > 0:  # re-listed: compare with the previous ad's last price
                prev = plot.ads[i - 1]
                old = price_at(history, prev.id, prev.removed_at or ad.first_seen) or prev.price_czk
                first = entries[0][1] if entries else ad.price_czk
                if in_period(ad.first_seen):
                    t.relisted.append({
                        "listing": ad, "previous": prev, "old": old, "new": first,
                        "pct": _pct(first, old), "date": ad.first_seen,
                    })
                    if old and first and first < old:
                        t.price_cuts.append(_cut_row(plot, ad, old, first, ad.first_seen, relist=True))
    t.price_cuts.sort(key=lambda r: r["pct"])
    t.relisted.sort(key=lambda r: r["date"], reverse=True)

    # --- weekly flow (weeks start on Monday) ------------------------------------------------
    week_start = t.start - timedelta(days=t.start.weekday())
    while week_start <= t.end:
        week_end = week_start + timedelta(days=6)
        lo, hi = max(week_start, t.start), min(week_end, t.end)
        within = lambda dt: dt is not None and lo <= _local_date(dt) <= hi  # noqa: E731
        t.weeks.append({
            "label": f"{lo.day}. {lo.month}." + ("" if lo == week_start else " →"),
            "range": f"{lo.day}. {lo.month}. – {hi.day}. {hi.month}.",
            "partial": lo != week_start or hi != week_end,
            "new": sum(1 for p in new_plots if within(p.first_seen)),
            "gone": sum(1 for p in gone_plots if within(p.gone_at)),
            "relisted": sum(1 for r in t.relisted if within(r["date"])),
        })
        week_start += timedelta(days=7)

    # --- districts --------------------------------------------------------------------------
    start_d, end_d = snapshots[t.start][2], snapshots[t.end][2]
    names = sorted(set(start_d) | set(end_d) | {p.latest.district or "?" for p in new_plots + gone_plots})
    for name in names:
        m_start, m_end = _median(start_d.get(name, [])), _median(end_d.get(name, []))
        t.districts.append({
            "district": name,
            "now": len(end_d.get(name, [])),
            "median_start": m_start,
            "median_end": m_end,
            "change": _pct(m_end, m_start),
            "new": sum(1 for p in new_plots if (p.latest.district or "?") == name),
            "gone": sum(1 for p in gone_plots if (p.latest.district or "?") == name),
        })
    t.districts.sort(key=lambda r: r["now"], reverse=True)

    # --- headline numbers -------------------------------------------------------------------
    med_start, med_end = _median(all_m2(t.start)), _median(all_m2(t.end))
    gone_days = [r["days"] for r in t.gone if not r["at_least"]]
    t.kpis = {
        "on_market": t.on_market[-1],
        "on_market_delta": t.on_market[-1] - t.on_market[0],
        "median_m2": med_end,
        "median_m2_pct": _pct(med_end, med_start),
        "new": len(new_plots),
        "gone": len(gone_plots),
        "price_cuts": len(t.price_cuts),
        "relisted": len(t.relisted),
        "median_days_gone": statistics.median(gone_days) if gone_days else None,
    }
    return t


def _cut_row(plot: Plot, ad: Listing, old: int, new: int, when: datetime, *, relist: bool) -> dict:
    return {
        "listing": plot.latest,
        "old": old,
        "new": new,
        "pct": _pct(new, old),
        "date": when,
        "relist": relist,
        "online": plot.latest.removed_at is None,
    }
