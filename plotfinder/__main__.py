from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import DEFAULT_CONFIG_PATH, DEFAULT_DB_PATH, Secrets, load_settings
from .db import Database, utcnow
from .flags import DEFAULT_FLAGS_PATH, load_flags
from .notify.telegram import TelegramClient, fmt_czk
from .pipeline import pick_candidates, run
from .sources import enabled_sources


def cmd_run(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    hidden = load_flags(args.flags).hidden
    db = Database(args.db)
    try:
        report = run(settings, db, Secrets.from_env(), dry_run=args.dry_run, hidden_ids=hidden)
        for s in report.sources:
            status = "complete" if s.complete else (f"ERROR {s.error}" if s.error else "paused, resumes next run")
            print(
                f"{s.name}: {s.pages} pages, {s.seen} listings ({s.new} new, {s.updated} updated, "
                f"{s.removed} removed), {status}"
            )
        d = report.details
        if d.pending:
            print(f"details: fetched {d.fetched} of {d.pending} pending descriptions ({d.errors} errors)")
        print(f"\nTop by current settings ({len(report.candidates)} candidate(s) for Telegram):")
        with_details = {s.name for s in enabled_sources(settings) if s.has_details}
        shown = report.candidates if not args.dry_run else pick_preview(settings, db, with_details, hidden)
        for item in shown:
            l = item.listing
            print(
                f"  {item.score:.2f}  {fmt_czk(l.price_czk):>16}  {l.area_m2 or 0:>6.0f} m²  "
                f"{l.municipality} ({l.district}) | {', '.join(item.reasons)}\n        {l.url}"
            )
        if report.sent:
            print(f"\nSent {len(report.sent)} listing(s) to Telegram.")
        elif report.notify_skipped_reason:
            print(f"\nTelegram not sent: {report.notify_skipped_reason}")
        return 1 if any(s.error for s in report.sources) else 0
    finally:
        db.close()


def pick_preview(settings, db: Database, with_details: set[str], hidden: set[str]):
    preview = settings.model_copy(deep=True)
    preview.telegram.top_n = 5
    preview.telegram.min_score = 0
    return pick_candidates(db, preview, utcnow(), with_details, hidden)


def cmd_test_telegram(args: argparse.Namespace) -> int:
    secrets = Secrets.from_env()
    if not secrets.telegram_bot_token:
        print("Set TELEGRAM_BOT_TOKEN (from @BotFather) first.", file=sys.stderr)
        return 2
    tg = TelegramClient(secrets.telegram_bot_token)
    if not secrets.telegram_chat_id:
        chats = tg.chat_ids_from_updates()
        if not chats:
            print("No chats found. Send any message to your bot in Telegram, then run this again.")
            return 1
        print("Chats that messaged the bot. Set TELEGRAM_CHAT_ID to one of these:")
        for chat_id, name in chats:
            print(f"  {chat_id}  {name}")
        return 0
    tg.send_text(secrets.telegram_chat_id, "✅ BuildingPlot is connected. Daily plot offers will arrive here.")
    print("Test message sent.")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn

        from .web.app import create_app
    except ImportError:
        print('The web UI needs extra packages: pip install -e ".[web]"', file=sys.stderr)
        return 2
    from .sync import SyncError, pull_db

    if not args.no_pull:
        try:
            print(pull_db(args.db))
        except SyncError as exc:
            print(f"Could not download the database from the data branch, using the local one. ({exc})")
    app = create_app(config_path=args.config, db_path=args.db, flags_path=args.flags)
    print(f"Open http://127.0.0.1:{args.port}")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="plotfinder")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--flags", type=Path, default=DEFAULT_FLAGS_PATH)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="fetch listings, score them and send the best new one to Telegram")
    p_run.add_argument("--dry-run", action="store_true", help="fetch and score, but do not send to Telegram")
    p_run.set_defaults(func=cmd_run)

    p_tg = sub.add_parser("test-telegram", help="find your chat id / send a test message")
    p_tg.set_defaults(func=cmd_test_telegram)

    p_serve = sub.add_parser("serve", help="local web UI for browsing listings and editing settings")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.add_argument("--no-pull", action="store_true", help="do not download the DB from the data branch")
    p_serve.set_defaults(func=cmd_serve)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING, format="%(asctime)s %(levelname)s %(message)s"
    )
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
