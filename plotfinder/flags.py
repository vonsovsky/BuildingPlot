"""Hidden / favourite listings, stored in a committed YAML file so the daily GitHub run sees them too."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

DEFAULT_FLAGS_PATH = Path("flags.yaml")
FlagKind = Literal["hidden", "favourite"]

HEADER = (
    "# Listings you hid or marked as favourite in the web UI.\n"
    "# Hidden listings are never sent to Telegram. Edited by `plotfinder serve`, but hand edits are fine too.\n"
)


@dataclass
class Flags:
    hidden: set[str] = field(default_factory=set)
    favourite: set[str] = field(default_factory=set)


def load_flags(path: Path = DEFAULT_FLAGS_PATH) -> Flags:
    if not path.exists():
        return Flags()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Flags(hidden=set(data.get("hidden") or []), favourite=set(data.get("favourite") or []))


def save_flags(flags: Flags, path: Path = DEFAULT_FLAGS_PATH) -> None:
    body = yaml.safe_dump(
        {"hidden": sorted(flags.hidden), "favourite": sorted(flags.favourite)}, allow_unicode=True, sort_keys=False
    )
    path.write_text(HEADER + body, encoding="utf-8")


def toggle_flag(kind: FlagKind, listing_id: str, path: Path = DEFAULT_FLAGS_PATH) -> bool:
    """Toggle a flag; returns the new state."""
    flags = load_flags(path)
    ids: set[str] = getattr(flags, kind)
    if listing_id in ids:
        ids.remove(listing_id)
        state = False
    else:
        ids.add(listing_id)
        state = True
    save_flags(flags, path)
    return state
