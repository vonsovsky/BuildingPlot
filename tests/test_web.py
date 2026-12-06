import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import NOW, make_listing
from fastapi.testclient import TestClient

from plotfinder.config import Settings, load_settings
from plotfinder.db import Database
from plotfinder.flags import load_flags
from plotfinder.pipeline import pick_candidates
from plotfinder.web.app import ListQuery, create_app

REPO_CONFIG = Path(__file__).parent.parent / "config.yaml"


@pytest.fixture
def env(tmp_path):
    config = tmp_path / "config.yaml"
    shutil.copy(REPO_CONFIG, config)
    db_path = tmp_path / "plots.sqlite"
    db = Database(db_path)
    for listing in [
        make_listing("cheap", price_czk=1_200_000, municipality="Želešice", lat=49.12, lon=16.58),
        make_listing("pricey", price_czk=2_900_000, municipality="Kuřim", lat=49.30, lon=16.53),
        make_listing("far", price_czk=900_000, municipality="Zlín", lat=49.22, lon=17.66),  # > 40 km from Brno
        make_listing("cottage", price_czk=800_000, municipality="Chatová"),
    ]:
        db.upsert(listing, NOW - timedelta(days=1))
    db.set_details("test:cottage", description="rekreační pozemek s chatou", price_note=None, area_m2=None, now=NOW)
    db.close()
    flags = tmp_path / "flags.yaml"
    app = create_app(config_path=config, db_path=db_path, flags_path=flags, repo=tmp_path)
    return TestClient(app), config, db_path, flags


def test_list_shows_only_plots_within_limits(env):
    client, *_ = env
    html = client.get("/").text
    assert "Želešice" in html and "Kuřim" in html
    assert "Zlín</a>" not in html  # outside max_km
    assert "Chatová" not in html  # exclude_keywords


def test_ignore_limits_shows_everything_with_keyword_badge(env):
    client, *_ = env
    html = client.get("/?all_plots=1").text
    assert "Zlín</a>" in html and "Chatová" in html
    assert "“rekreační pozem”" in html


def test_filters_and_sort(env):
    client, *_ = env
    html = client.get("/?price_max=2000000", headers={"HX-Request": "true"}).text
    assert "Želešice" in html and "Kuřim" not in html
    assert "<html" not in html  # htmx gets just the partial
    html = client.get("/?sort=price&all_plots=1").text
    assert html.index("Chatová") < html.index("Zlín</a>") < html.index("Želešice")


def test_hide_removes_from_list_and_from_telegram_candidates(env):
    client, _, db_path, flags_path = env
    r = client.post("/plot/test:cheap/hidden?ctx=card")
    assert r.status_code == 200 and r.text == ""
    assert load_flags(flags_path).hidden == {"test:cheap"}
    assert "Želešice" not in client.get("/").text
    assert "Želešice" in client.get("/?show=hidden").text

    db = Database(db_path)
    picks = pick_candidates(db, Settings(), NOW, hidden_ids=load_flags(flags_path).hidden)
    assert all(p.listing.id != "test:cheap" for p in picks)


def test_favourite_toggle_returns_button(env):
    client, _, _, flags_path = env
    r = client.post("/plot/test:pricey/favourite?ctx=card")
    assert "★ Favourite" in r.text
    assert load_flags(flags_path).favourite == {"test:pricey"}
    assert "Kuřim" in client.get("/?show=favourites").text
    client.post("/plot/test:pricey/favourite?ctx=card")
    assert load_flags(flags_path).favourite == set()


def test_detail_page(env):
    client, *_ = env
    html = client.get("/plot/test:cottage").text
    assert "<mark>rekreační pozem</mark>" in html
    assert "Score breakdown" in html
    assert client.get("/plot/test:nope").status_code == 404


def test_map_json(env):
    client, *_ = env
    items = client.get("/map.json").json()["items"]
    assert {i["place"] for i in items} == {"Želešice", "Kuřim"}
    assert items[0]["url"].startswith("/plot/")


def _form_from_page(client):
    """Default form values, as the browser would submit them."""
    from plotfinder.web.app import settings_to_form

    values = settings_to_form(load_settings(client.app_config))
    data = {k: v for k, v in values.items() if not isinstance(v, (list, bool))}
    data["regions"] = values["regions"]
    for checkbox in ("sources.sreality", "telegram.enabled"):
        if values[checkbox]:
            data[checkbox] = "on"
    return data


def test_settings_save_keeps_comments_and_changes_values(env):
    client, config, *_ = env
    client.app_config = config
    form = _form_from_page(client) | {"filters.price_max": "2500000", "scoring.distance": "0.5", "action": "save"}
    r = client.post("/settings", data=form)
    assert r.status_code == 200 and "Saved" in r.text
    s = load_settings(config)
    assert s.filters.price_max == 2_500_000
    assert s.scoring.distance == 0.5
    assert s.filters.exclude_keywords == Settings().filters.exclude_keywords
    text = config.read_text()
    assert "# Hard limits" in text  # comments survived
    assert "price_max: 2500000" in text
    assert "Brno: [49.1951, 16.6068]" in text


def test_settings_unchanged_save_is_identical(env):
    client, config, *_ = env
    client.app_config = config
    before = config.read_text()
    client.post("/settings", data=_form_from_page(client) | {"action": "save"})
    assert config.read_text() == before


def test_settings_invalid_regex_not_saved(env):
    client, config, *_ = env
    client.app_config = config
    before = config.read_text()
    form = _form_from_page(client) | {"exclude_keywords": "(unclosed", "action": "save"}
    r = client.post("/settings", data=form)
    assert r.status_code == 400
    assert "invalid exclude_keywords pattern" in r.text
    assert config.read_text() == before


def test_settings_preview(env):
    client, config, *_ = env
    client.app_config = config
    html = client.post("/settings/preview", data=_form_from_page(client)).text
    assert "<strong>2</strong> of 4 plots pass" in html
    form = _form_from_page(client) | {"max_km.Brno": "", "max_km.Zlín": ""}
    html = client.post("/settings/preview", data=form).text
    assert "<strong>3</strong> of 4 plots pass" in html  # Zlín plot now in, cottage still excluded
    html = client.post("/settings/preview", data=_form_from_page(client) | {"cities": "nonsense"}).text
    assert "expected &#39;Name: lat, lon&#39;" in html


def test_list_query_roundtrip():
    q = ListQuery.from_params({"price_max": "2000000", "sort": "price", "all_plots": "1", "page": "2", "q": ""})
    assert q.to_params() == "price_max=2000000&sort=price&all_plots=1&page=2"
    assert ListQuery.from_params({"price_max": "abc", "sort": "evil"}).sort == "score"


def test_trends_page_and_static(env):
    client, *_ = env
    html = client.get("/trends?period=all&scope=all").text
    assert "Plots on the market" in html and 'id="chart-median"' in html
    assert '"dates":' in html  # chart data embedded
    assert client.get("/static/charts.js").status_code == 200
    assert client.get("/trends?period=evil&scope=x").status_code == 200  # bad params fall back to defaults
