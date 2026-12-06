from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from .config import WEEKDAYS, Secrets, Settings
from .db import Database, FetchState, utcnow
from .http import PoliteClient
from .models import Listing
from .relist import active_listings as relist_active
from .relist import expand_to_plots, find_relists
from .notify.telegram import TelegramClient
from .scoring import ScoredListing, score_listings
from .sources import Source, enabled_sources

log = logging.getLogger(__name__)
LOCAL_TZ = ZoneInfo("Europe/Prague")


@dataclass
class SourceReport:
    name: str
    pages: int = 0
    seen: int = 0
    new: int = 0
    updated: int = 0
    removed: int = 0
    complete: bool = False
    error: str | None = None


@dataclass
class DetailsReport:
    pending: int = 0
    fetched: int = 0
    errors: int = 0


@dataclass
class RunReport:
    sources: list[SourceReport] = field(default_factory=list)
    details: DetailsReport = field(default_factory=DetailsReport)
    candidates: list[ScoredListing] = field(default_factory=list)
    sent: list[ScoredListing] = field(default_factory=list)
    notify_skipped_reason: str | None = None

    @property
    def paused(self) -> bool:
        """True if the run time limit cut fetching short; the next run continues."""
        sources_unfinished = any(not s.complete and s.error is None for s in self.sources)
        details_unfinished = self.details.fetched + self.details.errors < self.details.pending
        return sources_unfinished or details_unfinished


def is_full_sweep_day(settings: Settings, now: datetime) -> bool:
    return WEEKDAYS[now.astimezone(LOCAL_TZ).weekday()] == settings.fetch.full_sweep_weekday


def fetch_source(
    source: Source,
    db: Database,
    client: PoliteClient,
    *,
    full_sweep: bool,
    deadline: float,
    clock: Callable[[], float],
    now: Callable[[], datetime],
) -> SourceReport:
    report = SourceReport(source.name)
    state = db.get_fetch_state(source.name)
    if state is None:
        state = FetchState(cursor={}, pass_started_at=now(), full_pass=full_sweep or source.always_full)
    else:
        log.info("%s: resuming interrupted pass at %s", source.name, state.cursor)

    cursor: dict | None = state.cursor or None
    while True:
        if report.pages > 0 and clock() + client.delay_seconds > deadline:
            state.cursor = cursor or {}
            db.set_fetch_state(source.name, state)
            log.info("%s: run time limit reached; will resume at %s", source.name, cursor)
            return report
        try:
            page = source.fetch_page(client, cursor)
        except Exception as exc:  # one broken source must not stop the others
            log.exception("%s: fetch failed", source.name)
            report.error = f"{type(exc).__name__}: {exc}"
            if cursor:
                state.cursor = cursor
                db.set_fetch_state(source.name, state)
            return report

        report.pages += 1
        page_new = 0
        ts = now()
        for listing in page.listings:
            result = db.upsert(listing, ts)
            report.seen += 1
            if result == "new":
                report.new += 1
                page_new += 1
            elif result == "updated":
                report.updated += 1

        cursor = page.next_cursor
        if cursor is None:
            break
        if not state.full_pass and page_new == 0:
            log.info("%s: incremental pass reached known listings, stopping", source.name)
            break
        state.cursor = cursor
        db.set_fetch_state(source.name, state)

    db.clear_fetch_state(source.name)
    if state.full_pass:
        report.removed = db.mark_removed(source.name, state.pass_started_at, now())
    report.complete = True
    return report


def needs_details(listing: Listing, sources_with_details: set[str]) -> bool:
    return listing.source in sources_with_details and listing.details_fetched_at is None


