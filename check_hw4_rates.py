from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import requests_mock

from prime.hw4 import weekly_report

import sqlite3
from contextlib import closing

variant = 38
test_day = date(2025, 5, 14)
url = "https://www.cbr.ru/scripts/XML_daily.asp"
test_url = f"{url}?date_req={test_day:%d/%m/%Y}"


def check_failed_day(report, status):
    assert len(report) == 7
    row = report.loc[report["day"] == test_day].iloc[0]
    assert row["revenue_rub"] == 1131314
    assert row["revenue_currency"] is None
    assert f"HTTP {status}" in row["rate_status"]
    assert report["revenue_currency"].isna().sum() == 1


def count_rates(db_path):
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM cbr_rates").fetchone()[0]



with TemporaryDirectory() as folder:
    db_path = Path(folder) / "rates.sqlite3"

    with requests_mock.Mocker(real_http=True) as api:
        failed = api.get(test_url, status_code=503)
        report = weekly_report(variant, db_path)
        check_failed_day(report, 503)
        assert failed.call_count == 3
        assert count_rates(db_path) == 6
        print("1. HTTP 503: три попытки, семь рублёвых строк, сохранено шесть курсов")

    with requests_mock.Mocker(real_http=True) as api:
        recovered = weekly_report(variant, db_path)
        assert api.call_count == 1
        assert api.last_request.qs["date_req"] == ["14/05/2025"]
        assert recovered["revenue_currency"].notna().all()
        assert count_rates(db_path) == 7
        print("2. Восстановление: запрос только за 14 мая, сохранено семь курсов")

    before = count_rates(db_path)
    with requests_mock.Mocker() as api:
        repeated = weekly_report(variant, db_path)
        assert api.call_count == 0
        assert repeated.equals(recovered)

    after = count_rates(db_path)
    assert before == after == 7
    print(f"3. Повторный запуск: 0 запросов, отчёт совпадает, записей {before} → {after}")

    with requests_mock.Mocker(real_http=True) as api:
        denied = api.get(test_url, status_code=403)
        denied_db_path = Path(folder) / "rates_403.sqlite3"
        report = weekly_report(variant, denied_db_path)
        check_failed_day(report, 403)
        assert denied.call_count == 1
        assert count_rates(denied_db_path) == 6
        print("4. HTTP 403: одна попытка, семь рублёвых строк, сохранено шесть курсов")


