import sqlite3
import sys
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree

import pandas as pd
import requests
import requests_mock

from prime.hw4 import weekly_report
from refresh_hw4_rate import main as refresh_rate


day = date(2025, 5, 14)
currency = "CNY"
url = "https://www.cbr.ru/scripts/XML_daily.asp"
params = {"date_req": day.strftime("%d/%m/%Y")}

# Берём настоящий XML за 14 мая и меняем курс CNY в его тестовой копии.
response = requests.get(url, params=params, timeout=10)
response.raise_for_status()
root = ElementTree.fromstring(response.content)
valute = root.find("./Valute[CharCode='CNY']")

new_rate = Decimal("10.0000")
nominal = Decimal(valute.findtext("Nominal"))
valute.find("VunitRate").text = str(new_rate).replace(".", ",")
valute.find("Value").text = str(new_rate * nominal).replace(".", ",")
corrected_xml = ElementTree.tostring(root, encoding="utf-8")

with TemporaryDirectory() as folder:
    db_path = Path(folder) / "rates.sqlite3"
    before = weekly_report(38, db_path).set_index("day")
    assert before["rate_status"].eq("OK").all()

    # Запускаем ту же команду, которая доступна из терминала.
    args = [
        "refresh_hw4_rate.py", "--date", day.isoformat(),
        "--currency", currency, "--db", str(db_path),
    ]
    with requests_mock.Mocker() as api, patch.object(sys, "argv", args):
        api.get(response.url, content=corrected_xml)
        refresh_rate()
        assert api.call_count == 1

    # После обновления отчёт должен прочитать все семь курсов из SQLite.
    with requests_mock.Mocker() as api:
        after = weekly_report(38, db_path).set_index("day")
        assert api.call_count == 0

    with closing(sqlite3.connect(db_path)) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM cbr_rates WHERE request_date = ? AND currency = ?",
            (day.isoformat(), currency),
        ).fetchone()[0]

    assert count == 1
    assert after.loc[day, "rub_per_unit"] == new_rate
    expected = (before.loc[day, "revenue_rub"] / new_rate).quantize(Decimal("0.01"))
    assert after.loc[day, "revenue_currency"] == expected
    assert before.loc[day, "revenue_currency"] != after.loc[day, "revenue_currency"]

    pd.testing.assert_series_equal(before["revenue_rub"], after["revenue_rub"])
    pd.testing.assert_frame_equal(before.drop(index=day), after.drop(index=day))

    print(f"До:    {before.loc[day, 'revenue_currency']} CNY")
    print(f"После: {after.loc[day, 'revenue_currency']} CNY")
    print(f"Рублёвая выручка за 14 мая: {after.loc[day, 'revenue_rub']} ₽")
    print(f"Записей за 14 мая для CNY: {count}")
    print("Рублёвая выручка за все дни и остальные шесть строк совпали.")