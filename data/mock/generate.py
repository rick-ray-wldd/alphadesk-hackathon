"""Generate a CSV of synthetic accounts, credit scores, and transactions."""

import argparse
import csv
import random
import sys
from datetime import datetime, timedelta, timezone


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=55)
    parser.add_argument("--accounts", type=positive_int, default=3)
    parser.add_argument("--transactions-per-account", type=positive_int, default=2)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    categories = ("groceries", "transport", "dining", "shopping")
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(
        ("account_id", "credit_score", "transaction_id", "timestamp_utc", "category", "amount_twd")
    )

    for account_number in range(1, args.accounts + 1):
        account_id = f"MOCK-ACCT-{account_number:04d}"
        credit_score = rng.randint(300, 850)
        for transaction_number in range(1, args.transactions_per_account + 1):
            transaction_id = f"MOCK-TXN-{account_number:04d}-{transaction_number:04d}"
            timestamp = start + timedelta(minutes=rng.randrange(30 * 24 * 60))
            category = rng.choice(categories)
            amount = rng.randint(25, 50_000)
            writer.writerow(
                (account_id, credit_score, transaction_id, timestamp.isoformat(), category, amount)
            )


if __name__ == "__main__":
    main()
