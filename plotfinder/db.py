from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from .models import Listing

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    price_czk INTEGER,
    area_m2 REAL,
    lat REAL,
    lon REAL,
    municipality TEXT,
    district TEXT,
    region TEXT,
    images TEXT NOT NULL DEFAULT '[]',
    poi TEXT NOT NULL DEFAULT '{}',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    removed_at TEXT,
    previous_price_czk INTEGER,
    price_changed_at TEXT,
    description TEXT,
    price_note TEXT,
    details_fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_listings_source ON listings(source, last_seen);

CREATE TABLE IF NOT EXISTS price_history (
    listing_id TEXT NOT NULL REFERENCES listings(id),
    price_czk INTEGER,
    seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_price_history ON price_history(listing_id, seen_at);

CREATE TABLE IF NOT EXISTS sent_notifications (
    listing_id TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    score REAL NOT NULL
);

-- Resume point for a source whose pass was interrupted by the run time limit.
CREATE TABLE IF NOT EXISTS fetch_state (
    source TEXT PRIMARY KEY,
    cursor TEXT NOT NULL,
    pass_started_at TEXT NOT NULL,
    full_pass INTEGER NOT NULL
);
"""

UpsertResult = Literal["new", "updated", "unchanged"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


@dataclass
class FetchState:
    cursor: dict
    pass_started_at: datetime
    full_pass: bool


class Database:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # --- listings -------------------------------------------------------------------------

    def upsert(self, listing: Listing, now: datetime) -> UpsertResult:
        row = self.conn.execute(
            "SELECT price_czk, removed_at FROM listings WHERE id = ?", (listing.id,)
        ).fetchone()
        values = {
            "id": listing.id,
            "source": listing.source,
            "source_id": listing.source_id,
            "url": listing.url,
            "title": listing.title,
            "price_czk": listing.price_czk,
            "area_m2": listing.area_m2,
            "lat": listing.lat,
            "lon": listing.lon,
            "municipality": listing.municipality,
            "district": listing.district,
            "region": listing.region,
            "images": json.dumps(listing.images),
            "poi": json.dumps(listing.poi),
            "now": _ts(now),
        }
        with self.conn:
            if row is None:
                self.conn.execute(
                    """INSERT INTO listings (id, source, source_id, url, title, price_czk, area_m2, lat, lon,
                           municipality, district, region, images, poi, first_seen, last_seen)
                       VALUES (:id, :source, :source_id, :url, :title, :price_czk, :area_m2, :lat, :lon,
                           :municipality, :district, :region, :images, :poi, :now, :now)""",
                    values,
                )
                self._add_price(listing.id, listing.price_czk, now)
                return "new"

            price_changed = row["price_czk"] != listing.price_czk
            self.conn.execute(
                """UPDATE listings SET url=:url, title=:title, price_czk=:price_czk,
                       area_m2=CASE WHEN details_fetched_at IS NULL THEN :area_m2 ELSE area_m2 END,
                       lat=:lat, lon=:lon, municipality=:municipality, district=:district, region=:region,
                       images=:images, poi=:poi, last_seen=:now, removed_at=NULL
                   WHERE id=:id""",
                values,
            )
            if price_changed:
                self.conn.execute(
                    "UPDATE listings SET previous_price_czk=?, price_changed_at=? WHERE id=?",
                    (row["price_czk"], _ts(now), listing.id),
                )
                self._add_price(listing.id, listing.price_czk, now)
                return "updated"
            return "updated" if row["removed_at"] else "unchanged"

    def _add_price(self, listing_id: str, price: int | None, now: datetime) -> None:
        self.conn.execute(
            "INSERT INTO price_history (listing_id, price_czk, seen_at) VALUES (?, ?, ?)",
            (listing_id, price, _ts(now)),
        )

    def set_details(
        self,
        listing_id: str,
        *,
        description: str | None,
        price_note: str | None,
        area_m2: float | None,
        now: datetime,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """UPDATE listings SET description=?, price_note=?, details_fetched_at=?,
                       area_m2=COALESCE(?, area_m2)
                   WHERE id=?""",
                (description, price_note, _ts(now), area_m2, listing_id),
            )

    def mark_removed(self, source: str, not_seen_since: datetime, now: datetime) -> int:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE listings SET removed_at=? WHERE source=? AND removed_at IS NULL AND last_seen < ?",
                (_ts(now), source, _ts(not_seen_since)),
            )
        return cur.rowcount

    def active_listings(self) -> list[Listing]:
        rows = self.conn.execute("SELECT * FROM listings WHERE removed_at IS NULL").fetchall()
        return [self._row_to_listing(r) for r in rows]

    def all_listings(self) -> list[Listing]:
        """Including removed ones (needed for re-list detection and trends)."""
        return [self._row_to_listing(r) for r in self.conn.execute("SELECT * FROM listings")]

    def all_price_history(self) -> dict[str, list[tuple[datetime, int | None]]]:
        out: dict[str, list[tuple[datetime, int | None]]] = {}
        for r in self.conn.execute("SELECT listing_id, seen_at, price_czk FROM price_history ORDER BY seen_at"):
            out.setdefault(r["listing_id"], []).append((_dt(r["seen_at"]), r["price_czk"]))
        return out

    def get(self, listing_id: str) -> Listing | None:
        row = self.conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
        return self._row_to_listing(row) if row else None

    def price_history(self, listing_id: str) -> list[tuple[datetime, int | None]]:
        rows = self.conn.execute(
            "SELECT seen_at, price_czk FROM price_history WHERE listing_id=? ORDER BY seen_at", (listing_id,)
        ).fetchall()
        return [(_dt(r["seen_at"]), r["price_czk"]) for r in rows]

    @staticmethod
    def _row_to_listing(r: sqlite3.Row) -> Listing:
        return Listing(
            source=r["source"],
            source_id=r["source_id"],
            url=r["url"],
            title=r["title"],
            price_czk=r["price_czk"],
            area_m2=r["area_m2"],
            lat=r["lat"],
            lon=r["lon"],
            municipality=r["municipality"],
            district=r["district"],
            region=r["region"],
            images=json.loads(r["images"]),
            poi=json.loads(r["poi"]),
            description=r["description"],
            price_note=r["price_note"],
            details_fetched_at=_dt(r["details_fetched_at"]),
            first_seen=_dt(r["first_seen"]),
            last_seen=_dt(r["last_seen"]),
            removed_at=_dt(r["removed_at"]),
            previous_price_czk=r["previous_price_czk"],
            price_changed_at=_dt(r["price_changed_at"]),
        )

    # --- notifications ----------------------------------------------------------------------

    def sent_ids(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT DISTINCT listing_id FROM sent_notifications")}

    def mark_sent(self, listing_id: str, score: float, now: datetime) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO sent_notifications (listing_id, sent_at, score) VALUES (?, ?, ?)",
                (listing_id, _ts(now), score),
            )

    # --- fetch resume state -----------------------------------------------------------------

    def get_fetch_state(self, source: str) -> FetchState | None:
        row = self.conn.execute("SELECT * FROM fetch_state WHERE source = ?", (source,)).fetchone()
        if row is None:
            return None
        return FetchState(json.loads(row["cursor"]), _dt(row["pass_started_at"]), bool(row["full_pass"]))

    def set_fetch_state(self, source: str, state: FetchState) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO fetch_state (source, cursor, pass_started_at, full_pass) VALUES (?, ?, ?, ?)
                   ON CONFLICT(source) DO UPDATE SET cursor=excluded.cursor,
                       pass_started_at=excluded.pass_started_at, full_pass=excluded.full_pass""",
                (source, json.dumps(state.cursor), _ts(state.pass_started_at), int(state.full_pass)),
            )

    def clear_fetch_state(self, source: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM fetch_state WHERE source = ?", (source,))
