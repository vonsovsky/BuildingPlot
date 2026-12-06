"""Local web UI: browse listings, map, detail, settings with live preview, hide/favourite."""

from __future__ import annotations

import re
from contextlib import closing
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from pydantic import ValidationError

from .. import sync
from ..config import WEEKDAYS, Settings, load_settings, save_settings
from ..db import Database, utcnow
from ..flags import Flags, load_flags, toggle_flag
from ..notify.telegram import fmt_czk
from ..models import Listing
from ..pipeline import needs_details
from ..relist import RelistIndex, expand_to_plots, find_relists
from ..relist import active_listings as relist_active
from ..scoring import ScoredListing, matched_exclusion, passes_filters, score_listings
from ..trends import PERIODS, REGION_ORDER, SCOPES, TrendQuery, build_trends
from ..sources import enabled_sources

PAGE_SIZE = 48
NEW_DAYS = 7
LOCAL_TZ = ZoneInfo("Europe/Prague")
REGIONS = {"jihomoravsky": "Jihomoravský kraj", "zlinsky": "Zlínský kraj"}
SORTS = {
    "score": "Best score",
    "price": "Lowest price",
    "price_m2": "Lowest price per m²",
    "area": "Largest area",
    "distance": "Closest to a city",
    "newest": "Newest",
}
SHOWS = {
    "all": "All",
    "new": f"New ({NEW_DAYS} days)",
    "favourites": "Favourites",
    "hidden": "Hidden",
    "sent": "Sent to Telegram",
}
POI_LABELS = {
    "school": "School",
    "kindergarten": "Kindergarten",
    "shop": "Supermarket",
    "small_shop": "Small shop",
    "bus_public_transport": "Bus stop",
    "train": "Train station",
    "medic": "Doctor",
    "post_office": "Post office",
    "playground": "Playground",
    "restaurant": "Restaurant",
}
COMPONENT_LABELS = {
    "price_m2_vs_median": "Price per m² vs. district median",
    "distance": "Distance to city",
    "total_price": "Total price",
    "amenities": "Amenities nearby",
    "freshness": "New / price drop",
}
# Color follows the region on every chart (validated categorical slots 1 and 2).
REGION_COLORS = {"Jihomoravský kraj": "#2a78d6", "Zlínský kraj": "#eb6834"}
REGION_SHORT = {"Jihomoravský kraj": "JMK", "Zlínský kraj": "Zlínský"}
_CITY_LINE = re.compile(r"^\s*(.+?)\s*[:=]\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


# --- list query --------------------------------------------------------------------------------


def _num(value: str | None, kind=float):
    try:
        return kind(value) if value not in (None, "") else None
    except ValueError:
        return None


@dataclass
class ListQuery:
    q: str = ""
    price_max: int | None = None
    area_min: float | None = None
    area_max: float | None = None
    max_km: float | None = None
    region: str = ""
    show: str = "all"
    sort: str = "score"
    all_plots: bool = False
    page: int = 1

    @classmethod
    def from_params(cls, p) -> ListQuery:
        return cls(
            q=(p.get("q") or "").strip(),
            price_max=_num(p.get("price_max"), int),
            area_min=_num(p.get("area_min")),
            area_max=_num(p.get("area_max")),
            max_km=_num(p.get("max_km")),
            region=p.get("region") or "",
            show=p.get("show") if p.get("show") in SHOWS else "all",
            sort=p.get("sort") if p.get("sort") in SORTS else "score",
            all_plots=p.get("all_plots") in ("1", "on", "true"),
            page=max(1, _num(p.get("page"), int) or 1),
        )

    def to_params(self, **overrides) -> str:
        values = {f.name: getattr(self, f.name) for f in fields(self)} | overrides
        defaults = ListQuery()
        out = {}
        for key, value in values.items():
            if value in (None, "", False) or value == getattr(defaults, key):
                continue
            out[key] = "1" if value is True else value
        return urlencode(out)


@dataclass
class Market:
    """All ads plus the re-list index; `active` has re-list history applied."""

    all: list[Listing]
    index: RelistIndex
    active: list[Listing]
    sent_plots: set[str]

    @classmethod
    def load(cls, db: Database) -> Market:
        all_listings = db.all_listings()
        index = find_relists(all_listings)
        return cls(all_listings, index, relist_active(all_listings, index), expand_to_plots(db.sent_ids(), index))

    def flagged(self, listing_id: str, ids: set[str]) -> bool:
        """True if this ad, or an earlier ad of the same plot, is in `ids`."""
        return self.index.root(listing_id) in expand_to_plots(ids, self.index)

    def was_sent(self, listing_id: str) -> bool:
        return self.index.root(listing_id) in self.sent_plots


def query_listings(market: Market, settings: Settings, flags: Flags, q: ListQuery, now: datetime) -> list[ScoredListing]:
    special_view = q.show in ("hidden", "favourites", "sent")
    hidden_plots = expand_to_plots(flags.hidden, market.index)
    fav_plots = expand_to_plots(flags.favourite, market.index)
    root = market.index.root
    scored = score_listings(
        market.active,
        settings,
        now,
        exclude_ids=set() if q.show == "hidden" else {l.id for l in market.active if root(l.id) in hidden_plots},
        apply_filters=not (q.all_plots or special_view),
    )
    needle = q.q.casefold()
    out = []
    for s in scored:
        l = s.listing
        if q.show == "hidden" and root(l.id) not in hidden_plots:
            continue
        if q.show == "favourites" and root(l.id) not in fav_plots:
            continue
        if q.show == "sent" and not market.was_sent(l.id):
            continue
        if q.show == "new" and not (l.first_seen and now - l.first_seen <= timedelta(days=NEW_DAYS)):
            continue
        if needle and needle not in f"{l.municipality} {l.district} {l.title}".casefold():
            continue
        if q.region and l.region != q.region:
            continue
        if q.price_max is not None and (l.price_czk is None or l.price_czk > q.price_max):
            continue
        if q.area_min is not None and (l.area_m2 is None or l.area_m2 < q.area_min):
            continue
        if q.area_max is not None and (l.area_m2 is None or l.area_m2 > q.area_max):
            continue
        if q.max_km is not None and (not s.distances_km or min(s.distances_km.values()) > q.max_km):
            continue
        out.append(s)

    far = float("inf")
    sort_keys = {
        "score": lambda s: -s.score,
        "price": lambda s: s.listing.price_czk if s.listing.price_czk is not None else far,
        "price_m2": lambda s: s.listing.price_m2 if s.listing.price_m2 is not None else far,
        "area": lambda s: -(s.listing.area_m2 or 0),
        "distance": lambda s: min(s.distances_km.values()) if s.distances_km else far,
        "newest": lambda s: -(s.listing.first_seen.timestamp() if s.listing.first_seen else 0),
    }
    out.sort(key=sort_keys[q.sort])
    return out


# --- settings form -----------------------------------------------------------------------------


def settings_to_form(s: Settings) -> dict:
    def text(v):
        if v is None:
            return ""
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v)

    values: dict = {
        "regions": list(s.regions),
        "sources.sreality": s.sources.sreality,
        "cities": "\n".join(f"{name}: {lat}, {lon}" for name, (lat, lon) in s.cities.items()),
        "exclude_keywords": "\n".join(s.filters.exclude_keywords),
        "telegram.enabled": s.telegram.enabled,
        "telegram.top_n": text(s.telegram.top_n),
        "telegram.min_score": text(s.telegram.min_score),
        "fetch.delay_seconds": text(s.fetch.delay_seconds),
        "fetch.max_run_minutes": text(s.fetch.max_run_minutes),
        "fetch.full_sweep_weekday": s.fetch.full_sweep_weekday,
    }
    for key in ("price_min", "price_max", "area_min", "area_max"):
        values[f"filters.{key}"] = text(getattr(s.filters, key))
    for city in s.cities:
        values[f"max_km.{city}"] = text(s.filters.max_km.get(city))
    for name, weight in s.scoring.model_dump().items():
        values[f"scoring.{name}"] = text(weight)
    return values


