import logging
import os
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import sleep
from xml.etree import ElementTree

import pandas as pd
import requests
from sqlalchemy import text

from prime.config import get_engine


POSTGRES_DAILY_SQL = """
    SELECT
        (paid_at AT TIME ZONE 'UTC')::date AS day,
        COUNT(*) AS attempts,
        COUNT(*) FILTER (WHERE status = 'success') AS successful,
        CAST(
            COALESCE(SUM(amount) FILTER (WHERE status = 'success'), 0) * 100
            AS bigint
        ) AS revenue_kopecks
    FROM prime.payments
    WHERE paid_at >= :start AND paid_at < :end
    GROUP BY 1
    ORDER BY 1
"""

CLICKHOUSE_DAILY_SQL = """
    SELECT
        toDate(paid_at, 'UTC') AS day,
        count() AS attempts,
        countIf(status = 'success') AS successful,
        toInt64(sumIf(amount, status = 'success') * 100) AS revenue_kopecks
    FROM prime.payments
    WHERE paid_at >= toDateTime({start:Date}, 'UTC')
      AND paid_at < toDateTime({end:Date}, 'UTC')
    GROUP BY day
    ORDER BY day
"""


def postgres_daily(first_day: date, last_day: date) -> pd.DataFrame:
    start = datetime.combine(first_day, time.min, tzinfo=timezone.utc)
    end = datetime.combine(
        last_day + timedelta(days=1), time.min, tzinfo=timezone.utc
    )

    with get_engine().connect() as conn:
        return pd.read_sql(
            text(POSTGRES_DAILY_SQL),
            conn,
            params={"start": start, "end": end},
        )


def get_clickhouse_client():
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.environ["CH_HOST"],
        port=int(os.environ["CH_PORT"]),
        database=os.environ["CH_DATABASE"],
        username=os.environ["CH_USER"],
        password=os.environ["CH_PASSWORD"],
        secure=True,
    )


def clickhouse_daily(first_day: date, last_day: date) -> pd.DataFrame:
    client = get_clickhouse_client()
    try:
        result = client.query(
            CLICKHOUSE_DAILY_SQL,
            parameters={
                "start": first_day,
                "end": last_day + timedelta(days=1),
            },
        )
        return pd.DataFrame(result.result_rows, columns=result.column_names)
    finally:
        client.close()


def compare_daily(first_day: date, last_day: date) -> pd.DataFrame:
    days = pd.date_range(first_day, last_day, name="day")
    postgres = postgres_daily(first_day, last_day)
    clickhouse = clickhouse_daily(first_day, last_day)

    postgres["day"] = pd.to_datetime(postgres["day"])
    clickhouse["day"] = pd.to_datetime(clickhouse["day"])

    postgres = postgres.set_index("day").reindex(days, fill_value=0)
    clickhouse = clickhouse.set_index("day").reindex(days, fill_value=0)

    differences = postgres.ne(clickhouse).any(axis=1)
    if differences.any():
        dates = ", ".join(differences[differences].index.strftime("%Y-%m-%d"))
        raise ValueError(f"Показатели PostgreSQL и ClickHouse расходятся за: {dates}")

    return postgres.reset_index()


def fetch_cbr_rate(request_day: date, currency: str) -> tuple[date, Decimal]:
    response = requests.get(
        "https://www.cbr.ru/scripts/XML_daily.asp",
        params={"date_req": request_day.strftime("%d/%m/%Y")},
        timeout=10,
    )
    response.raise_for_status()

    root = ElementTree.fromstring(response.content)
    rate_day = datetime.strptime(root.get("Date", ""), "%d.%m.%Y").date()

    for item in root.findall("Valute"):
        if item.findtext("CharCode") != currency:
            continue

        unit_rate = item.findtext("VunitRate")
        if unit_rate:
            rate = Decimal(unit_rate.replace(",", "."))
        else:
            value = Decimal(item.findtext("Value", "").replace(",", "."))
            nominal = Decimal(item.findtext("Nominal", ""))
            if not nominal.is_finite() or nominal <= 0:
                raise ValueError("Некорректный номинал валюты")
            rate = value / nominal

        if not rate.is_finite() or rate <= 0:
            raise ValueError("Курс должен быть положительным")
        return rate_day, rate

    raise ValueError(f"В ответе ЦБ за {request_day} нет валюты {currency}")


