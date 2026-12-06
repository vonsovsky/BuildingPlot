# BuildingPlot

Finds building plots (stavební pozemky) for sale in Jihomoravský and Zlínský kraj, scores them by your settings
and sends the most interesting new offer to Telegram once a day.

Sources: **Sreality.cz** (public JSON API). Bezrealitky.cz and realitni-pes.cz are planned.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,web]"
```

## Web UI

```bash
.venv/bin/python -m plotfinder serve     # then open http://127.0.0.1:8000
```

The web UI downloads the latest database from the `data` branch first; use `--no-pull` to skip that.

- **Listings**: cards with photo, price, m², Kč/m², distance, score and the reasons behind it. Filter by text, price, area,
  km and region. Views: new, favourites, hidden, sent. "Ignore my limits" shows every plot, with the keyword that
  excluded it.
- **Map**: the same filters, with markers coloured by score.
- **Trends**: market history over 7, 30 or 90 days, or since tracking began, for both regions or one, and for
  plots within your limits or all of them. It shows headline numbers, median Kč/m² and supply per region per day,
  new versus gone plots per week, and tables of price cuts, plots gone from the market (with days listed),
  re-listed plots, and a district comparison between the start and end of the period.
- **Re-listing detection**: when an ad disappears and the same plot reappears as a new ad (≤150 m away, same area
  ±2 %, price within ±25 %, posted when the old ad disappeared), both ads count as one plot. A re-list is not
  "new", a cheaper re-list counts as a price cut, and a plot already sent to Telegram (or hidden) is never sent
  again under its new ad.
- **Plot detail**: photos, description (excluded keywords highlighted), score breakdown, price history and nearby
  amenities.
- **Settings**: every `config.yaml` option, with a live preview of what passes and what would be sent at 09:00.
  *Save* writes `config.yaml` and keeps its comments. *Save & push* also commits and pushes it.
- **Hide / Favourite**: stored in `flags.yaml`. Hidden plots are never sent to Telegram. Use
  *Push hidden/favourites* (or *Save & push*) so the daily run knows about them.

## Usage

```bash
# Fetch, score and print the top 5. Sends nothing.
.venv/bin/python -m plotfinder run --dry-run

# Fetch, score and send the best new offer to Telegram
.venv/bin/python -m plotfinder run

# Tests
.venv/bin/python -m pytest
```

Add `-v` for detailed logs, for example `python -m plotfinder -v run --dry-run`.

Data is stored in `data/plots.sqlite`, with first-seen dates, price history and removed listings.

## Settings: `config.yaml`

| Section | What it does |
|---|---|
| `fetch.delay_seconds` | Pause between HTTP calls. Slow values (60, 3600) are fine; long runs pause at `max_run_minutes` and resume next run. |
| `filters` | Hard limits: price, area, max km from cities, and `exclude_keywords` (recreational plots, cottages, co-ownership shares, auctions). |
| `cities` | Reference cities used for distances (straight line). |
| `scoring` | Weights for price/m² vs. district median, distance, total price, amenities (school, shop, bus) and freshness (new or price drop). |
| `telegram` | `top_n` offers per day, and `min_score`. If no new offer reaches `min_score`, nothing is sent. |

Each Sreality listing that passes the filters has its detail page fetched once, so the description can be
checked against `exclude_keywords`. Agents often list recreational (cottage-only) plots as "stavební".

## Daily run (GitHub Actions)

`.github/workflows/daily.yml` runs every day at **09:00 Prague time**, adjusting automatically for summer and
winter time. GitHub sometimes starts scheduled jobs 5–20 minutes late.

- **Database:** stored on the `data` branch, which is overwritten on every run. To get it locally:
  `git fetch origin data && git show origin/data:plots.sqlite > data/plots.sqlite`
- **Run manually:** repo → Actions → *Daily plot search* → *Run workflow*. Tick *dry run* to skip Telegram.
  From the terminal: `gh workflow run daily.yml -f dry_run=true`.
- **Failures:** if a source fails, the run fails and GitHub emails you.
- **Settings:** commit and push changes to `config.yaml` and `flags.yaml`, or use *Save & push* in the web UI.
  The next run uses them.

## Telegram

1. In Telegram, message **@BotFather** with `/newbot` and copy the token.
2. Send any message to your new bot.
3. `export TELEGRAM_BOT_TOKEN=...` and run `python -m plotfinder test-telegram`. This prints your chat id.
4. `export TELEGRAM_CHAT_ID=...` and run `test-telegram` again. A test message arrives.
5. Add both as repo secrets for the daily run. Each command prompts for the value, so it stays out of shell history:
   `gh secret set TELEGRAM_BOT_TOKEN` and `gh secret set TELEGRAM_CHAT_ID`