def raw_form_values(form) -> dict:
    values = {k: v for k, v in form.items()}
    values["regions"] = form.getlist("regions")
    for checkbox in ("sources.sreality", "telegram.enabled"):
        values[checkbox] = checkbox in form
    return values


def form_to_settings(form, base: Settings) -> Settings:
    """Build Settings from the submitted form. Raises ValueError or ValidationError."""
    cities: dict[str, tuple[float, float]] = {}
    for i, line in enumerate((form.get("cities") or "").splitlines(), 1):
        if not line.strip():
            continue
        m = _CITY_LINE.match(line)
        if not m:
            raise ValueError(f"Cities, line {i}: expected 'Name: lat, lon', got {line.strip()!r}")
        cities[m.group(1)] = (float(m.group(2)), float(m.group(3)))

    def blank_none(key):
        v = (form.get(key) or "").strip()
        return v or None

    data = base.model_dump()
    data["regions"] = form.getlist("regions")
    data["sources"]["sreality"] = "sources.sreality" in form
    data["cities"] = cities
    for key in ("price_min", "price_max", "area_min", "area_max"):
        data["filters"][key] = blank_none(f"filters.{key}")
    data["filters"]["max_km"] = {
        city: blank_none(f"max_km.{city}") for city in cities if blank_none(f"max_km.{city}") is not None
    }
    data["filters"]["exclude_keywords"] = [
        line.strip() for line in (form.get("exclude_keywords") or "").splitlines() if line.strip()
    ]
    for name in data["scoring"]:
        data["scoring"][name] = blank_none(f"scoring.{name}") or 0
    data["telegram"]["enabled"] = "telegram.enabled" in form
    data["telegram"]["top_n"] = blank_none("telegram.top_n")
    data["telegram"]["min_score"] = blank_none("telegram.min_score")
    data["fetch"]["delay_seconds"] = blank_none("fetch.delay_seconds")
    data["fetch"]["max_run_minutes"] = blank_none("fetch.max_run_minutes")
    data["fetch"]["full_sweep_weekday"] = form.get("fetch.full_sweep_weekday")
    return Settings.model_validate(data)


