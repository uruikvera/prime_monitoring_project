import argparse
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from time import perf_counter

import psutil


def measure(run_query, repeats=3):
    run_query()  # Один прогревочный запрос до начала замеров.

    times_ms = []
    for _ in range(repeats):
        started = perf_counter()
        run_query()
        times_ms.append((perf_counter() - started) * 1000)

    return times_ms


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("database", choices=["postgres", "clickhouse"])
    parser.add_argument("--variant", type=int, required=True)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()

    if min(args.variant, args.days, args.repeats) < 1:
        parser.error("--variant, --days и --repeats должны быть больше нуля")

    variant_start = date(2025, 4, 7) + timedelta(days=args.variant - 1)
    end_day = variant_start + timedelta(days=7)  # Правая граница исключается.
    first_day = end_day - timedelta(days=args.days)

    if args.database == "postgres":
        from sqlalchemy import text

        from prime.config import get_engine
        from prime.hw4 import POSTGRES_DAILY_SQL

        query = text(POSTGRES_DAILY_SQL)
        params = {
            "start": datetime.combine(first_day, time.min, tzinfo=timezone.utc),
            "end": datetime.combine(end_day, time.min, tzinfo=timezone.utc),
        }

        engine = get_engine()
        try:
            with engine.connect() as conn:
                times_ms = measure(
                    lambda: conn.execute(query, params).fetchall(),
                    repeats=args.repeats,
                )
        finally:
            engine.dispose()
    else:
        from prime.hw4 import CLICKHOUSE_DAILY_SQL, get_clickhouse_client

        params = {"start": first_day, "end": end_day}
        client = get_clickhouse_client()
        try:
            times_ms = measure(
                lambda: client.query(
                    CLICKHOUSE_DAILY_SQL, parameters=params
                ).result_rows,
                repeats=args.repeats,
            )
        finally:
            client.close()

    peak_mib = psutil.Process().memory_info().peak_wset / 2**20
    last_day = end_day - timedelta(days=1)
    print(f"База: {args.database}")
    print(f"Период: {first_day} — {last_day} включительно, UTC")
    print("Повторы, мс:", ", ".join(f"{value:.2f}" for value in times_ms))
    print(f"Медиана, мс: {median(times_ms):.2f}")
    print(f"Пик памяти клиента, МиБ: {peak_mib:.2f}")


if __name__ == "__main__":
    main()