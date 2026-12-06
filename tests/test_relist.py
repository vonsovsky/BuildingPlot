from datetime import timedelta

from conftest import NOW, make_listing

from plotfinder.config import Secrets, Settings
from plotfinder.pipeline import pick_candidates
from plotfinder.relist import active_listings, effective, find_relists

DAY = timedelta(days=1)


def _old(source_id="old", **kw):
    defaults = dict(first_seen=NOW - 30 * DAY, last_seen=NOW - 5 * DAY, removed_at=NOW - 4 * DAY)
    return make_listing(source_id, **(defaults | kw))


def _new(source_id="new", **kw):
    defaults = dict(first_seen=NOW - 5 * DAY, last_seen=NOW)
    return make_listing(source_id, **(defaults | kw))


def test_relist_detected_with_price_cut():
    old = _old(price_czk=2_000_000)
    new = _new(price_czk=1_850_000, lat=49.2503, lon=16.6004, area_m2=1005)  # ~40 m away, +0.5 % area
    index = find_relists([old, new])
    assert index.predecessor == {"test:new": "test:old"}
    assert [l.id for l in index.chain("test:new")] == ["test:old", "test:new"]

    eff = effective(new, index)
    assert eff.first_seen == old.first_seen  # not new any more
    assert eff.previous_price_czk == 2_000_000
    assert eff.price_changed_at == new.first_seen


def test_not_relist_when_too_different():
    old = _old()
    assert not find_relists([old, _new(area_m2=1100)]).predecessor  # area +10 %
    assert not find_relists([old, _new(lat=49.26)]).predecessor  # ~1.1 km away
    assert not find_relists([old, _new(price_czk=3_000_000)]).predecessor  # +50 %
    assert not find_relists([_old(removed_at=None), _new()]).predecessor  # old still online


def test_parallel_identical_parcels_are_not_relists():
    # Three identical parcels of one development, all online for weeks.
    a = _old("a", first_seen=NOW - 40 * DAY, last_seen=NOW - 2 * DAY, removed_at=NOW - DAY)  # one sold
    b = make_listing("b", first_seen=NOW - 40 * DAY, last_seen=NOW)
    c = make_listing("c", first_seen=NOW - 39 * DAY, last_seen=NOW)
    assert not find_relists([a, b, c]).predecessor


def test_chain_of_three_and_one_to_one():
    first = _old("1", first_seen=NOW - 60 * DAY, last_seen=NOW - 31 * DAY, removed_at=NOW - 30 * DAY)
    second = _old("2", first_seen=NOW - 30 * DAY, price_czk=1_900_000)
    third = _new("3", price_czk=1_800_000)
    # Matches "1" on price even better, but appeared 25 days after "1" vanished; "2" appeared that day.
    late = _new("4", price_czk=1_990_000, lat=49.2501)
    index = find_relists([first, second, third, late])
    assert [l.source_id for l in index.chain("test:3")] == ["1", "2", "3"]
    assert [l.source_id for l in index.chain("test:4")] == ["4"]
    assert len(set(index.successor.values())) == len(index.successor)  # one-to-one


def test_active_listings_skip_removed():
    old, new = _old(), _new()
    index = find_relists([old, new])
    assert [l.id for l in active_listings([old, new], index)] == ["test:new"]


def test_sent_plot_not_sent_again_after_relist(db):
    old = _old(price_czk=1_500_000)
    db.upsert(old, old.first_seen)
    db.mark_sent(old.id, 0.8, old.first_seen)
    db.conn.execute(
        "UPDATE listings SET last_seen=?, removed_at=? WHERE id=?",
        (old.last_seen.isoformat(), old.removed_at.isoformat(), old.id),
    )
    new = _new(price_czk=1_450_000)
    db.upsert(new, new.first_seen)
    assert pick_candidates(db, Settings(), NOW) == []

    other = _new("other", price_czk=1_000_000, lat=49.30, lon=16.55)
    db.upsert(other, NOW)
    assert [s.listing.id for s in pick_candidates(db, Settings(), NOW)] == ["test:other"]