def describe_errors(exc: Exception) -> list[str]:
    if isinstance(exc, ValidationError):
        out = []
        for err in exc.errors():
            loc = ".".join(str(x) for x in err["loc"])
            out.append(f"{loc}: {err['msg']}" if loc else err["msg"])
        return out
    return [str(exc)]


# --- formatting --------------------------------------------------------------------------------


def _czk(value, empty: str = "price on request") -> str:
    return fmt_czk(value) if value is not None else empty


def _m2(value) -> str:
    return f"{value:,.0f}".replace(",", " ") + " m²" if value else "? m²"


def _dist(distances: dict[str, float]) -> str:
    return " · ".join(f"{c} {km:.0f} km" for c, km in sorted(distances.items(), key=lambda x: x[1]))


def _date(dt: datetime | None) -> str:
    return dt.astimezone(LOCAL_TZ).strftime("%-d. %-m. %Y") if dt else "–"


def _pct_text(value: float | None, digits: int = 0) -> str:
    if value is None:
        return "–"
    if digits == 0 and 0 < abs(value) < 1:
        digits = 1  # avoid "−0 %"
    return f"{value:+.{digits}f} %".replace("-", "−")


def _day(d) -> str:
    return f"{d.day}. {d.month}. {d.year}" if d else "–"


def highlight(text: str | None, match: str | None) -> Markup:
    if not text:
        return Markup('<span class="muted">No description downloaded yet.</span>')
    escaped = str(escape(text))
    if match:
        escaped = escaped.replace(str(escape(match)), f"<mark>{escape(match)}</mark>")
    return Markup(escaped.replace("\n", "<br>"))


# --- app ---------------------------------------------------------------------------------------


