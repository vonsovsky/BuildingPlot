from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from plotfinder.db import Database
from plotfinder.models import Listing

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc)  # a Thursday


@pytest.fixture
def sreality_json() -> dict:
    return json.loads((FIXTURES / "sreality_search.json").read_text(encoding="utf-8"))


@pytest.fixture
def db():
    database = Database(":memory:")
    yield database
    database.close()


def make_listing(source_id: str = "1", **kw) -> Listing:
    defaults = dict(
        source="test",
        source_id=source_id,
        url=f"https://example.com/{source_id}",
        title=f"Plot {source_id}",
        price_czk=2_000_000,
        area_m2=1000.0,
        lat=49.25,  # ~10 km north of Brno
        lon=16.60,
        municipality="Somewhere",
        district="Brno-venkov",
        region="Jihomoravský kraj",
    )
    defaults.update(kw)
    return Listing(**defaults)
