"""Пересканировать посты ФВЛС и (по явной команде) записать календарь в competitions_ticker.

Зачем: sync_news_competitions срабатывает только на НОВЫХ постах при ingest. Пост ФВЛС,
который уже лежит в БД, сам заново не разберётся — этот скрипт запускает разбор вручную.

По умолчанию DRY-RUN: ничего не пишет, только показывает, какие строки получились.
Запись в лист — только с флагом --apply.

Примеры:
    python scripts/rescan_federation_calendar.py                       # последние посты ФВЛС из БД
    python scripts/rescan_federation_calendar.py --link https://t.me/russian_waterski/777
    python scripts/rescan_federation_calendar.py --text-file post.txt --link https://t.me/russian_waterski/777
    python scripts/rescan_federation_calendar.py --link https://t.me/russian_waterski/777 --apply
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import config  # noqa: E402
from services.competitions_from_news import extract_competition_rows_from_item  # noqa: E402
from services.competitions_ticker_sync import (  # noqa: E402
    _get_doc,
    _load_existing_records,
    upsert_competition_rows,
)
from utils.competitions_contract import adopt_manual_row_ids  # noqa: E402

LOGGER = logging.getLogger("rescan_federation_calendar")
CALENDAR_STATUS = "parsed_from_federation_calendar"
DEFAULT_LINK_LIKE = "https://t.me/russian_waterski/%"


def _load_items_from_db(db_path: str, *, link: str | None, limit: int) -> list[dict[str, Any]]:
    uri = f"file:{Path(db_path).resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if link:
            cur = conn.execute(
                "SELECT id, source, title, content, link, date, created_at FROM items WHERE link = ?",
                (link,),
            )
        else:
            cur = conn.execute(
                "SELECT id, source, title, content, link, date, created_at FROM items "
                "WHERE link LIKE ? ORDER BY id DESC LIMIT ?",
                (DEFAULT_LINK_LIKE, limit),
            )
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def _items_from_args(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.text_file:
        text = Path(args.text_file).read_text(encoding="utf-8")
        link = args.link or ""
        if not link:
            raise SystemExit("--text-file требует --link (ссылку на пост, она попадёт в source_url)")
        return [
            {
                "source": "telegram:russian_waterski",
                "source_type": "telegram",
                "source_name": "Russian Waterski",
                "source_url": "https://t.me/russian_waterski",
                "link": link,
                "title": text.splitlines()[0] if text.strip() else "",
                "content": text,
            }
        ]
    return _load_items_from_db(args.db, link=args.link, limit=args.limit)


def _debug_item(item: dict[str, Any]) -> None:
    """Почему 0 строк: длина текста, переносы, признаки секций."""
    content = str(item.get("content") or item.get("raw_content") or item.get("transcript") or "")
    title = str(item.get("title") or item.get("raw_title") or "")
    source = str(item.get("source") or "")
    link = str(item.get("link") or "")
    print(
        "debug: "
        f"source={source!r} link={link!r} "
        f"title_len={len(title)} content_len={len(content)} "
        f"newlines={content.count(chr(10))} "
        f"has_electro={'электротяг' in content.lower()} "
        f"has_kater={'вейкборд-катер' in content.lower() or 'катер-доска' in content.lower()} "
        f"has_cable_word={'кабель' in content.lower()}"
    )
    if content:
        print(f"debug preview: {content[:400]!r}")


def _collect_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        for row in extract_competition_rows_from_item(item):
            if row.get("ingest_status") != CALENDAR_STATUS:
                continue  # скрипт трогает только календари федерации
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            rows.append(row)
    return rows


def _print_rows(rows: list[dict[str, Any]], adopted: list[dict[str, Any]] | None) -> None:
    for idx, row in enumerate(rows):
        final_id = adopted[idx]["id"] if adopted else row["id"]
        mark = "" if final_id == row["id"] else f"  (усыновит id: {final_id})"
        print(
            f"- {row['start_date']}..{row['end_date']} | {row['discipline']:<9} | "
            f"{row['event_name']} | {row['location'] or '—'}{mark}"
        )
        print(f"    ticker_text: {row.get('ticker_text', '')}")
        print(f"    source_url:  {row['source_url']}")


async def _main(args: argparse.Namespace) -> int:
    items = _items_from_args(args)
    print(f"Постов для разбора: {len(items)}")
    rows = _collect_rows(items)
    print(f"Строк календаря найдено: {len(rows)}")
    if not rows:
        for item in items:
            _debug_item(item)
        print(
            "Подсказка: если content_len=0 — в SQLite пустой текст; "
            "прогоните с --text-file и --link. Если newlines=0 — пост сплющен в одну строку "
            "(нужен свежий код с восстановлением строк)."
        )
        return 1

    adopted: list[dict[str, Any]] | None = None
    doc = await _get_doc()
    if doc:
        existing = _load_existing_records(doc)
        if existing is not None:
            adopted = adopt_manual_row_ids(rows, existing.values())
    else:
        print("(лист недоступен: превью усыновления ID не показано)")
    _print_rows(rows, adopted)

    if not args.apply:
        print("\nDRY-RUN: в лист ничего не записано. Для записи добавьте --apply.")
        return 0

    stats = await upsert_competition_rows(rows, invalidate_cache=True)
    print(f"\nЗапись выполнена: {stats}")
    return 0 if not stats.get("errors") else 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=getattr(config, "DB_PATH", "data.db"), help="путь к SQLite БД бота")
    parser.add_argument("--link", help="ссылка на конкретный пост (https://t.me/russian_waterski/NNN)")
    parser.add_argument("--text-file", help="взять текст поста из файла (нужен --link)")
    parser.add_argument("--limit", type=int, default=200, help="сколько последних постов ФВЛС просмотреть")
    parser.add_argument("--apply", action="store_true", help="записать в лист (по умолчанию dry-run)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return asyncio.run(_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