def create_app(
    config_path: Path = Path("config.yaml"),
    db_path: Path = Path("data/plots.sqlite"),
    flags_path: Path = Path("flags.yaml"),
    repo: Path = Path("."),
) -> FastAPI:
    app = FastAPI(title="BuildingPlot", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
    env = templates.env
    env.filters.update(czk=_czk, m2=_m2, dist=_dist, date=_date, pct=_pct_text, day=_day)
    env.globals.update(
        REGIONS=REGIONS, SORTS=SORTS, SHOWS=SHOWS, POI_LABELS=POI_LABELS,
        COMPONENT_LABELS=COMPONENT_LABELS, WEEKDAYS=WEEKDAYS, matched_exclusion=matched_exclusion,
    )

    def open_db() -> Database:
        return Database(db_path)

    def base_context(settings: Settings, flags: Flags, market: Market | None) -> dict:
        ids = [l.id for l in market.all] if market else []
        return {
            "settings": settings,
            "fav_ids": flags.favourite,
            "hidden_ids": flags.hidden,
            # Plot-level: true for a re-listed ad when an earlier ad of the plot was sent.
            "sent_ids": {i for i in ids if market.was_sent(i)},
            "relisted_ids": set(market.index.predecessor) if market else set(),
            "now": utcnow(),
            "new_days": NEW_DAYS,
        }

    # ---- listings -------------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        q = ListQuery.from_params(request.query_params)
        settings, flags = load_settings(config_path), load_flags(flags_path)
        with closing(open_db()) as db:
            market = Market.load(db)
        items = query_listings(market, settings, flags, q, utcnow())
        pages = max(1, -(-len(items) // PAGE_SIZE))
        q.page = min(q.page, pages)
        ctx = base_context(settings, flags, market) | {
            "q": q,
            "items": items[(q.page - 1) * PAGE_SIZE : q.page * PAGE_SIZE],
            "total": len(items),
            "pages": pages,
            "mode": "list",
        }
        partial = request.headers.get("HX-Request") == "true"
        return templates.TemplateResponse(request, "_results.html" if partial else "index.html", ctx)

    @app.get("/plot/{listing_id}", response_class=HTMLResponse)
    def plot(request: Request, listing_id: str):
        settings, flags = load_settings(config_path), load_flags(flags_path)
        with closing(open_db()) as db:
            market = Market.load(db)
            if listing_id not in market.index.by_id:
                raise HTTPException(404, "Listing not found")
            chain = market.index.chain(listing_id)
            # Price history across all ads of this plot (re-lists included).
            history = [(when, price, ad) for ad in chain for when, price in db.price_history(ad.id)]
        active = {l.id: l for l in market.active}
        listing = active.get(listing_id) or market.index.by_id[listing_id]
        others = [l for l in market.active if l.id != listing_id]
        # Score among all listings so the district median is meaningful.
        scored = next(
            s for s in score_listings(others + [listing], settings, utcnow(), apply_filters=False)
            if s.listing.id == listing_id
        )
        excluded = matched_exclusion(listing, settings)
        ctx = base_context(settings, flags, market) | {
            "item": scored,
            "l": listing,
            "chain": chain,
            "passes": passes_filters(listing, settings, scored.distances_km, check_keywords=False),
            "excluded": excluded,
            "description_html": highlight(listing.description, excluded),
            "history": history,
            "weights": settings.scoring.model_dump(),
            "ctx": "detail",
        }
        return templates.TemplateResponse(request, "plot.html", ctx)

    @app.post("/plot/{listing_id}/{kind}", response_class=HTMLResponse)
    def flag(request: Request, listing_id: str, kind: str, ctx: str = "detail"):
        if kind not in ("hidden", "favourite"):
            raise HTTPException(404)
        toggle_flag(kind, listing_id, flags_path)
        if kind == "hidden" and ctx == "card":
            return HTMLResponse("")  # the card leaves the current view
        flags = load_flags(flags_path)
        return templates.TemplateResponse(
            request,
            "_flag_buttons.html",
            {"l": SimpleNamespace(id=listing_id), "fav_ids": flags.favourite, "hidden_ids": flags.hidden, "ctx": ctx},
        )

    # ---- map ------------------------------------------------------------------------------

    @app.get("/map", response_class=HTMLResponse)
    def map_page(request: Request):
        q = ListQuery.from_params(request.query_params)
        settings, flags = load_settings(config_path), load_flags(flags_path)
        ctx = base_context(settings, flags, None) | {"q": q, "mode": "map"}
        return templates.TemplateResponse(request, "map.html", ctx)

    @app.get("/map.json")
    def map_json(request: Request):
        q = ListQuery.from_params(request.query_params)
        settings, flags = load_settings(config_path), load_flags(flags_path)
        with closing(open_db()) as db:
            market = Market.load(db)
        items = query_listings(market, settings, flags, q, utcnow())
        return JSONResponse({
            "items": [
                {
                    "lat": s.listing.lat,
                    "lon": s.listing.lon,
                    "score": s.score,
                    "place": s.listing.municipality or s.listing.title,
                    "price": _czk(s.listing.price_czk),
                    "area": _m2(s.listing.area_m2),
                    "url": f"/plot/{s.listing.id}",
                    "favourite": s.listing.id in flags.favourite,
                }
                for s in items
                if s.listing.lat is not None and s.listing.lon is not None
            ]
        })

    # ---- trends ---------------------------------------------------------------------------

    @app.get("/trends", response_class=HTMLResponse)
    def trends_page(request: Request):
        tq = TrendQuery.from_params(request.query_params)
        settings = load_settings(config_path)
        with closing(open_db()) as db:
            market = Market.load(db)
            history = db.all_price_history()
        t = build_trends(market.all, history, market.index, settings, tq, datetime.now(LOCAL_TZ).date())
        series = lambda data: [  # noqa: E731
            {"name": r, "short": REGION_SHORT[r], "color": REGION_COLORS[r],
             "values": [None if v is None else round(v) for v in values]}
            for r, values in data.items()
        ]
        chart = {
            "dates": [d.isoformat() for d in t.days],
            "median": series(t.median_m2),
            "supply": series(t.on_market_by_region),
            "weeks": t.weeks,
        }
        ctx = {
            "t": t, "tq": tq, "chart": chart, "PERIODS": PERIODS, "SCOPES": SCOPES,
            "REGION_ORDER": REGION_ORDER, "settings": settings,
        }
        return templates.TemplateResponse(request, "trends.html", ctx)

    # ---- settings -------------------------------------------------------------------------

    def build_preview(settings: Settings, flags: Flags) -> dict:
        with closing(open_db()) as db:
            market = Market.load(db)
        listings = market.active
        now = utcnow()
        hidden_plots = expand_to_plots(flags.hidden, market.index)
        hidden = {l.id for l in listings if market.index.root(l.id) in hidden_plots}
        with_kw = score_listings(listings, settings, now, exclude_ids=hidden)
        without_kw = score_listings(listings, settings, now, exclude_ids=hidden, keyword_filter=False)
        with_details = {s.name for s in enabled_sources(settings) if s.has_details}
        unsent = [
            s for s in with_kw
            if not market.was_sent(s.listing.id) and not needs_details(s.listing, with_details)
        ]
        return {
            "passing": len(with_kw),
            "excluded_count": len(without_kw) - len(with_kw),
            "unsent": len(unsent),
            "top": unsent[:5],
            "would_send": [s for s in unsent if s.score >= settings.telegram.min_score][: settings.telegram.top_n],
            "min_score": settings.telegram.min_score,
            "total_active": len(listings),
        }

    def render_settings(request: Request, settings: Settings, values: dict, *, errors=None, message=None):
        flags = load_flags(flags_path)
        ctx = {
            "settings": settings,
            "v": values,
            "errors": errors,
            "message": message,
            "preview": None if errors else build_preview(settings, flags),
        }
        return templates.TemplateResponse(request, "settings.html", ctx, status_code=400 if errors else 200)

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        settings = load_settings(config_path)
        return render_settings(request, settings, settings_to_form(settings))

    @app.post("/settings/preview", response_class=HTMLResponse)
    async def settings_preview(request: Request):
        form = await request.form()
        try:
            settings = form_to_settings(form, load_settings(config_path))
        except (ValueError, ValidationError) as exc:
            return templates.TemplateResponse(request, "_preview.html", {"errors": describe_errors(exc)})
        flags = load_flags(flags_path)
        return templates.TemplateResponse(
            request, "_preview.html", {"errors": None, "preview": build_preview(settings, flags)}
        )

    @app.post("/settings", response_class=HTMLResponse)
    async def settings_save(request: Request):
        form = await request.form()
        current = load_settings(config_path)
        try:
            settings = form_to_settings(form, current)
        except (ValueError, ValidationError) as exc:
            return render_settings(request, current, raw_form_values(form), errors=describe_errors(exc))
        save_settings(settings, config_path)
        message = "Saved to config.yaml."
        if form.get("action") == "push":
            try:
                message = sync.push_settings(
                    [config_path, flags_path], "Update settings from the web UI", repo
                )
            except sync.SyncError as exc:
                message = f"Saved locally, but the push failed: {exc}"
        return render_settings(request, settings, settings_to_form(settings), message=message)

    @app.post("/flags/push", response_class=HTMLResponse)
    def flags_push():
        try:
            message = sync.push_settings([flags_path], "Update hidden/favourite plots from the web UI", repo)
        except sync.SyncError as exc:
            message = f"Push failed: {exc}"
        return HTMLResponse(f'<span class="muted">{escape(message)}</span>')

    return app
