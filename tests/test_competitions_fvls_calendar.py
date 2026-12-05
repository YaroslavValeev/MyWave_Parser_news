"""Календарь ФВЛС 2027 (пост t.me/russian_waterski/1474): парсер, ticker_text, ID, manual-защита."""
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from config.settings import config
from services.competitions_from_news import extract_competition_rows_from_item
from services.competitions_ticker_sync import upsert_competition_rows
from utils.competitions_contract import (
    adopt_manual_row_ids,
    apply_manual_row_protection,
    build_federation_ticker_text,
    build_ticker_text,
    is_manual_row,
    normalize_competition_row,
)

POST_URL = "https://t.me/russian_waterski/1474"
FIXTURE = Path(__file__).parent / "fixtures" / "fvls_calendar_2027.txt"

# 6 строк, залитых вручную сайтом (усыновление по датам).
MANUAL_DATE_KEYS = {
    ("2027-06-25", "2027-06-27"),
    ("2027-09-17", "2027-09-19"),
    ("2027-08-04", "2027-08-08"),
    ("2027-08-19", "2027-08-23"),
    ("2027-08-09", "2027-08-12"),
    ("2027-08-12", "2027-08-15"),
}
# Дополнительно из поста: межрегиональные (электротяга + катер). Классика пропускается.
EXTRA_DATE_KEYS = {
    ("2027-08-20", "2027-08-22"),
    ("2027-06-20", "2027-06-21"),
}


def _item(**overrides):
    item = {
        "source": "telegram:russian_waterski",
        "source_type": "telegram",
        "source_name": "Russian Waterski",
        "source_url": "https://t.me/russian_waterski",
        "link": POST_URL,
        "raw_title": "КАЛЕНДАРЬ ВСЕРОССИЙСКИХ И МЕЖРЕГИОНАЛЬНЫХ СОРЕВНОВАНИЙ ФВЛС РОССИИ - 2027",
        "raw_content": FIXTURE.read_text(encoding="utf-8"),
        "original_published_at": "2026-12-02T17:44:00+00:00",
    }
    item.update(overrides)
    return item


def _by_start(rows):
    return {(row["start_date"], row["end_date"]): row for row in rows}


def test_fvls_block_calendar_yields_eight_wake_rows_skips_classic():
    rows = extract_competition_rows_from_item(_item())
    assert len(rows) == 8
    by_start = _by_start(rows)
    assert set(by_start) == MANUAL_DATE_KEYS | EXTRA_DATE_KEYS
    assert len({row["id"] for row in rows}) == 8
    # Классика (Рузино и т.п.) не попадает в ticker.
    assert all("Рузино" not in (row.get("location") or "") for row in rows)
    assert all("Рыбинск" not in (row.get("location") or "") for row in rows)


def test_fvls_flattened_single_line_content_still_parses():
    """В БД пост иногда лежит без \\n — парсер должен восстановить границы."""
    flat = " ".join(FIXTURE.read_text(encoding="utf-8").split())
    rows = extract_competition_rows_from_item(_item(raw_content=flat, content=flat))
    assert len(rows) == 8
    assert set(_by_start(rows)) == MANUAL_DATE_KEYS | EXTRA_DATE_KEYS


def test_fvls_markdown_bold_headers_do_not_block_parser():
    """Как в SQLite на RU: заголовки обёрнуты в **...**, из-за * нельзя считать bullet."""
    raw = FIXTURE.read_text(encoding="utf-8")
    md = (
        raw.replace(
            "КАЛЕНДАРЬ ВСЕРОССИЙСКИХ И МЕЖРЕГИОНАЛЬНЫХ СОРЕВНОВАНИЙ ФВЛС РОССИИ - 2027",
            "**КАЛЕНДАРЬ ВСЕРОССИЙСКИХ И МЕЖРЕГИОНАЛЬНЫХ СОРЕВНОВАНИЙ ФВЛС РОССИИ - 2027**",
            1,
        )
        .replace(
            "ВЕЙКБОРД-ЭЛЕКТРОТЯГА И ПОДА-ВЕЙКБОРД-ЭЛЕКТРОТЯГА",
            "**ВЕЙКБОРД-ЭЛЕКТРОТЯГА И ПОДА-ВЕЙКБОРД-ЭЛЕКТРОТЯГА**",
            1,
        )
        .replace(
            "ВЕЙКБОРД-КАТЕР, КАТЕР-ДОСКА-ДЛИННАЯ И КАТЕР-ДОСКА-КОРОТКАЯ",
            "**ВЕЙКБОРД-КАТЕР, КАТЕР-ДОСКА-ДЛИННАЯ И КАТЕР-ДОСКА-КОРОТКАЯ**",
            1,
        )
        .replace(
            "КЛАССИЧЕСКИЕ ВОДНОЛЫЖНЫЕ ДИСЦИПЛИНЫ",
            "**КЛАССИЧЕСКИЕ ВОДНОЛЫЖНЫЕ ДИСЦИПЛИНЫ**",
            1,
        )
    )
    rows = extract_competition_rows_from_item(_item(raw_content=md, content=md))
    assert len(rows) == 8
    assert set(_by_start(rows)) == MANUAL_DATE_KEYS | EXTRA_DATE_KEYS


