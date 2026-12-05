import argparse
from datetime import date
from pathlib import Path

from prime.hw4 import get_cbr_rate


def main():
    parser = argparse.ArgumentParser(description="Обновить курс ЦБ за один день")
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--currency", required=True)
    parser.add_argument("--db", type=Path, default=Path("hw4_rates.sqlite3"))
    args = parser.parse_args()

    currency = args.currency.upper()
    rate_day, rate = get_cbr_rate(args.db, args.date, currency, refresh=True)
    print(f"{args.date}: {currency}, дата курса {rate_day}, курс {rate} ₽")


if __name__ == "__main__":
    main()