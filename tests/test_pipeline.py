from datetime import timedelta

import httpx
from conftest import NOW, make_listing

from plotfinder.config import Secrets, Settings
from plotfinder.http import PoliteClient
from plotfinder.notify.telegram import format_caption
from plotfinder.pipeline import run
from plotfinder.sources.base import Details, Page


class FakeSource:
    name = "test"

    def __init__(self, pages, always_full=True, descriptions: dict[str, str] | None = None):
        self.pages = pages
        self.always_full = always_full
        self.descriptions = descriptions
        self.has_details = descriptions is not None
        self.calls: list[dict | None] = []
        self.detail_calls: list[str] = []

    def fetch_page(self, client, cursor):
        self.calls.append(cursor)
        i = (cursor or {}).get("page", 0)
        nxt = {"page": i + 1} if i + 1 < len(self.pages) else None
        return Page(self.pages[i], nxt)

    def fetch_details(self, client, listing):
        self.detail_calls.append(listing.source_id)
        return Details(self.descriptions.get(listing.source_id, ""), area_m2=None)


class FakeTelegram:
    def __init__(self):
        self.sent = []

    def send_listing(self, chat_id, item):
        self.sent.append((chat_id, item.listing.id))


class Clock:
    def __init__(self, step: float):
        self.t, self.step = 0.0, step

    def __call__(self) -> float:
        self.t += self.step
        return self.t


SECRETS = Secrets("token", "chat")
DUMMY_CLIENT = PoliteClient(0, "t", transport=httpx.MockTransport(lambda r: httpx.Response(200)))


def _run(db, source, *, settings=None, clock=None, now=NOW, telegram=None, **kw):
    return run(
        settings or Settings(),
        db,
        SECRETS,
        sources=[source],
        client=DUMMY_CLIENT,
        telegram=telegram or FakeTelegram(),
        clock=clock or Clock(0),
        now=lambda: now,
        **kw,
    )


def test_sends_best_once_and_not_again(db):
    pages = [[make_listing("a", price_czk=1_000_000), make_listing("b", price_czk=2_900_000)]]
    tg = FakeTelegram()
    report = _run(db, FakeSource(pages), telegram=tg)
    assert tg.sent == [("chat", "test:a")]
    assert report.sources[0].new == 2

    tg2 = FakeTelegram()
    _run(db, FakeSource(pages), telegram=tg2, now=NOW + timedelta(days=1))
    assert tg2.sent == [("chat", "test:b")] or tg2.sent == []  # never "a" again


def test_dry_run_sends_nothing(db):
    tg = FakeTelegram()
    report = _run(db, FakeSource([[make_listing("a")]]), telegram=tg, dry_run=True)
    assert tg.sent == []
    assert report.notify_skipped_reason == "dry run"
    assert db.sent_ids() == set()


def test_time_limit_pauses_and_next_run_resumes(db):
    settings = Settings.model_validate({"fetch": {"max_run_minutes": 1, "delay_seconds": 0}})
    pages = [[make_listing("a")], [make_listing("b")], [make_listing("c")]]
    tg = FakeTelegram()
    # Each clock() call advances 50 s: deadline = 50 + 60 = 110; after page 1 the clock reads 100
    # (continue), after page 2 it reads 150 (stop).
    report = _run(db, FakeSource(pages), settings=settings, clock=Clock(50), telegram=tg)
    assert report.paused
    assert tg.sent == []  # no message until the pass is complete
    assert db.get_fetch_state("test").cursor == {"page": 2}

    source = FakeSource(pages)
    report = _run(db, source, settings=settings, clock=Clock(0), telegram=tg)
    assert source.calls == [{"page": 2}]
    assert report.sources[0].complete
    assert db.get_fetch_state("test") is None
    assert len(tg.sent) == 1


def test_full_pass_marks_missing_listings_removed(db):
    _run(db, FakeSource([[make_listing("a"), make_listing("b")]]), dry_run=True)
    report = _run(db, FakeSource([[make_listing("a")]]), now=NOW + timedelta(days=1), dry_run=True)
    assert report.sources[0].removed == 1
    assert {l.source_id for l in db.active_listings()} == {"a"}


def test_incremental_pass_stops_at_known_listings(db):
    pages = [[make_listing("a")], [make_listing("b")]]
    _run(db, FakeSource(pages), dry_run=True)
    source = FakeSource(pages, always_full=False)
    report = _run(db, source, now=NOW + timedelta(days=1), dry_run=True)  # Friday: not a sweep day
    assert source.calls == [None]
    assert report.sources[0].removed == 0


def test_price_change_tracked(db):
    _run(db, FakeSource([[make_listing("a", price_czk=2_000_000)]]), dry_run=True)
    report = _run(db, FakeSource([[make_listing("a", price_czk=1_800_000)]]), dry_run=True)
    assert report.sources[0].updated == 1
    listing = db.get("test:a")
    assert listing.previous_price_czk == 2_000_000
    assert [p for _, p in db.price_history("test:a")] == [2_000_000, 1_800_000]


def test_failing_source_does_not_block_others(db):
    class Broken:
        name, always_full, has_details = "broken", True, False

        def fetch_page(self, client, cursor):
            raise httpx.ConnectError("down")

    tg = FakeTelegram()
    report = run(
        Settings(), db, SECRETS, sources=[Broken(), FakeSource([[make_listing("a")]])],
        client=DUMMY_CLIENT, telegram=tg, clock=Clock(0), now=lambda: NOW,
    )
    assert report.sources[0].error
    assert tg.sent == [("chat", "test:a")]


def test_details_fetched_once_and_recreational_plot_excluded(db):
    pages = [[
        make_listing("cottage", price_czk=900_000),  # cheapest, would win on price
        make_listing("house", price_czk=2_000_000),
        make_listing("far", price_czk=1_000_000, lat=50.5, lon=16.6),  # fails max_km: no detail fetch
    ]]
    descriptions = {
        "cottage": "Dle územního plánu je pozemek v ploše individuální rekreace, lze postavit chatu.",
        "house": "Stavební pozemek pro rodinný dům, sítě na hranici.",
    }
    source = FakeSource(pages, descriptions=descriptions)
    tg = FakeTelegram()
    report = _run(db, source, telegram=tg)
    assert sorted(source.detail_calls) == ["cottage", "house"]
    assert report.details.fetched == 2
    assert tg.sent == [("chat", "test:house")]

    source2 = FakeSource(pages, descriptions=descriptions)
    _run(db, source2, now=NOW + timedelta(days=1), dry_run=True)
    assert source2.detail_calls == []  # already fetched


def test_no_message_until_details_finished(db):
    settings = Settings.model_validate({"fetch": {"max_run_minutes": 1, "delay_seconds": 0}})
    pages = [[make_listing("a"), make_listing("b"), make_listing("c")]]
    source = FakeSource(pages, descriptions={})
    tg = FakeTelegram()
    report = _run(db, source, settings=settings, clock=Clock(50), telegram=tg)
    assert 0 < report.details.fetched < 3
    assert report.paused
    assert tg.sent == []


def test_caption_contains_key_facts(db):
    _run(db, FakeSource([[make_listing("a", images=["https://img/x.jpg"])]]), dry_run=True)
    report = _run(db, FakeSource([[make_listing("a", images=["https://img/x.jpg"])]]), dry_run=True)
    caption = format_caption(report.candidates[0])
    assert "2 000 000 Kč" in caption
    assert "1 000 m²" in caption
    assert "2 000 Kč/m²" in caption
    assert "Brno" in caption and "km" in caption
    assert 'href="https://example.com/a"' in caption