def fetch_cbr_rate_with_retry(
    request_day: date, currency: str
) -> tuple[date, Decimal]:
    for attempt in range(1, 4):
        try:
            return fetch_cbr_rate(request_day, currency)
        except requests.HTTPError as error:
            status = error.response.status_code
            logging.warning(
                "ЦБ: %s %s, попытка %d, HTTP %d",
                request_day, currency, attempt, status,
            )
            if attempt == 3 or (status != 429 and not 500 <= status < 600):
                raise
        except (requests.Timeout, requests.ConnectionError) as error:
            logging.warning(
                "ЦБ: %s %s, попытка %d, %s",
                request_day, currency, attempt, type(error).__name__,
            )
            if attempt == 3:
                raise

        sleep(attempt)

def get_cbr_rate(
    db_path: Path, request_day: date, currency: str, *, refresh: bool = False
) -> tuple[date, Decimal]:

    request_date = request_day.isoformat()

    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cbr_rates (
                request_date TEXT NOT NULL,
                currency TEXT NOT NULL,
                rate_date TEXT NOT NULL,
                rub_per_unit TEXT NOT NULL,
                PRIMARY KEY (request_date, currency)
            )
        """)

        row = conn.execute(
            """
            SELECT rate_date, rub_per_unit
            FROM cbr_rates
            WHERE request_date = ? AND currency = ?
            """,
            (request_date, currency),
        ).fetchone()

        if row is not None and not refresh:
            rate_date, rub_per_unit = row
            return date.fromisoformat(rate_date), Decimal(rub_per_unit)

        rate_day, rate = fetch_cbr_rate_with_retry(request_day, currency)

        with conn:
            conn.execute(
                """
                INSERT INTO cbr_rates
                    (request_date, currency, rate_date, rub_per_unit)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (request_date, currency) DO UPDATE SET
                rate_date = excluded.rate_date,
                rub_per_unit = excluded.rub_per_unit
                """,
                (request_date, currency, rate_day.isoformat(), str(rate)),
            )

        return rate_day, rate


def weekly_report(variant: int, db_path: Path) -> pd.DataFrame:
    if variant < 1:
        raise ValueError("Номер варианта должен быть положительным")

    first_day = date(2025, 4, 7) + timedelta(days=variant - 1)
    last_day = first_day + timedelta(days=6)
    currency = ("USD", "CNY", "JPY")[(variant - 1) % 3]

    days = pd.date_range(first_day, last_day, name="day")
    daily = postgres_daily(first_day, last_day)
    daily["day"] = pd.to_datetime(daily["day"])
    daily = daily.set_index("day").reindex(days, fill_value=0).reset_index()

    rows = []
    for row in daily.itertuples(index=False):
        request_day = row.day.date()
        revenue_rub = Decimal(int(row.revenue_kopecks)) / Decimal("100")
        result = {
            "day": request_day,
            "attempts": row.attempts,
            "successful": row.successful,
            "revenue_kopecks": row.revenue_kopecks,
            "revenue_rub": revenue_rub,
            "currency": currency,
            "rate_date": None,
            "rub_per_unit": None,
            "revenue_currency": None,
            "rate_status": "OK",
        }

        try:
            rate_day, rate = get_cbr_rate(db_path, request_day, currency)
            if not rate.is_finite() or rate <= 0:
                raise ValueError("Курс должен быть положительным")

            result["rate_date"] = rate_day
            result["rub_per_unit"] = rate
            result["revenue_currency"] = (revenue_rub / rate).quantize(
                Decimal("0.01")
            )
        except (
            requests.RequestException,
            ElementTree.ParseError,
            ValueError,
            InvalidOperation,
        ) as error:
            reason = type(error).__name__
            if isinstance(error, requests.HTTPError) and error.response is not None:
                reason = f"HTTP {error.response.status_code}"
            result["rate_status"] = f"Курс недоступен: {reason}"
            logging.warning("ЦБ: %s %s, %s", request_day, currency, reason)

        rows.append(result)

    return pd.DataFrame(rows)