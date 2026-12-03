from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator

Region = Literal["jihomoravsky", "zlinsky"]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS: tuple[Weekday, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

DEFAULT_CONFIG_PATH = Path("config.yaml")
DEFAULT_DB_PATH = Path("data/plots.sqlite")

# Listings that are filed as building plots but are not suitable for a family house.
DEFAULT_EXCLUDE_KEYWORDS = (
    r"rekreační (pozem|objekt|stavb|chat|zázem)",  # recreational plot / cottage
    r"plo(ch|š)\w* (pro |individuální |hromadné |rodinné )?rekreac",  # zoned for recreation in the land-use plan
    r"\bchat(a|u|y|ou|ky|ku)\b",  # cottage
    # Co-ownership share of the plot itself ("podíl o velikosti 1/2", "ideální 1/3"). A share of the access road
    # ("podíl z 249 m² příjezdové cesty") or "100% podíl" is fine and must not match.
    r"podíl\w* (o velikosti |ve výši |id\. |ideální )?\d{1,2}/\d{1,2}\b|ideální(ho|ch)? (podíl\w* )?\d{1,2}/\d{1,2}\b",
    r"dražb",  # auction
    r"zahrádkářsk|zahrádkov",  # allotment colony (a house's own "zahrádka" is fine)
)


class SourceSettings(BaseModel):
    sreality: bool = True


class FetchSettings(BaseModel):
    delay_seconds: float = Field(5, ge=0)
    max_run_minutes: float = Field(340, gt=0)
    full_sweep_weekday: Weekday = "sun"
    user_agent: str = "BuildingPlot/0.1 (personal building-plot search, low volume)"


class Filters(BaseModel):
    price_min: int | None = None
    price_max: int | None = 3_000_000
    area_min: float | None = 600
    area_max: float | None = 2000
    max_km: dict[str, float] = Field(default_factory=lambda: {"Brno": 40})
    # Case-insensitive regular expressions matched against title + description. A match hides the listing.
    exclude_keywords: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDE_KEYWORDS))

    @field_validator("exclude_keywords")
    @classmethod
    def _valid_regexes(cls, patterns: list[str]) -> list[str]:
        for p in patterns:
            try:
                re.compile(p)
            except re.error as exc:
                raise ValueError(f"invalid exclude_keywords pattern {p!r}: {exc}") from exc
        return patterns


class ScoringWeights(BaseModel):
    price_m2_vs_median: float = Field(0.35, ge=0)
    distance: float = Field(0.30, ge=0)
    total_price: float = Field(0.15, ge=0)
    amenities: float = Field(0.10, ge=0)
    freshness: float = Field(0.10, ge=0)


class TelegramSettings(BaseModel):
    enabled: bool = True
    top_n: int = Field(1, ge=1)
    min_score: float = Field(0.5, ge=0, le=1)


class Settings(BaseModel):
    regions: list[Region] = Field(default_factory=lambda: ["jihomoravsky", "zlinsky"])
    sources: SourceSettings = Field(default_factory=SourceSettings)
    fetch: FetchSettings = Field(default_factory=FetchSettings)
    filters: Filters = Field(default_factory=Filters)
    cities: dict[str, tuple[float, float]] = Field(
        default_factory=lambda: {"Brno": (49.1951, 16.6068), "Zlín": (49.2265, 17.6707)}
    )
    scoring: ScoringWeights = Field(default_factory=ScoringWeights)
    telegram: TelegramSettings = Field(default_factory=TelegramSettings)

    def model_post_init(self, __context: object) -> None:
        unknown = set(self.filters.max_km) - set(self.cities)
        if unknown:
            raise ValueError(f"filters.max_km uses cities missing from 'cities': {sorted(unknown)}")


def load_settings(path: Path = DEFAULT_CONFIG_PATH) -> Settings:
    if not path.exists():
        return Settings()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Settings.model_validate(data)


def save_settings(settings: Settings, path: Path = DEFAULT_CONFIG_PATH) -> None:
    data = settings.model_dump(mode="json")
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


@dataclass(frozen=True)
class Secrets:
    telegram_bot_token: str | None
    telegram_chat_id: str | None

    @classmethod
    def from_env(cls) -> Secrets:
        return cls(
            telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN") or None,
            telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID") or None,
        )
