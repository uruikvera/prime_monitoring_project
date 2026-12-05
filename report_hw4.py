import argparse
from pathlib import Path

from prime.hw4 import weekly_report


def main():
    parser = argparse.ArgumentParser(
        description="Недельный отчёт по выручке ПРАЙМ"
    )
    parser.add_argument(
        "--variant",
        type=int,
        required=True,
        help="Номер варианта ДЗ-4",
    )
    args = parser.parse_args()

    if args.variant < 1:
        parser.error("--variant должен быть положительным числом")

    report = weekly_report(args.variant, Path("hw4_rates.sqlite3"))
    print(report.fillna("").to_string(index=False))


if __name__ == "__main__":
    main()