def test_fvls_disciplines_cable_wakeboard_cater_both():
    by_start = _by_start(extract_competition_rows_from_item(_item()))
    for key in [
        ("2027-06-25", "2027-06-27"),
        ("2027-09-17", "2027-09-19"),
        ("2027-08-04", "2027-08-08"),
        ("2027-08-19", "2027-08-23"),
        ("2027-08-20", "2027-08-22"),
    ]:
        assert by_start[key]["discipline"] == "wakeboard"
        assert by_start[key]["ticker_text"].startswith("Вейкборд (кабель) · ")
    for key in [
        ("2027-08-09", "2027-08-12"),
        ("2027-08-12", "2027-08-15"),
        ("2027-06-20", "2027-06-21"),
    ]:
        assert by_start[key]["discipline"] == "both"
        assert by_start[key]["ticker_text"].startswith(
            "Вейкборд (катер) и вейксерф (доска длинная) · "
        )


def test_fvls_cater_discipline_configurable(monkeypatch):
    monkeypatch.setattr(config, "COMPETITIONS_FVLS_CATER_DISCIPLINE", "wakeboard", raising=False)
    by_start = _by_start(extract_competition_rows_from_item(_item()))
    row = by_start[("2027-08-09", "2027-08-12")]
    assert row["discipline"] == "wakeboard"
    assert row["ticker_text"].startswith("Вейкборд (катер) · ")


def test_fvls_locations_and_country_and_source_url():
    by_start = _by_start(extract_competition_rows_from_item(_item()))
    assert "Санкт-Петербург" in by_start[("2027-06-25", "2027-06-27")]["location"]
    assert "Пенза" in by_start[("2027-08-04", "2027-08-08")]["location"]
    assert "Wake Division" in by_start[("2027-08-12", "2027-08-15")]["location"]
    assert "Солнечногорск" in by_start[("2027-06-20", "2027-06-21")]["location"]
    for row in by_start.values():
        assert row["source_url"] == POST_URL
        assert row["event_url"] == POST_URL
        assert row["country"] == "Russia"
        assert row["ingest_status"] == "parsed_from_federation_calendar"
        assert row["ticker_text"].count(" · ") == 3


def test_fvls_stage_and_standalone_date_names():
    by_start = _by_start(extract_competition_rows_from_item(_item()))
    assert by_start[("2027-06-25", "2027-06-27")]["event_name"] == "Кубок России, I этап"
    assert by_start[("2027-09-17", "2027-09-19")]["event_name"] == "Кубок России, II этап"
    assert by_start[("2027-08-04", "2027-08-08")]["event_name"] == "Чемпионат России"
    assert by_start[("2027-08-09", "2027-08-12")]["event_name"] == "Первенство России"


def test_fvls_block_ignored_for_untrusted_source():
    rows = extract_competition_rows_from_item(
        _item(
            source="telegram:random_channel",
            source_name="Random",
            source_url="https://t.me/random_channel",
            link="https://t.me/random_channel/1",
        )
    )
    assert len(rows) == 0 or all(r["ingest_status"] != "parsed_from_federation_calendar" for r in rows)
    assert len(rows) < 6


def test_federation_ticker_text_format():
    text = build_federation_ticker_text(
        label="Вейкборд (кабель)",
        event_name="Кубок России, I этап",
        location="г. Санкт-Петербург, вейкпарк «СанПарк»",
        start_date="2027-06-25",
        end_date="2027-06-27",
    )
    assert text.startswith("Вейкборд (кабель) · Кубок России, I этап · г. Санкт-Петербург")
    assert "25" in text and "06" in text


def test_both_label_uses_slash_not_ampersand():
    row = normalize_competition_row(
        {
            "id": "x",
            "status": "ACTIVE",
            "discipline": "both",
            "event_name": "Cup",
            "start_date": "2027-08-09",
            "event_url": POST_URL,
            "source_name": "s",
            "source_url": POST_URL,
        }
    )
    text = build_ticker_text(row)
    assert "Wakesurf / Wakeboard" in text
    assert "&" not in text


def test_manual_row_protection_keeps_ticker_and_ingest_status():
    prior = {"ingest_status": "manual_fvls_calendar_2027", "ticker_text": "Ручной текст"}
    assert is_manual_row(prior)
    merged = apply_manual_row_protection(
        {"ticker_text": "Авто текст", "ingest_status": "parsed_from_federation_calendar", "event_name": "N"},
        prior,
    )
    assert merged["ticker_text"] == "Ручной текст"
    assert merged["ingest_status"] == "manual_fvls_calendar_2027"
    assert merged["event_name"] == "N"


def test_manual_protection_not_applied_when_prior_not_manual():
    assert not is_manual_row({"ingest_status": "parsed_from_federation_calendar"})


