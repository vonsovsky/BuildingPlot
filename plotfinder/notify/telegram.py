from __future__ import annotations

import html
import logging

import httpx

from ..scoring import ScoredListing

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"
CAPTION_LIMIT = 1024


def fmt_czk(value: float | None) -> str:
    if value is None:
        return "price on request"
    return f"{value:,.0f}".replace(",", " ") + " Kč"


def format_caption(item: ScoredListing) -> str:
    l = item.listing
    e = html.escape
    place = ", ".join(p for p in (l.municipality, l.district) if p)
    area = f"{l.area_m2:,.0f}".replace(",", " ") + " m²" if l.area_m2 else "? m²"
    per_m2 = f" · {fmt_czk(l.price_m2)}/m²" if l.price_m2 else ""
    dist = " · ".join(f"{c} {km:.0f} km" for c, km in sorted(item.distances_km.items(), key=lambda x: x[1]))
    lines = [
        f"🏡 <b>{e(l.title)}</b>",
        f"📍 {e(place)}" if place else None,
        f"💰 {fmt_czk(l.price_czk)} · {area}{per_m2}",
        f"🚗 {e(dist)} (straight line)" if dist else None,
        f"⭐ Score {item.score:.2f}" + (f": {e(', '.join(item.reasons))}" if item.reasons else ""),
        f'🔗 <a href="{e(l.url, quote=True)}">{e(l.source)}</a>',
    ]
    text = "\n".join(x for x in lines if x)
    return text if len(text) <= CAPTION_LIMIT else text[: CAPTION_LIMIT - 1] + "…"


class TelegramClient:
    def __init__(self, token: str, http: httpx.Client | None = None):
        self.token = token
        self.http = http or httpx.Client(timeout=30)

    def _call(self, method: str, **payload) -> dict:
        resp = self.http.post(API.format(token=self.token, method=method), json=payload)
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {data.get('description', resp.status_code)}")
        return data["result"]

    def send_text(self, chat_id: str, text: str) -> None:
        self._call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML")

    def send_listing(self, chat_id: str, item: ScoredListing) -> None:
        caption = format_caption(item)
        if item.listing.images:
            try:
                self._call(
                    "sendPhoto", chat_id=chat_id, photo=item.listing.images[0], caption=caption, parse_mode="HTML"
                )
                return
            except RuntimeError as exc:
                log.warning("sendPhoto failed (%s); sending text only", exc)
        self.send_text(chat_id, caption)

    def chat_ids_from_updates(self) -> list[tuple[str, str]]:
        """(chat_id, name) of chats that recently messaged the bot."""
        seen: dict[str, str] = {}
        for update in self._call("getUpdates"):
            chat = (update.get("message") or update.get("my_chat_member") or {}).get("chat")
            if chat:
                name = chat.get("title") or " ".join(
                    p for p in (chat.get("first_name"), chat.get("last_name")) if p
                )
                seen[str(chat["id"])] = name or chat.get("username") or ""
        return list(seen.items())