def fetch_details(
    sources: list[Source],
    db: Database,
    client: PoliteClient,
    settings: Settings,
    *,
    deadline: float,
    clock: Callable[[], float],
    now: Callable[[], datetime],
) -> DetailsReport:
    """Fetch descriptions for listings that pass the hard filters (except keywords) and lack them.

    Best-scoring listings go first, so if the run time runs out, the likely Telegram picks are covered.
    """
    report = DetailsReport()
    by_name = {s.name: s for s in sources if s.has_details}
    if not by_name:
        return report
    pending = [
        s.listing
        for s in score_listings(db.active_listings(), settings, now(), keyword_filter=False)
        if needs_details(s.listing, set(by_name))
    ]
    report.pending = len(pending)
    for i, listing in enumerate(pending):
        if i > 0 and clock() + client.delay_seconds > deadline:
            log.info("details: run time limit reached, %d left for the next run", len(pending) - i)
            break
        try:
            details = by_name[listing.source].fetch_details(client, listing)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 410):  # listing was taken down meanwhile
                db.set_details(listing.id, description="", price_note=None, area_m2=None, now=now())
                report.fetched += 1
                continue
            log.warning("details for %s failed: %s", listing.id, exc)
            report.errors += 1
            continue
        except Exception as exc:
            log.warning("details for %s failed: %s", listing.id, exc)
            report.errors += 1
            continue
        db.set_details(
            listing.id,
            description=details.description,
            price_note=details.price_note,
            area_m2=details.area_m2,
            now=now(),
        )
        report.fetched += 1
    return report


def pick_candidates(
    db: Database,
    settings: Settings,
    now: datetime,
    sources_with_details: set[str] = frozenset(),
    hidden_ids: set[str] = frozenset(),
) -> list[ScoredListing]:
    all_listings = db.all_listings()
    index = find_relists(all_listings)
    active = relist_active(all_listings, index)
    # A plot sent or hidden once stays excluded when it is re-listed as a new ad.
    excluded_plots = expand_to_plots(db.sent_ids() | set(hidden_ids), index)
    exclude = {l.id for l in active if index.root(l.id) in excluded_plots}
    scored = score_listings(active, settings, now, exclude_ids=exclude)
    ready = [s for s in scored if not needs_details(s.listing, sources_with_details)]
    return [s for s in ready if s.score >= settings.telegram.min_score][: settings.telegram.top_n]


def run(
    settings: Settings,
    db: Database,
    secrets: Secrets,
    *,
    dry_run: bool = False,
    hidden_ids: set[str] = frozenset(),
    sources: list[Source] | None = None,
    client: PoliteClient | None = None,
    telegram: TelegramClient | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = utcnow,
) -> RunReport:
    report = RunReport()
    deadline = clock() + settings.fetch.max_run_minutes * 60
    full_sweep = is_full_sweep_day(settings, now())
    own_client = client is None
    client = client or PoliteClient(settings.fetch.delay_seconds, settings.fetch.user_agent)
    sources = sources if sources is not None else enabled_sources(settings)
    try:
        for source in sources:
            sr = fetch_source(source, db, client, full_sweep=full_sweep, deadline=deadline, clock=clock, now=now)
            report.sources.append(sr)
            log.info("%s: %s", source.name, sr)
        report.details = fetch_details(sources, db, client, settings, deadline=deadline, clock=clock, now=now)
        log.info("details: %s", report.details)
    finally:
        if own_client:
            client.close()

    with_details = {s.name for s in sources if s.has_details}
    report.candidates = pick_candidates(db, settings, now(), with_details, hidden_ids)

    if report.paused:
        report.notify_skipped_reason = "a source pass is unfinished; it resumes on the next run"
    elif dry_run:
        report.notify_skipped_reason = "dry run"
    elif not settings.telegram.enabled:
        report.notify_skipped_reason = "telegram disabled in config"
    elif not report.candidates:
        report.notify_skipped_reason = f"no new listing reached min_score {settings.telegram.min_score}"
    elif not (secrets.telegram_bot_token and secrets.telegram_chat_id):
        report.notify_skipped_reason = "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set"
    else:
        telegram = telegram or TelegramClient(secrets.telegram_bot_token)
        for item in report.candidates:
            telegram.send_listing(secrets.telegram_chat_id, item)
            db.mark_sent(item.listing.id, item.score, now())
            report.sent.append(item)
    return report