def _manual_records():
    base = {
        "ingest_status": "manual_fvls_calendar_2027",
        "source_url": "https://t.me/russian_waterski",
    }
    return [
        {**base, "id": "fvls-2027-kabel-kubok-1", "event_name": "Кубок России (1 этап)",
         "start_date": "2027-06-25", "end_date": "2027-06-27", "ticker_text": "M1"},
        {**base, "id": "fvls-2027-kabel-kubok-2", "event_name": "Кубок России (2 этап)",
         "start_date": "2027-09-17", "end_date": "2027-09-19", "ticker_text": "M2"},
        {**base, "id": "fvls-2027-kabel-chempionat", "event_name": "Чемпионат России (кабель)",
         "start_date": "2027-08-04", "end_date": "2027-08-08", "ticker_text": "M3"},
        {**base, "id": "fvls-2027-kabel-pervenstvo", "event_name": "Первенство России (кабель)",
         "start_date": "2027-08-19", "end_date": "2027-08-23", "ticker_text": "M4"},
        {**base, "id": "fvls-2027-kater-pervenstvo", "event_name": "Первенство России (катер)",
         "start_date": "2027-08-09", "end_date": "2027-08-12", "ticker_text": "M5"},
        {**base, "id": "fvls-2027-kater-chempionat", "event_name": "Чемпионат России (катер)",
         "start_date": "2027-08-12", "end_date": "2027-08-15", "ticker_text": "M6"},
    ]


def test_adopt_manual_ids_reuses_all_six_ids():
    parsed = extract_competition_rows_from_item(_item())
    adopted = adopt_manual_row_ids(parsed, _manual_records())
    adopted_ids = {row["id"] for row in adopted}
    assert {rec["id"] for rec in _manual_records()}.issubset(adopted_ids)
    assert len(adopted) == 8
    # Две межрегиональные строки получают новые (не manual) id.
    assert len(adopted_ids - {rec["id"] for rec in _manual_records()}) == 2


def test_adopt_manual_ids_noop_without_manual_rows():
    parsed = extract_competition_rows_from_item(_item())
    adopted = adopt_manual_row_ids(parsed, [])
    assert [r["id"] for r in adopted] == [r["id"] for r in parsed]


@pytest.mark.asyncio
async def test_upsert_adopts_ids_and_preserves_manual_ticker(monkeypatch):
    doc = MagicMock()
    ws = MagicMock()
    ws.get_all_records.return_value = _manual_records()
    ws.row_values.return_value = list(
        normalize_competition_row(
            {
                "id": "x",
                "status": "ACTIVE",
                "discipline": "wakeboard",
                "event_name": "e",
                "start_date": "2027-01-01",
                "event_url": POST_URL,
                "source_name": "s",
                "source_url": POST_URL,
            }
        ).keys()
    )
    captured: list[dict] = []

    async def fake_update(_doc, _sheet, payload, lookup_field="id"):
        # update только для уже существующих (manual) id
        if str(payload.get("id") or "") in {rec["id"] for rec in _manual_records()}:
            captured.append(dict(payload))
            return True
        return False

    async def fake_get_doc():
        return doc

    monkeypatch.setattr("services.competitions_ticker_sync._get_doc", fake_get_doc)
    monkeypatch.setattr("services.competitions_ticker_sync.get_worksheet", lambda _d, _s: ws)
    monkeypatch.setattr(
        "services.competitions_ticker_sync.ensure_competitions_sheet_headers",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr("services.competitions_ticker_sync.update_item", fake_update)
    monkeypatch.setattr(
        "services.competitions_ticker_sync.invalidate_competitions_cache",
        AsyncMock(return_value=True),
    )

    parsed = extract_competition_rows_from_item(_item())
    stats = await upsert_competition_rows(parsed, invalidate_cache=False)

    assert stats["adopted"] == 6
    assert stats["updated"] == 6
    assert stats["appended"] == 2
    assert ws.append_row.call_count == 2
    assert {p["id"] for p in captured} == {rec["id"] for rec in _manual_records()}
    manual_tickers = {rec["id"]: rec["ticker_text"] for rec in _manual_records()}
    for payload in captured:
        assert payload["ticker_text"] == manual_tickers[payload["id"]]
        assert payload["ingest_status"] == "manual_fvls_calendar_2027"
        assert payload["source_url"] == POST_URL


@pytest.mark.asyncio
async def test_upsert_skips_writes_when_existing_rows_unreadable(monkeypatch):
    doc = MagicMock()
    ws = MagicMock()
    ws.get_all_records.side_effect = RuntimeError("boom")
    update = AsyncMock(return_value=True)

    async def fake_get_doc():
        return doc

    monkeypatch.setattr("services.competitions_ticker_sync._get_doc", fake_get_doc)
    monkeypatch.setattr("services.competitions_ticker_sync.get_worksheet", lambda _d, _s: ws)
    monkeypatch.setattr(
        "services.competitions_ticker_sync.ensure_competitions_sheet_headers",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr("services.competitions_ticker_sync.update_item", update)

    parsed = extract_competition_rows_from_item(_item())
    stats = await upsert_competition_rows(parsed, invalidate_cache=False)
    assert stats["errors"] == 8
    update.assert_not_called()
